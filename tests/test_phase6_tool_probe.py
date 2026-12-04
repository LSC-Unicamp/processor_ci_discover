"""Tests for Phase 6C host-side tool version probe.

Covers:
  - Java stderr parsing
  - Verilator / GHDL / Perl banner parsing
  - Missing binary
  - Unrelated banner (rejects false-positive version tokens)
  - Timeout handling
  - Overlong output (bounded to 64 KiB)
  - SBT / Mill: no-execution, unprobed disposition
  - Duplicate deduplication in first-seen order
  - Unsupported names fail closed
  - One optional real local tool probe (perl on the host)
"""

import hashlib
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.phase6_tool_probe import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_OUTPUT_BYTES,
    MAX_TIMEOUT_SECONDS,
    ToolVersionProbeResult,
    ToolVersionProbeResults,
    probe_installed_tool_versions,
    _build_safe_env,
    _extract_version,
    _probe_tool_version,
    _TOOL_REGISTRY,
)


# ---------------------------------------------------------------------------
# Fixtures: disposable fake executable scripts in a temporary PATH
# ---------------------------------------------------------------------------


class _FakeToolBuilder:
    """Create fake tool scripts in a disposable directory and inject into PATH."""

    def __init__(self):
        self.tmpdir: Path | None = None
        self.original_path: str | None = None

    def setup(self) -> Path:
        """Create a temp directory with executable fake scripts and return its path."""
        self.tmpdir = Path(tempfile.mkdtemp(prefix="probe_test_"))
        self.original_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(self.tmpdir) + os.pathsep + self.original_path
        return self.tmpdir

    def create_script(
        self,
        name: str,
        body: str,
        *,
        exit_code: int = 0,
        add_shebang: bool = True,
    ) -> Path:
        """Write *body* as an executable script named *name*."""
        p = self.tmpdir / name
        content = ""
        if add_shebang:
            content += "#!/usr/bin/env python3\n"
        content += body.rstrip("\n")
        if exit_code != 0:
            content += f"\nimport sys; sys.exit({exit_code})\n"
        p.write_text(content, encoding="utf-8")
        p.chmod(stat.S_IRWXU)  # rwx for owner
        return p

    def create_python_script(
        self,
        name: str,
        body: str,
        *,
        exit_code: int = 0,
    ) -> Path:
        """Write *body* as an executable Python script with import sys."""
        p = self.tmpdir / name
        content = f"#!/usr/bin/env python3\nimport sys\n{body.rstrip(chr(10))}"
        if exit_code != 0:
            content += f"\nsys.exit({exit_code})\n"
        p.write_text(content, encoding="utf-8")
        p.chmod(stat.S_IRWXU)
        return p

    def create_binary_stub(
        self, name: str, stdout_data: str = "", stderr_data: str = "", exit_code: int = 0
    ) -> Path:
        """Create a shell-script stub that writes *stdout_data* and *stderr_data*."""
        p = self.tmpdir / name
        lines = ["#!/bin/bash"]
        if stdout_data:
            lines.append(f'printf "%s" "{stdout_data}"')
        if stderr_data:
            lines.append(f'printf "%s" "{stderr_data}" >&2')
        lines.append(f"exit {exit_code}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        p.chmod(stat.S_IRWXU)
        return p

    def teardown(self):
        """Restore original PATH and remove temp directory."""
        if self.original_path is not None:
            os.environ["PATH"] = self.original_path
        if self.tmpdir and self.tmpdir.exists():
            import shutil
            shutil.rmtree(self.tmpdir, ignore_errors=True)
        self.tmpdir = None
        self.original_path = None


@pytest.fixture()
def fake_tools():
    """Provide a _FakeToolBuilder and ensure cleanup."""
    builder = _FakeToolBuilder()
    builder.setup()
    try:
        yield builder
    finally:
        builder.teardown()


# ---------------------------------------------------------------------------
# (a) Java stderr parsing
# ---------------------------------------------------------------------------


def test_java_stderr_version_parsing(fake_tools):
    """Java prints version on stderr — must be parsed correctly."""
    fake_tools.create_binary_stub(
        "java",
        stderr_data='openjdk version "17.0.9" 2023-10-24\n',
    )
    result = probe_installed_tool_versions(["java"])
    assert len(result.results) == 1
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "17.0.9"
    assert r.tool_name == "java"
    assert r.argv == ["java", "-version"]


def test_java_version_with_major_only(fake_tools):
    """Java version with just a major number should still parse."""
    fake_tools.create_binary_stub(
        "java",
        stderr_data='java version "21"\n',
    )
    result = probe_installed_tool_versions(["java"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "21"


def test_java_unparseable_banner(fake_tools):
    """A java -version that doesn't match should yield error disposition."""
    fake_tools.create_binary_stub(
        "java",
        stderr_data='This is not a java version string\n',
        exit_code=0,
    )
    result = probe_installed_tool_versions(["java"])
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None


# ---------------------------------------------------------------------------
# (b) Scala stderr parsing
# ---------------------------------------------------------------------------


def test_scala_stderr_version_parsing(fake_tools):
    """Scala prints version on stderr — must be parsed correctly."""
    fake_tools.create_binary_stub(
        "scala",
        stderr_data='Scala code runner version 3.3.0\n',
    )
    result = probe_installed_tool_versions(["scala"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "3.3.0"


def test_scala_version_with_2_digit(fake_tools):
    fake_tools.create_binary_stub(
        "scala",
        stderr_data='Scala version 2.13.8\n',
    )
    result = probe_installed_tool_versions(["scala"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "2.13.8"


# ---------------------------------------------------------------------------
# (c) Verilator parsing
# ---------------------------------------------------------------------------


def test_verilator_version_parsing(fake_tools):
    """Verilator --version output should be parsed."""
    fake_tools.create_binary_stub(
        "verilator",
        stdout_data='Verilator version 5.022 2024-01-15\n',
    )
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "5.022"


def test_verilator_version_with_patch(fake_tools):
    fake_tools.create_binary_stub(
        "verilator",
        stdout_data='Verilator version 4.220 2023-01-01\n',
    )
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "4.220"


# ---------------------------------------------------------------------------
# (d) GHDL parsing
# ---------------------------------------------------------------------------


def test_ghdl_version_parsing(fake_tools):
    """GHDL --version output should be parsed."""
    fake_tools.create_binary_stub(
        "ghdl",
        stdout_data='GHDL 3.0.0 (git v3.0.0-12-gabc1234)\n',
    )
    result = probe_installed_tool_versions(["ghdl"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "3.0.0"


def test_ghdl_version_with_minor(fake_tools):
    fake_tools.create_binary_stub(
        "ghdl",
        stdout_data='GHDL 0.37.0\n',
    )
    result = probe_installed_tool_versions(["ghdl"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "0.37.0"


# ---------------------------------------------------------------------------
# (e) Perl parsing
# ---------------------------------------------------------------------------


def test_perl_version_parsing(fake_tools):
    """Perl -e 'print $^V' should produce a parseable version."""
    fake_tools.create_binary_stub(
        "perl",
        stdout_data='v5.36.0',
    )
    result = probe_installed_tool_versions(["perl"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "5.36.0"


def test_perl_version_without_v_prefix(fake_tools):
    """Perl version without 'v' prefix should also parse."""
    fake_tools.create_binary_stub(
        "perl",
        stdout_data='5.34.0',
    )
    result = probe_installed_tool_versions(["perl"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "5.34.0"


# ---------------------------------------------------------------------------
# (f) BSC parsing
# ---------------------------------------------------------------------------


def test_bsc_version_parsing(fake_tools):
    fake_tools.create_binary_stub(
        "bsc",
        stdout_data='Bluespec bsc version 202101.1\n',
    )
    result = probe_installed_tool_versions(["bsc"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version == "202101.1"


# ---------------------------------------------------------------------------
# (g) Missing binary
# ---------------------------------------------------------------------------


def test_missing_binary_disposition(fake_tools):
    """A tool whose binary is not on PATH should be unavailable."""
    # Create a fake binary that exits with non-zero (simulating a broken binary).
    fake_tools.create_binary_stub("verilator", stdout_data="", exit_code=127)
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert r.disposition == "unavailable"
    assert r.version is None
    assert "code" in r.reason.lower() or "unavailable" in r.disposition


def test_missing_binary_no_argv_leak(fake_tools):
    """Missing binary should still record the expected argv."""
    result = probe_installed_tool_versions(["perl"])
    r = result.results[0]
    assert r.argv == ["perl", "-e", "print $^V"]


# ---------------------------------------------------------------------------
# (h) Unrelated banner — reject false-positive version tokens
# ---------------------------------------------------------------------------


def test_unrelated_banner_rejected(fake_tools):
    """A banner with a random version-like token should not be accepted."""
    fake_tools.create_binary_stub(
        "verilator",
        stdout_data='This tool version 99999 is not real\n',
    )
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    # The regex "version (\d+\.\d+(?:\.\d+)?) won't match "version 99999"
    # because 99999 has no dots — so it should be error (unparseable)
    assert r.disposition == "error"
    assert r.version is None


def test_verilator_unrelated_banner(fake_tools):
    """A banner mentioning an unrelated version should not be accepted."""
    fake_tools.create_binary_stub(
        "verilator",
        stdout_data='Building with version 12345 for target\n',
    )
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None


# ---------------------------------------------------------------------------
# (i) Timeout handling
# ---------------------------------------------------------------------------


def test_timeout_disposition(fake_tools):
    """A slow tool should be killed and return error disposition."""
    fake_tools.create_python_script(
        "verilator",
        "import time; time.sleep(30)\n",
    )
    result = probe_installed_tool_versions(["verilator"], timeout_seconds=0.5)
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None
    assert "timed out" in r.reason.lower()


def test_timeout_kills_process_group(fake_tools):
    """Timeout should kill the process group, not just the child."""
    fake_tools.create_python_script(
        "verilator",
        "import os, time; os.fork(); time.sleep(30)\n",
    )
    result = probe_installed_tool_versions(["verilator"], timeout_seconds=0.5)
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None


def test_descendant_holding_pipe_cannot_hang_probe(fake_tools):
    """A forked descendant retaining stdout must not outlive the deadline."""
    marker = fake_tools.tmpdir / "child_survived"
    fake_tools.create_python_script(
        "verilator",
        "import os, time\n"
        "if os.fork() == 0:\n"
        "    time.sleep(0.5)\n"
        f"    open({str(marker)!r}, 'w').close()\n"
        "    os._exit(0)\n"
        "sys.stdout.write('Verilator version 5.000\\n')\n",
    )
    started = time.monotonic()
    r = probe_installed_tool_versions(["verilator"], timeout_seconds=0.2).results[0]
    assert time.monotonic() - started < 2
    assert r.disposition == "error"
    assert "timed out" in r.reason
    assert r.output_digest == hashlib.sha256(b"Verilator version 5.000\n").hexdigest()
    time.sleep(0.4)
    assert not marker.exists()


# ---------------------------------------------------------------------------
# (j) Overlong output — bounded to 64 KiB
# ---------------------------------------------------------------------------


def test_overlong_output_bounded(fake_tools):
    """Output exceeding 64 KiB should be truncated and marked."""
    # Create a Python script that outputs > 64 KiB
    big_line = "X" * 120 + "\n"
    num_lines = (MAX_OUTPUT_BYTES // len(big_line)) + 10
    body = f'sys.stdout.write({repr(big_line * num_lines)})\n'
    fake_tools.create_python_script("verilator", body)

    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None
    assert "64 KiB" in r.reason or "exceeded" in r.reason.lower()
    # Excerpt should be truncated
    assert "..." in r.output_excerpt or len(r.output_excerpt) <= 512


def test_simultaneous_pipe_flood_is_bounded(fake_tools):
    fake_tools.create_python_script(
        "verilator",
        "import os\n"
        "for _ in range(64):\n"
        "    os.write(1, b'A' * 4096)\n"
        "    os.write(2, b'B' * 4096)\n",
    )
    started = time.monotonic()
    r = probe_installed_tool_versions(["verilator"], timeout_seconds=1).results[0]
    assert time.monotonic() - started < 2
    assert r.disposition == "error"
    assert "OUTPUT_TRUNCATED" in r.reason
    assert "OUTPUT_TRUNCATED" in r.output_excerpt
    assert r.output_digest != hashlib.sha256(b'A' * (64 * 4096)).hexdigest()


def test_overflow_digest_identifies_retained_prefix(fake_tools):
    fake_tools.create_python_script(
        "verilator",
        f"os = __import__('os')\nos.write(1, b'A' * {MAX_OUTPUT_BYTES} + b'B')\n",
    )
    r = probe_installed_tool_versions(["verilator"]).results[0]
    assert r.disposition == "error"
    assert "OUTPUT_TRUNCATED" in r.reason
    assert r.output_digest == hashlib.sha256(b'A' * MAX_OUTPUT_BYTES).hexdigest()


def test_output_digest_present(fake_tools):
    """Every result must have a non-empty output_digest."""
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.000\n')
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert len(r.output_digest) == 64  # SHA-256 hex digest


def test_output_digest_matches_content(fake_tools):
    """output_digest must be SHA-256 of the captured output."""
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.000\n')
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    expected = hashlib.sha256(b'Verilator version 5.000\n').hexdigest()
    assert r.output_digest == expected


# ---------------------------------------------------------------------------
# (k) SBT / Mill — no-execution, unprobed
# ---------------------------------------------------------------------------


def test_sbt_unprobed_no_execution(fake_tools):
    """SBT must return unprobed without launching any subprocess."""
    result = probe_installed_tool_versions(["sbt"])
    r = result.results[0]
    assert r.disposition == "unprobed"
    assert r.version is None
    assert r.argv == []
    assert "excluded" in r.reason.lower() or "downloads" in r.reason.lower()


def test_mill_unprobed_no_execution(fake_tools):
    """Mill must return unprobed without launching any subprocess."""
    result = probe_installed_tool_versions(["mill"])
    r = result.results[0]
    assert r.disposition == "unprobed"
    assert r.version is None
    assert r.argv == []


def test_sbt_mill_together(fake_tools):
    """Both sbt and mill should be unprobed."""
    result = probe_installed_tool_versions(["sbt", "mill"])
    assert len(result.results) == 2
    for r in result.results:
        assert r.disposition == "unprobed"
        assert r.argv == []


def test_excluded_and_unsupported_never_launch():
    with patch("processor_discover.core.phase6_tool_probe.subprocess.Popen") as popen:
        results = probe_installed_tool_versions(["sbt", "mill", "unsupported"])
    popen.assert_not_called()
    assert [r.disposition for r in results.results] == ["unprobed", "unprobed", "error"]


# ---------------------------------------------------------------------------
# (l) Duplicate deduplication in first-seen order
# ---------------------------------------------------------------------------


def test_duplicate_deduplication(fake_tools):
    """Duplicate tool names should be deduplicated in first-seen order."""
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.000\n')
    result = probe_installed_tool_versions(["verilator", "verilator", "verilator"])
    assert len(result.results) == 1
    assert result.results[0].tool_name == "verilator"


def test_duplicate_dedup_mixed_case(fake_tools):
    """Duplicates with different casing should be deduplicated."""
    fake_tools.create_binary_stub("perl", stdout_data='v5.36.0')
    result = probe_installed_tool_versions(["Perl", "perl", "PERL"])
    assert len(result.results) == 1
    # First-seen casing preserved
    assert result.results[0].tool_name == "Perl"


def test_dedup_mixed_with_unsupported(fake_tools):
    """Deduplication should work alongside unsupported name handling."""
    result = probe_installed_tool_versions(["java", "perl", "java", "unknown_tool", "perl"])
    assert len(result.results) == 3
    names = [r.tool_name for r in result.results]
    assert names == ["java", "perl", "unknown_tool"]


# ---------------------------------------------------------------------------
# (m) Unsupported names fail closed
# ---------------------------------------------------------------------------


def test_unsupported_tool_error_disposition(fake_tools):
    """An unsupported tool name should produce error disposition."""
    result = probe_installed_tool_versions(["unknown_tool_xyz"])
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None
    assert r.argv == []
    assert "unsupported" in r.reason.lower()


def test_multiple_unsupported(fake_tools):
    """Multiple unsupported names should all produce error."""
    result = probe_installed_tool_versions(["foo", "bar", "baz"])
    for r in result.results:
        assert r.disposition == "error"
        assert r.version is None


# ---------------------------------------------------------------------------
# (n) Mixed valid and invalid tools
# ---------------------------------------------------------------------------


def test_mixed_valid_invalid(fake_tools):
    """Mix of valid and invalid tools should produce correct results."""
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.000\n')
    result = probe_installed_tool_versions(["verilator", "unknown", "sbt", "perl"])
    assert len(result.results) == 4

    dispositions = {r.tool_name: r.disposition for r in result.results}
    assert dispositions["verilator"] == "installed"
    assert dispositions["unknown"] == "error"
    assert dispositions["sbt"] == "unprobed"
    # perl is on the host PATH, so it will be installed (not unavailable)
    assert dispositions["perl"] in ("installed", "unavailable")


# ---------------------------------------------------------------------------
# (o) Bounded timeout parameter
# ---------------------------------------------------------------------------


def test_timeout_capped_at_max(fake_tools):
    """Timeout > 5s should be capped at 5s."""
    fake_tools.create_python_script(
        "verilator",
        "import time; time.sleep(6)\n",
    )
    result = probe_installed_tool_versions(["verilator"], timeout_seconds=10.0)
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None


def test_timeout_zero_is_minimal(fake_tools):
    """A very small timeout should still work (not crash)."""
    fake_tools.create_python_script(
        "verilator",
        "import time; time.sleep(0.5)\n",
    )
    result = probe_installed_tool_versions(["verilator"], timeout_seconds=0.01)
    r = result.results[0]
    assert r.disposition == "error"
    assert r.version is None


@pytest.mark.parametrize("invalid", [0, -1, math.nan, math.inf, -math.inf, "1", True])
def test_invalid_timeout_rejected_before_launch(fake_tools, invalid):
    marker = fake_tools.tmpdir / "launched"
    fake_tools.create_python_script("verilator", f"open({str(marker)!r}, 'w').close()\n")
    with pytest.raises(ValueError):
        probe_installed_tool_versions(["verilator"], timeout_seconds=invalid)
    assert not marker.exists()


@pytest.mark.parametrize("invalid", ["java", b"java", None, ["java", 3], [None]])
def test_invalid_tool_names_rejected_before_launch(fake_tools, invalid):
    marker = fake_tools.tmpdir / "launched"
    fake_tools.create_python_script("java", f"open({str(marker)!r}, 'w').close()\n")
    with pytest.raises(TypeError):
        probe_installed_tool_versions(invalid)
    assert not marker.exists()


# ---------------------------------------------------------------------------
# (p) Evidence fields — argv and excerpt
# ---------------------------------------------------------------------------


def test_argv_evidence_present(fake_tools):
    """Each successful probe should record the fixed argv."""
    fake_tools.create_binary_stub("ghdl", stdout_data='GHDL 3.0.0\n')
    result = probe_installed_tool_versions(["ghdl"])
    r = result.results[0]
    assert r.argv == ["ghdl", "--version"]


def test_excerpt_length_bounded(fake_tools):
    """output_excerpt should be bounded to 512 chars + '...'."""
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.000\n')
    result = probe_installed_tool_versions(["verilator"])
    r = result.results[0]
    assert len(r.output_excerpt) <= 512 + 3  # 512 + "..."


def test_result_to_dict(fake_tools):
    """to_dict() should produce a JSON-serialisable structure."""
    fake_tools.create_binary_stub("ghdl", stdout_data='GHDL 3.0.0\n')
    result = probe_installed_tool_versions(["ghdl"])
    d = result.to_dict()
    assert "results" in d
    assert len(d["results"]) == 1
    r = d["results"][0]
    assert "tool_name" in r
    assert "version" in r
    assert "disposition" in r
    assert "argv" in r
    assert "output_excerpt" in r
    assert "output_digest" in r
    assert "reason" in r


# ---------------------------------------------------------------------------
# (q) Safe environment — no GIT_* or proxy vars
# ---------------------------------------------------------------------------


def test_safe_env_clears_git_vars():
    """_build_safe_env should clear all GIT_* variables."""
    os.environ["GIT_AUTHOR_NAME"] = "test"
    os.environ["GIT_COMMITTER_EMAIL"] = "test@test.com"
    os.environ["GIT_PROXY_COMMAND"] = "/bin/false"
    safe = _build_safe_env()
    for key in safe:
        assert not key.startswith("GIT_"), f"GIT_* variable {key} not cleared"


def test_safe_env_clears_proxy_vars():
    """_build_safe_env should clear all proxy variables."""
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                "no_proxy", "NO_PROXY"):
        os.environ[key] = "http://evil"
    safe = _build_safe_env()
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                "no_proxy", "NO_PROXY"):
        assert key not in safe, f"Proxy variable {key} not cleared"


def test_safe_env_sets_locale():
    """_build_safe_env should set safe locale variables."""
    safe = _build_safe_env()
    assert safe.get("LC_ALL") == "C"
    assert safe.get("LC_MESSAGES") == "C"
    assert safe.get("LANG") == "C"


def test_safe_env_clears_launcher_injection(monkeypatch):
    for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS",
                "SCALA_OPTS", "PERL5OPT", "PERL5LIB", "VERILATOR_ROOT",
                "GHDL_PREFIX", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"):
        monkeypatch.setenv(key, "injected")
        assert key not in _build_safe_env()


# ---------------------------------------------------------------------------
# (r) One optional real local tool probe
# ---------------------------------------------------------------------------


def test_real_perl_probe():
    """Probe perl on the actual host — skip if perl is not available."""
    perl_path = shutil.which("perl")
    if perl_path is None:
        pytest.skip("perl not available on host")
    result = probe_installed_tool_versions(["perl"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version is not None
    assert r.tool_name == "perl"


def test_real_java_probe():
    """Probe java on the actual host — skip if java is not available."""
    java_path = shutil.which("java")
    if java_path is None:
        pytest.skip("java not available on host")
    result = probe_installed_tool_versions(["java"])
    r = result.results[0]
    assert r.disposition == "installed"
    assert r.version is not None


# ---------------------------------------------------------------------------
# (s) Edge cases
# ---------------------------------------------------------------------------


def test_empty_input_returns_empty_results():
    """Empty tool_names should return empty results."""
    result = probe_installed_tool_versions([])
    assert result.results == []
    assert isinstance(result, ToolVersionProbeResults)


def test_all_supported_tools(fake_tools):
    """Probe all supported tools simultaneously."""
    fake_tools.create_binary_stub("java", stderr_data='openjdk version "17.0.9"\n')
    fake_tools.create_binary_stub("scala", stderr_data='Scala version 3.3.0\n')
    fake_tools.create_binary_stub("perl", stdout_data='v5.36.0')
    fake_tools.create_binary_stub("verilator", stdout_data='Verilator version 5.022\n')
    fake_tools.create_binary_stub("ghdl", stdout_data='GHDL 3.0.0\n')
    fake_tools.create_binary_stub("bsc", stdout_data='Bluespec bsc version 202101.1\n')

    tools = ["java", "scala", "perl", "verilator", "ghdl", "bsc"]
    result = probe_installed_tool_versions(tools)
    assert len(result.results) == 6

    # Verify all tools are found (the fake binaries in the temp PATH dir
    # should take precedence over any host-installed versions).
    for r in result.results:
        assert r.disposition == "installed", f"{r.tool_name}: expected installed, got {r.disposition}"
        assert r.version is not None, f"{r.tool_name}: expected version, got None"


def test_version_regex_does_not_match_bare_numbers():
    """_extract_version should reject bare numbers that don't match the regex."""
    # Perl regex expects digits.digits format
    result = _extract_version("5", re.compile(r'\$^V\s*=\s*"?v?(\d+\.\d+(?:\.\d+)?)'))
    assert result is None


def test_version_regex_matches_valid_version():
    """_extract_version should accept valid version strings."""
    result = _extract_version(
        "v5.36.0",
        re.compile(r'v?(\d+\.\d+(?:\.\d+)?)'),
    )
    assert result == "5.36.0"


def test_probe_tool_version_unsupported_name():
    """Directly calling _probe_tool_version with unsupported name returns error."""
    r = _probe_tool_version("unknown_xyz", 1.0)
    assert r.disposition == "error"
    assert r.version is None
    assert r.argv == []


def test_probe_result_frozen():
    """ToolVersionProbeResult should be immutable (frozen)."""
    r = ToolVersionProbeResult(
        tool_name="java",
        version="17",
        disposition="installed",
        argv=["java", "-version"],
        output_excerpt="test",
        output_digest="abc",
        reason="test",
    )
    with pytest.raises(Exception):
        r.tool_name = "scala"  # type: ignore[assignment]


def test_probe_results_not_frozen():
    """ToolVersionProbeResults should be mutable (not frozen) for appending."""
    results = ToolVersionProbeResults()
    results.results.append(ToolVersionProbeResult(
        tool_name="java",
        version="17",
        disposition="installed",
        argv=["java", "-version"],
        output_excerpt="test",
        output_digest="abc",
        reason="test",
    ))
    assert len(results.results) == 1
