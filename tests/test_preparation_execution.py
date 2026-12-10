"""Focused boundary tests for the bounded preparation execution primitive."""

import shutil
import subprocess
import sys
import textwrap

import pytest

from processor_discover.generation.preparation_execution import run_preparation_command
from processor_discover.generation.preparation_isolation import build_preparation_sandbox_argv


def _roots(tmp_path):
    roots = [tmp_path / name for name in ("repo", "config", "scratch")]
    for root in roots:
        root.mkdir()
    return roots


def _skip_if_no_bwrap():
    """Skip the test when Bubblewrap or user namespaces are unavailable."""
    if shutil.which("bwrap") is None:
        pytest.skip("Bubblewrap is unavailable")


def _run_probe(repo, config, scratch):
    """Quick probe to check if Bubblewrap user namespaces work."""
    argv = build_preparation_sandbox_argv(["/bin/true"], repo, config, scratch)
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=10,
    )
    if result.returncode != 0 and b"Operation not permitted" in result.stdout:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 0, result.stdout[:200]


# ---------------------------------------------------------------------------
# Test (a): real sandbox execution — success + failure
# ---------------------------------------------------------------------------

def test_sandboxed_command_success_and_failure(tmp_path):
    """Run a harmless inner command that prints and writes inside scratch,
    then run a command that exits 7.  Prove actual sandboxed execution."""
    _skip_if_no_bwrap()
    repo, config, scratch = _roots(tmp_path)
    _run_probe(repo, config, scratch)

    marker = b"hello-sandbox\n"
    marker_path = str(scratch / "sandbox_marker")
    inner_ok = [
        sys.executable, "-c",
        f"import sys; sys.stdout.buffer.write({marker!r}); "
        f"open({marker_path!r}, 'wb').write({marker!r})",
    ]
    result = run_preparation_command(
        inner_ok, repo, config, scratch,
        timeout_seconds=10.0,
        output_limit_bytes=4096,
    )
    assert result.outcome == "success"
    assert result.exit_code == 0
    assert result.sandbox_started is True
    assert result.output == marker
    assert (scratch / "sandbox_marker").read_bytes() == marker
    assert len(result.argv) > 0
    assert "--info-fd" in result.argv

    # Second command: exits 7 — should be failure.
    inner_fail = [sys.executable, "-c", "import sys; sys.exit(7)"]
    result2 = run_preparation_command(
        inner_fail, repo, config, scratch,
        timeout_seconds=10.0,
        output_limit_bytes=4096,
    )
    assert result2.outcome == "failure"
    assert result2.exit_code == 7
    assert result2.sandbox_started is True


# ---------------------------------------------------------------------------
# Test (b): timeout + output limit
# ---------------------------------------------------------------------------

def test_timeout_and_output_limit(tmp_path):
    """Assert timeout with bounded partial output, and output_limit cap."""
    _skip_if_no_bwrap()
    repo, config, scratch = _roots(tmp_path)
    _run_probe(repo, config, scratch)

    # --- Timeout test: sleep past the deadline ---
    inner_sleep = [sys.executable, "-c", "import sys,time; sys.stdout.write('alive'); sys.stdout.flush(); time.sleep(30)"]
    result_timeout = run_preparation_command(
        inner_sleep, repo, config, scratch,
        timeout_seconds=0.2,
        output_limit_bytes=4096,
    )
    assert result_timeout.outcome == "timeout"
    assert result_timeout.exit_code is None
    assert result_timeout.sandbox_started is True
    # Output should be bounded (at most 4096 bytes).
    assert len(result_timeout.output) <= 4096
    assert result_timeout.elapsed_seconds < 2.0

    # --- Output limit test: emit well over 128 bytes ---
    inner_big = [
        sys.executable, "-c",
        "import sys; sys.stdout.buffer.write(b'A' * 1024)",
    ]
    result_limit = run_preparation_command(
        inner_big, repo, config, scratch,
        timeout_seconds=10.0,
        output_limit_bytes=128,
    )
    assert result_limit.outcome == "output_limit"
    assert result_limit.exit_code is None
    assert result_limit.sandbox_started is True
    assert len(result_limit.output) <= 128
    assert result_limit.output_bytes_seen > 128

    # The cap is inclusive when the child exits immediately afterward.
    exact = run_preparation_command(
        [sys.executable, "-c", "import os; os.write(1, b'B' * 128)"],
        repo, config, scratch, timeout_seconds=10.0, output_limit_bytes=128,
    )
    assert exact.outcome == "success"
    assert exact.output == b"B" * 128


# ---------------------------------------------------------------------------
# Test (c): fake Bubblewrap that exits 0 without info JSON → blocked
# ---------------------------------------------------------------------------

def test_fake_bwrap_no_info_json_blocked(tmp_path):
    """A fake Bubblewrap that exits 0 without writing info JSON must
    return blocked with sandbox_started=False and no host fallback."""
    repo, config, scratch = _roots(tmp_path)

    fake_bwrap = tmp_path / "fake-bwrap"
    fake_bwrap.write_text(
        textwrap.dedent("""\
            #!/usr/bin/env python3
            import sys
            # Exit 0 without writing anything to info-fd.
            sys.exit(0)
        """),
        encoding="utf-8",
    )
    fake_bwrap.chmod(0o755)

    result = run_preparation_command(
        [sys.executable, "-c", "print('hello')"],
        repo, config, scratch,
        timeout_seconds=10.0,
        output_limit_bytes=4096,
        bwrap_path=str(fake_bwrap),
    )
    assert result.outcome == "blocked"
    assert result.exit_code is None
    assert result.sandbox_started is False
    assert result.output == b""
    assert result.argv[0] == str(fake_bwrap)

    with pytest.raises(ValueError, match="non-empty"):
        run_preparation_command([], repo, config, scratch, timeout_seconds=1.0, output_limit_bytes=100)
    with pytest.raises(ValueError, match="bool"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=True, output_limit_bytes=100)
    with pytest.raises(ValueError, match="finite"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=float("inf"), output_limit_bytes=100)
    with pytest.raises(ValueError, match="positive"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=0, output_limit_bytes=100)
    with pytest.raises(ValueError, match="positive int"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=1.0, output_limit_bytes=True)
    with pytest.raises(ValueError, match="positive int"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=1.0, output_limit_bytes=1.5)
    with pytest.raises(ValueError, match="positive int"):
        run_preparation_command(["/bin/true"], repo, config, scratch, timeout_seconds=1.0, output_limit_bytes=0)
