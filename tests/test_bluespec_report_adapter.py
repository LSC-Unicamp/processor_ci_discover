"""Tests for bluespec report adapter – end-to-end integration between
``process_bluespec_project`` and the DiscoveryReport CandidateResult.

Focused tests:
  - two ordered attempts including failed retry  (exact argv / cwd)
  - unavailable / timeout → no successful candidate, evidence still recorded
  - legacy no-sink — omitting invocation_evidence unchanged
  - exact argv preservation across iterations (via _try_compile_with_iterations)
  - cwd captured correctly
  - end-to-end: .bsv branch produces saved report with invocations
"""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from processor_discover.core.api import CandidateResult
from processor_discover.core.output import save_discovery_report
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.lang.bluespec_manager import (
    process_bluespec_project,
    _try_compile_with_iterations,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_bsv(tmp_path: Path, name: str, content: str = "") -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content or f"module {name}() ; endmodule\n")
    return p


# ---------------------------------------------------------------------------
# 1. Two ordered attempts including failed retry — exact argv / cwd
# ---------------------------------------------------------------------------

def test_two_ordered_attempts_evidence_records(tmp_path: Path):
    """:func:`process_bluespec_project` with ``invocation_evidence`` list
    collects two evidence dicts (failure → success) and returns a usable
    config."""

    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    _write_bsv(tmp_path, "Helper.bsv", "module mkHelper() ; endmodule\n")

    evidence: list[dict] = []
    call_num = [0]

    def side_effect(*args, **kwargs):
        call_num[0] += 1
        m = MagicMock()
        if call_num[0] == 1:
            m.returncode = 1
            m.stdout = ""
            m.stderr = 'Error: Cannot find package "Helper"'
        else:
            m.returncode = 0
            m.stdout = "ok\n"
            m.stderr = ""
        return m

    first_argv: list[str] | None = None
    first_cwd: str | None = None

    with (
        patch("subprocess.run", side_effect=side_effect),
        patch(
            "processor_discover.lang.bluespec_manager.parse_bsc_errors",
            return_value={
                "packages": ["Helper"],
                "types": [],
                "variables": [],
                "macros": [],
                "includes": [],
            },
        ),
        patch(
            "processor_discover.lang.bluespec_manager.find_bsv_package_file",
            side_effect=lambda d, p, f: "Helper_dir",
        ),
    ):
        config = process_bluespec_project(
            str(tmp_path), "test_repo", invocation_evidence=evidence
        )

    assert len(evidence) == 2
    # First invocation is a failure
    assert evidence[0]["outcome"] == "failure"
    assert evidence[0]["exit_code"] == 1
    first_argv = evidence[0]["argv"]
    first_cwd = evidence[0]["cwd"]

    # Second invocation is a success
    assert evidence[1]["outcome"] == "success"
    assert evidence[1]["exit_code"] == 0

    # Verify exact argv starts with bsc
    assert first_argv and first_argv[0] == "bsc"
    assert "mkTop" in first_argv

    # Verify cwd is the repo directory
    assert first_cwd is not None
    assert first_cwd == str(tmp_path)

    # config is still a legacy 2.0 / usable dict
    assert "is_simulable" in config


# ---------------------------------------------------------------------------
# 2. Unavailable / timeout → no successful candidate, evidence recorded
# ---------------------------------------------------------------------------

def test_unavailable_bsc_no_successful_candidate(tmp_path: Path):
    """When ``bsc`` is unavailable (FileNotFoundError), evidence records
    the failure and ``is_simulable`` is False."""

    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")

    evidence: list[dict] = []

    def raise_not_found(*a, **kw):
        raise FileNotFoundError("bsc: not found")

    with patch("subprocess.run", side_effect=raise_not_found):
        config = process_bluespec_project(
            str(tmp_path), "demo_repo", invocation_evidence=evidence
        )

    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["outcome"] == "unavailable"
    assert rec["exit_code"] is None
    assert "bsc" in rec["reason"].lower() or "not found" in rec["reason"].lower()

    assert config.get("is_simulable") is False


def test_timeout_bsc_no_successful_candidate(tmp_path: Path):
    """When ``bsc`` times out, evidence records timeout and config is unusable."""

    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")

    evidence: list[dict] = []

    err = subprocess.TimeoutExpired(cmd=["bsc"], timeout=30)
    err.stdout = "Timed out\n"
    err.stderr = ""

    with patch("subprocess.run", side_effect=err):
        config = process_bluespec_project(
            str(tmp_path), "demo_repo", invocation_evidence=evidence
        )

    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["outcome"] == "timeout"
    assert rec["exit_code"] is None
    assert "timed out" in rec["reason"].lower() or "timeout" in rec["reason"].lower()

    assert config.get("is_simulable") is False


# ---------------------------------------------------------------------------
# 3. Legacy no-sink — omitting invocation_evidence still works
# ---------------------------------------------------------------------------

def test_legacy_no_sink_unchanged_behavior(tmp_path: Path):
    """Omitting ``invocation_evidence`` produces same return shape as before."""

    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")

    mock = MagicMock(returncode=0, stdout="", stderr="")

    with (
        patch("subprocess.run", return_value=mock),
        patch(
            "processor_discover.lang.bluespec_manager.parse_bsc_errors",
            return_value={
                "packages": [],
                "types": [],
                "variables": [],
                "macros": [],
                "includes": [],
            },
        ),
    ):
        config = process_bluespec_project(str(tmp_path), "demo_repo")

    assert "is_simulable" in config
    assert "top_module" in config


# ---------------------------------------------------------------------------
# 4. Exact argv preservation across iterations
# ---------------------------------------------------------------------------

def test_evidence_argv_matches_subprocess_call(tmp_path: Path):
    """Each evidence dict's argv matches the ``subprocess.run`` argv exactly."""

    files = [
        str(_write_bsv(tmp_path, "A.bsv")),
        str(_write_bsv(tmp_path, "B.bsv")),
    ]

    evidence: list[dict] = []
    captured_argv: list[list[str]] = []

    def capture_run(*args, **kwargs):
        captured_argv.append(list(args[0]))
        m = MagicMock()
        m.returncode = 0
        m.stdout = "ok\n"
        m.stderr = ""
        return m

    with patch("subprocess.run", side_effect=capture_run):
        _try_compile_with_iterations(
            str(tmp_path),
            "A",
            str(tmp_path / "A.bsv"),
            files,
            timeout=30,
            invocation_evidence=evidence,
        )

    assert len(captured_argv) == 1
    assert len(evidence) == 1
    assert evidence[0]["argv"] == captured_argv[0]


# ---------------------------------------------------------------------------
# 5. cwd is captured correctly
# ---------------------------------------------------------------------------

def test_evidence_cwd_matches_directory(tmp_path: Path):
    """Evidence cwd matches the directory passed to _try_compile_with_iterations."""

    evidence: list[dict] = []
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    mock = MagicMock(returncode=0, stdout="", stderr="")

    with patch("subprocess.run", return_value=mock):
        _try_compile_with_iterations(
            str(tmp_path),
            "Top",
            "Top.bsv",
            ["Top.bsv"],
            timeout=30,
            invocation_evidence=evidence,
        )

    assert evidence[0]["cwd"] == str(tmp_path)


# ---------------------------------------------------------------------------
# 6. End-to-end: .bsv branch produces saved report with invocations
# ---------------------------------------------------------------------------

def test_e2e_bluespec_branch_saved_report(tmp_path: Path):
    """Call the .bsv branch of config_generator through generate_processor_config,
    verify the saved report on disk contains the expected invocations, and
    validate that CandidateResult.exit_code / errors reflect the actual gate."""

    try:
        import jsonschema  # noqa: F401
    except ImportError:
        pytest.skip("jsonschema not installed")

    # Create BSV files with mk-prefixed module names so extract_bluespec_modules
    # picks them up (the module extractor filters for 'mk' prefix).
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    _write_bsv(tmp_path, "ALU.bsv", "module mkALU() ; endmodule\n")

    config_path = tmp_path / "output"

    call_num = [0]

    def side_effect(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", [])
        if isinstance(cmd, list) and cmd[0] == "verilator":
            m = MagicMock()
            m.returncode = 0
            m.stdout = ""
            m.stderr = ""
            return m
        call_num[0] += 1
        m = MagicMock()
        if call_num[0] == 1:
            # First bsc attempt: missing package dependency
            m.returncode = 1
            m.stdout = ""
            m.stderr = 'Error: Cannot find package "Helper"\\n'
        else:
            # Second bsc attempt (after adding include dir): success
            m.returncode = 0
            m.stdout = "Generated Verilog\\n"
            m.stderr = ""
        return m

    with (
        patch("subprocess.run", side_effect=side_effect),
        patch(
            "processor_discover.lang.bluespec_manager.parse_bsc_errors",
            return_value={
                "packages": ["Helper"],
                "types": [],
                "variables": [],
                "macros": [],
                "includes": [],
            },
        ),
        patch(
            "processor_discover.lang.bluespec_manager.find_bsv_package_file",
            side_effect=lambda d, p, f: "Helper_dir",
        ),
        patch("shutil.which", return_value="/usr/bin/verilator"),
        patch("os.path.isfile", return_value=True),
    ):
        config = generate_processor_config(
            url="https://example.invalid/demo",
            config_path=str(config_path),
            local_repo=str(tmp_path),
            core_name="demo_repo",
            plot_graph=False,
            add_to_config=True,
            max_candidates=1,
        )

    # --- Read the saved report from disk (not manually rebuilt) ---
    report_path = config_path / "discovery" / "demo_repo" / "report.json"
    assert report_path.exists(), f"Report not saved at {report_path}"

    schema_path = (
        Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
    )
    schema = json.loads(schema_path.read_text())
    data = json.loads(report_path.read_text())
    jsonschema.validate(data, schema)

    # --- Assertions that exercise the gate-correctness requirements ---

    candidates = data["candidates"]
    assert len(candidates) >= 1

    # Two invocations recorded (failure → success)
    assert len(candidates[0]["invocations"]) == 2

    # First invocation is a failure, second is success
    assert candidates[0]["invocations"][0]["outcome"] == "failure"
    assert candidates[0]["invocations"][1]["outcome"] == "success"

    # exit_code in the second (successful) invocation is 0
    assert candidates[0]["invocations"][1]["exit_code"] == 0

    # The first attempt has a reason from the evidence
    assert candidates[0]["invocations"][0]["reason"]
    reason_lower = candidates[0]["invocations"][0]["reason"].lower()
    assert "failed" in reason_lower or "compilation" in reason_lower or "error" in reason_lower

    # Errors list is empty when at least one attempt succeeded
    # (config_generator logic: errors only set when ALL attempts fail)
    assert candidates[0]["errors"] == []

    # Every invocation has the required bsc fields
    for inv in candidates[0]["invocations"]:
        assert inv["command"] == "bsc"
        assert inv["argv"]
        assert "exit_code" in inv
        assert "outcome" in inv
        assert "reason" in inv
        assert "raw_log" in inv
        assert "cwd" in inv

    # Report-level: compilation_success because at least one attempt succeeded
    assert candidates[0]["status"] == "compilation_success"
    assert candidates[0]["exit_code"] == 0


@pytest.mark.parametrize("failure, outcome", [
    (FileNotFoundError("bsc missing"), "unavailable"),
    (subprocess.TimeoutExpired(["bsc"], 1), "timeout"),
])
def test_e2e_failed_bsc_keeps_inconclusive_report(tmp_path: Path, failure, outcome):
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    with patch("subprocess.run", side_effect=failure):
        config = generate_processor_config(
            url="https://example.invalid/demo", config_path=str(output),
            local_repo=str(tmp_path), core_name="demo_repo", add_to_config=False,
        )
    assert config["discovery"]["has_successful_candidate"] is False
    report = json.loads((output / "discovery" / "demo_repo" / "report.json").read_text())
    candidate = report["candidates"][0]
    assert candidate["status"] == "inconclusive"
    assert candidate["exit_code"] is None
    assert candidate["errors"]
    assert candidate["invocations"][0]["outcome"] == outcome
    assert candidate["invocations"][0]["exit_code"] is None
