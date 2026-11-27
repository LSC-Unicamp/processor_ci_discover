"""Regression tests for the subprocess runner process-group targeting fix.

These tests target the bug introduced in commit 2d04b6b where
``pgid = os.getpid()`` captured the *parent* PID before the child was
forked, causing ``os.killpg(pgid, ...)`` to signal the wrong group.

The fix uses ``start_new_session=True`` on POSIX, so the child becomes
its own session and process-group leader; ``proc.pid`` is then the
correct group ID.

Tests cover both ``ghdl_runner._run`` and ``verilator_runner._run``
(their signatures differ only slightly).
"""

import os
import signal
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import List, Tuple, Optional

import pytest

# ---------------------------------------------------------------------------
# Test fixtures: reusable subprocess patterns that exercise _run internals
# ---------------------------------------------------------------------------


def _python_script(tmp_path: Path, name: str, body: str) -> Path:
    """Write *body* as a small Python script and return its path."""
    p = tmp_path / name
    p.write_text(textwrap.dedent(body))
    return p


# ---------------------------------------------------------------------------
# ghdl_runner tests — signature: _run(cmd, cwd, timeout, invocations,
#                                 source_files, include_dirs)
# ---------------------------------------------------------------------------

@pytest.fixture
def ghdl_run():
    """Import ghdl_runner._run into the test function scope."""
    from processor_discover.runners import ghdl_runner
    return ghdl_runner._run


@pytest.fixture
def verilator_run():
    """Import verilator_runner._run into the test function scope."""
    from processor_discover.runners import verilator_runner
    return verilator_runner._run


# ---------------------------------------------------------------------------
# 1. Fast success — command exits 0
# ---------------------------------------------------------------------------

def test_ghdl_fast_success(ghdl_run, tmp_path):
    script = _python_script(tmp_path, "ok.py", "import sys; sys.exit(0)\n")
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 0
    assert "[TIMEOUT]" not in out


def test_verilator_fast_success(verilator_run, tmp_path):
    script = _python_script(tmp_path, "ok.py", "import sys; sys.exit(0)\n")
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 0
    assert "[TIMEOUT]" not in out


@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_expired_budget_does_not_record_unlaunched_command(request, runner_fixture, tmp_path):
    runner = request.getfixturevalue(runner_fixture)
    invocations = []
    from unittest.mock import patch
    with patch("subprocess.Popen", side_effect=AssertionError("command was launched")):
        rc, output = runner(["unused-tool"], str(tmp_path), 0, invocations=invocations)
    assert rc != 0 and "[TIMEOUT]" in output
    assert invocations == []


@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_fractional_run_budget_bounds_partial_output(request, runner_fixture, tmp_path):
    runner = request.getfixturevalue(runner_fixture)
    script = _python_script(tmp_path, "slow.py", "import time; print('partial', flush=True); time.sleep(2)\n")
    from processor_discover.core.api import RunContext
    context = RunContext(repo_root=tmp_path, run_timeout=0.3)
    context.start_deadline()
    invocations = []
    started = time.monotonic()
    rc, output = runner([sys.executable, str(script)], cwd=str(tmp_path),
                        timeout=context.command_timeout(10), invocations=invocations)
    assert rc != 0 and "partial" in output
    assert time.monotonic() - started < 1.5
    assert context.note_invocation(invocations[-1])
    assert context.stop_reason == "run_timeout"


@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_exited_leader_with_inherited_stdout_obeys_timeout(
    request, runner_fixture, tmp_path
):
    """A child retaining the pipe must not extend the command deadline."""
    runner = request.getfixturevalue(runner_fixture)
    script = _python_script(
        tmp_path,
        "inherited_pipe.py",
        """
        import subprocess
        import sys
        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])
        print('leader-output', flush=True)
        """,
    )
    start = time.monotonic()
    rc, output = runner([sys.executable, str(script)], cwd=str(tmp_path), timeout=1)
    elapsed = time.monotonic() - start
    assert rc != 0
    assert "leader-output" in output
    assert elapsed < 2.5


# ---------------------------------------------------------------------------
# 2. Fast failure — command exits non-zero
# ---------------------------------------------------------------------------

def test_ghdl_fast_failure(ghdl_run, tmp_path):
    script = _python_script(tmp_path, "fail.py", "import sys; sys.exit(42)\n")
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 42


def test_verilator_fast_failure(verilator_run, tmp_path):
    script = _python_script(tmp_path, "fail.py", "import sys; sys.exit(7)\n")
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 7


# ---------------------------------------------------------------------------
# 3. Silent timeout — process produces no output and blocks forever
# ---------------------------------------------------------------------------

def test_ghdl_silent_timeout(ghdl_run, tmp_path):
    """A process that sleeps indefinitely must be killed after timeout."""
    script = _python_script(
        tmp_path, "sleep.py", "import time; time.sleep(3600)\n"
    )
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    assert rc == 1  # timeout → rc=1 (reporting)
    # The invocation list should record timeout outcome.
    # We can verify by looking at the output — after SIGKILL,
    # the process should have no output (silent).


def test_verilator_silent_timeout(verilator_run, tmp_path):
    script = _python_script(
        tmp_path, "sleep.py", "import time; time.sleep(3600)\n"
    )
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    assert rc == 1


# ---------------------------------------------------------------------------
# 4. Partial-line timeout — child writes a partial line, then blocks
# ---------------------------------------------------------------------------

def test_ghdl_partial_line_timeout(ghdl_run, tmp_path):
    """A process that writes a partial line (no newline) then blocks must
    be killed and the partial line must appear in output."""
    script = _python_script(
        tmp_path, "partial.py",
        "import sys; sys.stdout.write('hello'); sys.stdout.flush()\n"
        "import time; time.sleep(3600)\n",
    )
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    assert rc == 1  # timeout outcome
    assert "hello" in out


def test_verilator_partial_line_timeout(verilator_run, tmp_path):
    script = _python_script(
        tmp_path, "partial.py",
        "import sys; sys.stdout.write('world'); sys.stdout.flush()\n"
        "import time; time.sleep(3600)\n",
    )
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    assert rc == 1
    assert "world" in out


# ---------------------------------------------------------------------------
# 5. Child that keeps stdout open — never writes newline, keeps pipe open
# ---------------------------------------------------------------------------

def test_ghdl_child_keeps_stdout_open(ghdl_run, tmp_path):
    """A child that opens its own copy of stdout and keeps it open should
    not hang forever — the parent's pipe should close and communicate()
    should still return after timeout."""
    script = _python_script(
        tmp_path, "keep_open.py",
        # Open /dev/null (or a new fd) to keep the write end alive.
        "import os, time, sys\n"
        "if os.name == 'posix':\n"
        "    fd = os.open(os.devnull, os.O_WRONLY)\n"
        "    os.dup2(fd, sys.stdout.fileno())\n"
        "    os.close(fd)\n"
        "time.sleep(3600)\n",
    )
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    # Must time out cleanly, not hang.
    assert rc == 1


def test_verilator_child_keeps_stdout_open(verilator_run, tmp_path):
    script = _python_script(
        tmp_path, "keep_open.py",
        "import os, time, sys\n"
        "if os.name == 'posix':\n"
        "    fd = os.open(os.devnull, os.O_WRONLY)\n"
        "    os.dup2(fd, sys.stdout.fileno())\n"
        "    os.close(fd)\n"
        "time.sleep(3600)\n",
    )
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )
    assert rc == 1


# ---------------------------------------------------------------------------
# 6. Missing executable — FileNotFoundError
# ---------------------------------------------------------------------------

def test_ghdl_missing_executable(ghdl_run, tmp_path):
    rc, out = ghdl_run(
        ["/nonexistent/binary_abc123"],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 127
    assert "[UNAVAILABLE]" in out


def test_verilator_missing_executable(verilator_run, tmp_path):
    rc, out = verilator_run(
        ["/nonexistent/binary_abc123"],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 127
    assert "[UNAVAILABLE]" in out


# ---------------------------------------------------------------------------
# 7. Literal '[TIMEOUT]' in stdout must NOT classify outcome as timeout
# ---------------------------------------------------------------------------

def test_ghdl_literal_timeout_in_output(ghdl_run, tmp_path):
    """A process that prints '[TIMEOUT]' and exits 0 must be success."""
    script = _python_script(
        tmp_path, "print_timeout.py",
        "print('[TIMEOUT] This is just text'); exit(0)\n",
    )
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 0  # success, despite literal '[TIMEOUT]' in output


def test_verilator_literal_timeout_in_output(verilator_run, tmp_path):
    script = _python_script(
        tmp_path, "print_timeout.py",
        "print('[TIMEOUT] This is just text'); exit(0)\n",
    )
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
    )
    assert rc == 0


# ---------------------------------------------------------------------------
# 8. Process-group cleanup — verify child's pgid, not parent's
# ---------------------------------------------------------------------------

def _parent_pgids() -> List[int]:
    """Return the parent process group's leader PID and all PIDs in it."""
    # pgid of the current (parent) process
    return [os.getpgrp()]


def test_ghdl_process_group_is_child_not_parent(tmp_path):
    """Running ghdl_runner._run must not send signals to the parent
    process group.  We verify by checking that the parent process group
    survives a timeout kill."""
    from processor_discover.runners import ghdl_runner
    _run = ghdl_runner._run

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")
    parent_pgids = _parent_pgids()

    # Run a child that will timeout — this kills the child's group.
    _run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )

    # If we get here, the parent group survived.
    # Verify we can still signal the parent group (it's alive).
    parent_pgid = parent_pgids[0]
    assert parent_pgid > 0
    # A SIGSTOP then SIGCONT on our own pgid must succeed (proving it's alive).
    subprocess.run(
        [sys.executable, "-c", f"import os; os.killpg({parent_pgid}, 0)"],
        check=True,
        timeout=5,
    )


def test_verilator_process_group_is_child_not_parent(tmp_path):
    from processor_discover.runners import verilator_runner
    _run = verilator_runner._run

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")
    parent_pgids = _parent_pgids()

    _run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
    )

    parent_pgid = parent_pgids[0]
    assert parent_pgid > 0
    subprocess.run(
        [sys.executable, "-c", f"import os; os.killpg({parent_pgid}, 0)"],
        check=True,
        timeout=5,
    )


# ---------------------------------------------------------------------------
# 9. Invocation records — timeout outcome, not rc=0
# ---------------------------------------------------------------------------

def test_ghdl_timeout_invocation_has_nonzero_rc(ghdl_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
        invocations=invocations,
    )
    assert rc == 1  # timeout → rc=1
    assert len(invocations) == 1
    assert invocations[0].outcome == "timeout"


def test_verilator_timeout_invocation_has_nonzero_rc(verilator_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=1,
        invocations=invocations,
    )
    assert rc == 1
    assert len(invocations) == 1
    assert invocations[0].outcome == "timeout"


# ---------------------------------------------------------------------------
# 10. Invocation records — success outcome preserves rc=0
# ---------------------------------------------------------------------------

def test_ghdl_success_invocation_rc(ghdl_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "ok.py", "print('hello'); exit(0)\n")
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 0
    assert len(invocations) == 1
    assert invocations[0].outcome == "success"
    assert invocations[0].exit_code == 0


def test_verilator_success_invocation_rc(verilator_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "ok.py", "print('hello'); exit(0)\n")
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 0
    assert len(invocations) == 1
    assert invocations[0].outcome == "success"


# ---------------------------------------------------------------------------
# 11. Invocation records — failure outcome preserves real rc
# ---------------------------------------------------------------------------

def test_ghdl_failure_invocation_rc(ghdl_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "fail.py", "exit(42)\n")
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 42
    assert len(invocations) == 1
    assert invocations[0].outcome == "failure"
    assert invocations[0].exit_code == 42


def test_verilator_failure_invocation_rc(verilator_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "fail.py", "exit(13)\n")
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 13
    assert len(invocations) == 1
    assert invocations[0].outcome == "failure"
    assert invocations[0].exit_code == 13


# ---------------------------------------------------------------------------
# 12. Invocation records — unavailable outcome
# ---------------------------------------------------------------------------

def test_ghdl_unavailable_invocation(ghdl_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    rc, out = ghdl_run(
        ["/nonexistent/binary_xyz"],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 127
    assert len(invocations) == 1
    assert invocations[0].outcome == "unavailable"
    assert invocations[0].exit_code == 127


def test_verilator_unavailable_invocation(verilator_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    invocations: List[CandidateInvocationRecord] = []

    rc, out = verilator_run(
        ["/nonexistent/binary_xyz"],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert rc == 127
    assert len(invocations) == 1
    assert invocations[0].outcome == "unavailable"


# ---------------------------------------------------------------------------
# 13. Grandchild cleanup — grandchildren survive parent's timeout kill
# ---------------------------------------------------------------------------


def test_ghdl_grandchild_survives_timeout_kill(ghdl_run, tmp_path):
    """A grandchild spawned by a subprocess's subprocess should survive
    the parent's SIGKILL when ``start_new_session=True`` is used, because
    each subprocess spawns its children in separate sessions/groups.

    This tests the fix for the "early return in _kill_process_group" blocker —
    the group kill targets the subprocess's group; grandchildren in their own
    groups must remain alive (and be killed by their own group's kill when
    they eventually terminate).
    """
    import signal

    pid_file = tmp_path / "gc_pid.txt"
    script = tmp_path / "block.py"
    script.write_text(
        f'import subprocess, time, sys, os\n'
        f'grandchild = subprocess.Popen(\n'
        f'    [sys.executable, "-c", "import time; time.sleep(3600)"],\n'
        f'    start_new_session=True,\n'
        f')\n'
        f'with open(r"{pid_file}", "w") as _f:\n'
        f'    _f.write(str(grandchild.pid))\n'
        f'    _f.flush()\n'
        f'    os.fsync(_f.fileno())\n'
        f'time.sleep(3600)\n'
    )

    invocations = []
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=3,
        invocations=invocations,
    )
    assert rc == 1
    assert "new session" in invocations[-1].cleanup_limitation  # timeout → SIGKILL

    assert pid_file.exists(), "Grandchild PID file was not written"
    gc_pid = int(pid_file.read_text().strip())

    try:
        os.kill(gc_pid, 0)  # signal 0: does process exist?
    except ProcessLookupError:
        pytest.fail(
            f"Grandchild (PID {gc_pid}) was killed by process group kill. "
            f"Process group targeting may be incorrect."
        )
    else:
        try:
            os.kill(gc_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def test_verilator_grandchild_survives_timeout_kill(verilator_run, tmp_path):
    import signal

    pid_file = tmp_path / "gc_pid.txt"
    script = tmp_path / "block.py"
    script.write_text(
        f'import subprocess, time, sys, os\n'
        f'grandchild = subprocess.Popen(\n'
        f'    [sys.executable, "-c", "import time; time.sleep(3600)"],\n'
        f'    start_new_session=True,\n'
        f')\n'
        f'with open(r"{pid_file}", "w") as _f:\n'
        f'    _f.write(str(grandchild.pid))\n'
        f'    _f.flush()\n'
        f'    os.fsync(_f.fileno())\n'
        f'time.sleep(3600)\n'
    )

    invocations = []
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=3,
        invocations=invocations,
    )
    assert rc == 1
    assert "new session" in invocations[-1].cleanup_limitation

    assert pid_file.exists(), "Grandchild PID file was not written"
    gc_pid = int(pid_file.read_text().strip())

    try:
        os.kill(gc_pid, 0)
    except ProcessLookupError:
        pytest.fail(
            f"Grandchild (PID {gc_pid}) was killed by process group kill."
        )
    else:
        try:
            os.kill(gc_pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


# ---------------------------------------------------------------------------
# 14. Invocation records — interrupted outcome (KeyboardInterrupt)
# ---------------------------------------------------------------------------


def test_ghdl_interrupted_invocation(ghdl_run, tmp_path):
    """When a KeyboardInterrupt occurs, the outcome should be 'interrupted'."""
    from processor_discover.core.api import CandidateInvocationRecord
    from unittest.mock import patch

    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")

    with patch("processor_discover.runners.ghdl_runner._read_with_timeout") as mock_read:
        mock_read.side_effect = KeyboardInterrupt("User interrupted")

        rc, out = ghdl_run(
            [sys.executable, str(script)],
            cwd=str(tmp_path),
            timeout=30,
            invocations=invocations,
        )
        assert rc == 1  # interrupted → rc=1
        assert len(invocations) == 1
        assert invocations[0].outcome == "interrupted"


def test_verilator_interrupted_invocation(verilator_run, tmp_path):
    from processor_discover.core.api import CandidateInvocationRecord
    from unittest.mock import patch

    invocations: List[CandidateInvocationRecord] = []

    script = _python_script(tmp_path, "sleep.py", "import time; time.sleep(3600)\n")

    with patch("processor_discover.runners.verilator_runner._read_with_timeout") as mock_read:
        mock_read.side_effect = KeyboardInterrupt("User interrupted")

        rc, out = verilator_run(
            [sys.executable, str(script)],
            cwd=str(tmp_path),
            timeout=30,
            invocations=invocations,
        )
        assert rc == 1
        assert len(invocations) == 1
        assert invocations[0].outcome == "interrupted"


# ---------------------------------------------------------------------------
# 15. Output-flood regression — bounded stdout with retained evidence
# ---------------------------------------------------------------------------

# Payload: 1.1 MiB of deterministic padding — reliably exceeds 1 MiB cap
_PAYLOAD_BYTES = int(1.1 * 1024 * 1024)   # 1153434 bytes
# The retained stdout cap enforced by both runners.
_MAX_OUTPUT_BYTES = 1 * 1024 * 1024       # 1 MiB


def test_ghdl_output_flood(ghdl_run, tmp_path):
    """Regression: output must be capped at 1 MiB with 'output_limit' outcome.

    The child writes ~1.1 MiB and exits. The runner retains a bounded
    prefix and tail, records ``output_limit``, and returns nonzero.
    """
    from processor_discover.core.api import CandidateInvocationRecord

    line = "A" * 120 + "\n"
    payload = line * (_PAYLOAD_BYTES // len(line) + 2)
    script = _python_script(
        tmp_path, "flood.py",
        'import sys\n'
        f'sys.stdout.write({repr(payload + "TAIL_SENTINEL\\n")})\n'
        'sys.exit(0)\n',
    )
    invocations: List[CandidateInvocationRecord] = []
    rc, out = ghdl_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert len(invocations) == 1
    assert len(out.encode("utf-8")) <= _MAX_OUTPUT_BYTES, (
        f"Expected ≤{_MAX_OUTPUT_BYTES} bytes but got {len(out.encode('utf-8'))}"
    )
    assert rc != 0
    assert invocations[0].outcome == "output_limit"
    assert out.startswith("A" * 120)
    assert "TAIL_SENTINEL" in out
    assert "[OUTPUT_LIMIT]" in out


def test_verilator_output_flood(verilator_run, tmp_path):
    """Regression: Verilator runner must cap subprocess stdout at 1 MiB.

    Same deterministic payload and bounded evidence contract as GHDL.
    """
    from processor_discover.core.api import CandidateInvocationRecord

    line = "A" * 120 + "\n"
    payload = line * (_PAYLOAD_BYTES // len(line) + 2)
    script = _python_script(
        tmp_path, "flood.py",
        'import sys\n'
        f'sys.stdout.write({repr(payload + "TAIL_SENTINEL\\n")})\n'
        'sys.exit(0)\n',
    )
    invocations: List[CandidateInvocationRecord] = []
    rc, out = verilator_run(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )
    assert len(invocations) == 1
    assert len(out.encode("utf-8")) <= _MAX_OUTPUT_BYTES, (
        f"Expected ≤{_MAX_OUTPUT_BYTES} bytes but got {len(out.encode('utf-8'))}"
    )
    assert rc != 0
    assert invocations[0].outcome == "output_limit"
    assert out.startswith("A" * 120)
    assert "TAIL_SENTINEL" in out
    assert "[OUTPUT_LIMIT]" in out


# ---------------------------------------------------------------------------
# 16. Output-limit boundary — precise byte-threshold tests
# ---------------------------------------------------------------------------

# The output-limit cap (1 MiB).  Same cap that flood tests above target.
_OUTPUT_LIMIT_CAP: int = 1 * 1024 * 1024  # 1,048,576

# Below-cap payloads must classify as success.
# 950,000 bytes guards DIS-P2C-003: previously 950,000 bytes was classified
# as output_limit prematurely.
_EXACTLY_950K: int = 950_000
# Exactly at the cap boundary — 1 MiB must succeed, not truncate.
_EXACTLY_CAP: int = 1 * 1024 * 1024  # 1,048,576
# Just over the cap must classify as output_limit.
_OVER_CAP: int = 1 * 1024 * 1024 + 1  # 1,048,577


def _write_exact_bytes(n: int) -> str:
    """Return Python source that writes exactly *n* ASCII bytes to stdout and exits 0.

    Uses ``sys.stdout.buffer.write`` so every ``b'X'`` maps to 1 byte on
    all platforms (no newline translation).
    """
    return (
        f"import sys\n"
        f'sys.stdout.buffer.write(b"X" * {n})\n'
        f"sys.stdout.buffer.flush()\n"
        f"sys.exit(0)\n"
    )


# -- below-cap: 950,000 bytes (DIS-P2C-003 guard) ---------------------------

@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_output_limit_boundary_950k_below_cap_passes(request, tmp_path, runner_fixture):
    """950,000 bytes < 1 MiB cap — must classify as **success**.

    Guards DIS-P2C-003: the runner previously classified 950,000-byte
    outputs as output_limit prematurely.
    """
    from processor_discover.core.api import CandidateInvocationRecord

    runner = request.getfixturevalue(runner_fixture)
    script = _python_script(tmp_path, "n950k.py", _write_exact_bytes(_EXACTLY_950K))
    invocations: List[CandidateInvocationRecord] = []

    rc, out = runner(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )

    assert rc == 0
    assert len(invocations) == 1
    assert invocations[0].outcome == "success"
    actual_bytes = len(out.encode("utf-8"))
    assert actual_bytes == _EXACTLY_950K, (
        f"Expected exactly {_EXACTLY_950K} bytes but got {actual_bytes}"
    )


# -- exactly at cap: 1,048,576 bytes ========================================

@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_output_limit_boundary_at_cap_passes(request, tmp_path, runner_fixture):
    """Exactly 1 MiB (1,048,576 bytes) = cap boundary — must classify as **success**.

    The runner must not classify output that is exactly at the cap as
    output_limit; truncation only happens when the cap is *exceeded*.
    """
    from processor_discover.core.api import CandidateInvocationRecord

    runner = request.getfixturevalue(runner_fixture)
    script = _python_script(tmp_path, "ncap.py", _write_exact_bytes(_EXACTLY_CAP))
    invocations: List[CandidateInvocationRecord] = []

    rc, out = runner(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )

    assert rc == 0
    assert len(invocations) == 1
    assert invocations[0].outcome == "success"
    actual_bytes = len(out.encode("utf-8"))
    assert actual_bytes == _EXACTLY_CAP, (
        f"Expected exactly {_EXACTLY_CAP} bytes but got {actual_bytes}"
    )


# -- over cap: 1,048,577 bytes ==============================================

@pytest.mark.parametrize("runner_fixture", ["ghdl_run", "verilator_run"])
def test_output_limit_boundary_over_cap_is_limited(request, tmp_path, runner_fixture):
    """At cap+1, the runner reports output_limit and retains at most 1 MiB."""
    from processor_discover.core.api import CandidateInvocationRecord

    runner = request.getfixturevalue(runner_fixture)
    script = _python_script(tmp_path, "nover.py", _write_exact_bytes(_OVER_CAP))
    invocations: List[CandidateInvocationRecord] = []

    rc, out = runner(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout=30,
        invocations=invocations,
    )

    # Over-cap output must trigger output_limit.
    assert rc != 0, (
        f"Over-cap output should return non-zero rc, got {rc}"
    )
    assert invocations[0].outcome == "output_limit", (
        f"Expected outcome='output_limit', got {invocations[0].outcome}"
    )
    assert len(out.encode("utf-8")) <= _OUTPUT_LIMIT_CAP, (
        f"Retained output should be ≤ {_OUTPUT_LIMIT_CAP} bytes, "
        f"got {len(out.encode('utf-8'))}"
    )
    assert "[OUTPUT_LIMIT]" in out

@pytest.mark.parametrize("runner_name", ["ghdl", "verilator"])
def test_hdl_resource_limits_and_cleanup_evidence(runner_name, tmp_path, monkeypatch):
    from processor_discover.runners import ghdl_runner, verilator_runner
    runner = ghdl_runner if runner_name == "ghdl" else verilator_runner
    monkeypatch.setenv("PROCESSOR_DISCOVER_HDL_CPU_SECONDS", "1")
    monkeypatch.setenv("PROCESSOR_DISCOVER_HDL_MEMORY_MIB", "128")
    records = []
    rc, _ = runner._run([sys.executable, "-c", "while True: pass"], str(tmp_path), 5, invocations=records)
    assert rc != 0 and records[-1].outcome == "resource_limit"
    assert "CPU" in records[-1].reason
    records = []
    rc, _ = runner._run([sys.executable, "-c", "x = bytearray(256 * 1024 * 1024)"], str(tmp_path), 5, invocations=records)
    assert rc != 0 and records[-1].outcome == "resource_limit"
    assert "memory" in records[-1].reason
    records = []
    rc, _ = runner._run([sys.executable, "-c", "import sys; sys.exit(2)"], str(tmp_path), 5, invocations=records)
    assert rc == 2 and records[-1].outcome == "failure"
    records = []
    rc, _ = runner._run([sys.executable, "-c", "import time; time.sleep(5)"], str(tmp_path), .1, invocations=records)
    assert rc != 0 and records[-1].outcome == "timeout"
    assert "new session" in records[-1].cleanup_limitation


@pytest.mark.parametrize("runner_name", ["ghdl", "verilator"])
def test_hdl_resource_setup_failure_has_unavailable_evidence(runner_name, tmp_path, monkeypatch):
    from processor_discover.runners import ghdl_runner, verilator_runner
    runner = ghdl_runner if runner_name == "ghdl" else verilator_runner

    def cannot_set_limits():
        raise RuntimeError("resource setup failed")

    monkeypatch.setattr(runner, "child_limits", cannot_set_limits)
    records = []
    rc, output = runner._run([sys.executable, "-c", "pass"], str(tmp_path), 1, invocations=records)
    assert rc == 127 and "[UNAVAILABLE]" in output
    assert len(records) == 1
    assert records[0].outcome == "unavailable"
    assert records[0].exit_code is None
    assert records[0].raw_log == ""


@pytest.mark.parametrize("runner_name", ["ghdl", "verilator"])
def test_cleanup_drain_stops_at_remaining_output_budget(runner_name):
    from unittest.mock import patch
    from processor_discover.runners import ghdl_runner, verilator_runner
    runner = ghdl_runner if runner_name == "ghdl" else verilator_runner

    class Pipe:
        closed = False

        def fileno(self):
            return 0

        def close(self):
            self.closed = True

    class Process:
        stdout = Pipe()

    with patch.object(runner.select, "select", return_value=([0], [], [])), patch.object(
        runner.os, "read", return_value=b"x" * 4096,
    ) as read:
        output = runner._drain_stdout(Process(), 8192)
    assert len(output) == 8192
    assert read.call_count == 2
    assert Process.stdout.closed
