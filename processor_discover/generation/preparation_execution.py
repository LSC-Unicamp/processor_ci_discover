"""Bounded execution primitive for preparation Bubblewrap sandbox commands.

This module provides :func:`run_preparation_command`, a reusable primitive that
launches an actual inner command inside the existing preparation sandbox builder
(`build_preparation_sandbox_argv`) with bounded output, bounded time, and an
information-file-descriptor channel for sandbox-start certification.

The Linux Bubblewrap on this host supports ``--info-fd FD``.  Supervisor testing
confirmed that inserting ``--info-fd`` immediately before the builder's ``--``
delimiter causes real Bubblewrap to write a JSON object with a positive
``child-pid`` and namespace IDs to the provided file descriptor.  No JSON means
sandbox start was not confirmed, even if a fake backend exits 0.

**Producer evidence, staging, artifact verification and report publication
remain separate.**  This module is only a bounded execution primitive.
"""

from __future__ import annotations

import json
import math
import os
import resource
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from processor_discover.generation.preparation_isolation import (
    IsolationUnavailable,
    build_preparation_sandbox_argv,
)


# ---------------------------------------------------------------------------
# Data contract
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True, order=False, eq=True)
class PreparationCommandResult:
    """Immutable result from a bounded sandboxed command execution.

    Attributes
    ----------
    outcome : str
        One of ``success``, ``failure``, ``timeout``, ``output_limit``,
        ``blocked``.
    exit_code : int | None
        Inner command exit code for ``success`` / ``failure``; ``None``
        for ``timeout``, ``output_limit``, ``blocked``.
    output : bytes
        Combined stdout/stderr prefix retained (up to ``output_limit_bytes``).
    output_bytes_seen : int
        Total bytes read from stdout before the loop terminated.
    elapsed_seconds : float
        Monotonic wall-clock seconds from launch to final reaping.
    sandbox_started : bool
        ``True`` only when Bubblewrap wrote valid info JSON with a positive
        ``child-pid``.
    argv : tuple[str, ...]
        Exact outer argv that was passed to ``subprocess.Popen``, including
        the transient ``--info-fd`` insertion.
    """

    outcome: str
    exit_code: int | None
    output: bytes
    output_bytes_seen: int
    elapsed_seconds: float
    sandbox_started: bool
    argv: tuple[str, ...]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_blocked(argv: tuple[str, ...] | None = None) -> PreparationCommandResult:
    """Return a *blocked* result with zeroed timing."""
    return PreparationCommandResult(
        outcome="blocked",
        exit_code=None,
        output=b"",
        output_bytes_seen=0,
        elapsed_seconds=0.0,
        sandbox_started=False,
        argv=argv if argv is not None else (),
    )


def _kill_process_group(pid: int) -> None:
    """Kill the child's process group; fall back to single-process kill."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    except PermissionError:
        # Process belongs to another session/group; kill directly.
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _parse_info_bytes(raw: bytes) -> int | None:
    """Parse info JSON and return a positive ``child-pid`` or ``None``.

    Rejects booleans (Python ``bool`` is a subclass of ``int``) and
    non-positive values.
    """
    try:
        obj = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(obj, dict):
        return None
    child_pid = obj.get("child-pid")
    if isinstance(child_pid, bool):
        return None
    if not isinstance(child_pid, int):
        return None
    if child_pid <= 0:
        return None
    return child_pid


def _bound_child_resources(timeout_seconds: float, address_space_limit_bytes: int) -> None:
    """Apply finite CPU and virtual-memory limits before executing Bubblewrap."""
    cpu_seconds = max(1, math.ceil(timeout_seconds))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (address_space_limit_bytes, address_space_limit_bytes))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def run_preparation_command(
    inner_argv: Sequence[str],
    repo_root: Path,
    config_root: Path,
    scratch_root: Path,
    *,
    timeout_seconds: float,
    output_limit_bytes: int,
    bwrap_path: str | None = None,
    work_dir: Path | None = None,
    generator_tools: dict | None = None,
) -> PreparationCommandResult:
    """Run an actual inner command inside the preparation Bubblewrap sandbox.

    Parameters
    ----------
    inner_argv : Sequence[str]
        Non-empty sequence of strings forming the command to execute inside
        the sandbox (the "inner" command).  Never altered by this function.
    repo_root : Path
        Path to the repository root.  Must resolve to an existing directory.
    config_root : Path
        Path to the central config index root.  Must resolve to an existing
        directory.
    scratch_root : Path
        Path to the writable scratch directory.  Must resolve to an existing
        directory.  Must not equal, contain, or be contained by either
        *repo_root* or *config_root*.
    timeout_seconds : float
        Maximum wall-clock seconds to wait for the inner command.  Must be a
        finite, positive number (``bool`` and non-finite values are rejected).
    output_limit_bytes : int
        Maximum number of bytes to capture from stdout/stderr before stopping
        the read loop.  Must be a positive ``int`` (``bool`` rejected).
    bwrap_path : str | None
        Path to the Bubblewrap binary.  When *None* (default) the helper
        resolves it via ``shutil.which("bwrap")``.

    Returns
    -------
    PreparationCommandResult
        See the dataclass docstring for field semantics.

    Raises
    ------
    ValueError
        If *inner_argv* is empty / invalid, if any root is invalid, if
        *timeout_seconds* is a bool, non-finite, or non-positive, or if
        *output_limit_bytes* is a bool, non-int, or non-positive.
    """
    # ---- Validate inner_argv ----
    if isinstance(inner_argv, (str, bytes)) or not inner_argv:
        raise ValueError("inner_argv must be a non-empty sequence")
    for i, arg in enumerate(inner_argv):
        if not isinstance(arg, str):
            raise ValueError(f"inner_argv[{i}] is not a string")
        if "\x00" in arg:
            raise ValueError(f"inner_argv[{i}] contains embedded NUL byte")

    # ---- Validate timeout_seconds ----
    if isinstance(timeout_seconds, bool):
        raise ValueError("timeout_seconds must not be a bool")
    if not isinstance(timeout_seconds, (int, float)):
        raise ValueError("timeout_seconds must be a finite positive number")
    timeout_seconds = float(timeout_seconds)
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a finite positive number")

    # ---- Validate output_limit_bytes ----
    if isinstance(output_limit_bytes, bool):
        raise ValueError("output_limit_bytes must be a positive int")
    if not isinstance(output_limit_bytes, int):
        raise ValueError("output_limit_bytes must be a positive int")
    if output_limit_bytes <= 0:
        raise ValueError("output_limit_bytes must be a positive int")

    # ---- Build sandbox argv and insert --info-fd ----
    try:
        outer_argv = build_preparation_sandbox_argv(
            inner_argv, repo_root, config_root, scratch_root,
            bwrap_path=bwrap_path, work_dir=work_dir,
            generator_tools=generator_tools,
        )
    except IsolationUnavailable:
        return _make_blocked()

    # Find the first "--" delimiter and insert --info-fd before it.
    try:
        dash_dash_idx = outer_argv.index("--")
    except ValueError:
        # Builder contract guarantees "--" exists; treat as blocked.
        return _make_blocked(tuple(outer_argv))

    outer_argv = (
        outer_argv[:dash_dash_idx]
        + ["--info-fd", ""]  # placeholder, replaced below
        + outer_argv[dash_dash_idx:]
    )

    try:
        info_read_fd, info_write_fd = os.pipe()
    except OSError:
        return _make_blocked()

    outer_argv[dash_dash_idx + 1] = str(info_write_fd)
    argv_tuple = tuple(outer_argv)
    start_time = time.monotonic()
    deadline = start_time + timeout_seconds
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(
            outer_argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, pass_fds=(info_write_fd,),
            start_new_session=True, close_fds=True,
            preexec_fn=lambda: _bound_child_resources(
                timeout_seconds, 12 * 1024**3 if generator_tools else 4 * 1024**3),
        )
    except (OSError, subprocess.SubprocessError):
        return _make_blocked(argv_tuple)
    finally:
        os.close(info_write_fd)
        # On launch failure the read end has no owner beyond this function.
        if proc is None:
            os.close(info_read_fd)

    info_data = bytearray()
    info_overflow = False
    output = bytearray()
    output_bytes_seen = 0
    stopped_by: str | None = None
    sel: selectors.BaseSelector | None = None
    try:
        sel = selectors.DefaultSelector()
        assert proc.stdout is not None
        stdout_fd = proc.stdout.fileno()
        os.set_blocking(stdout_fd, False)
        os.set_blocking(info_read_fd, False)
        sel.register(stdout_fd, selectors.EVENT_READ)
        sel.register(info_read_fd, selectors.EVENT_READ)

        while True:
            if not sel.get_map() and proc.poll() is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stopped_by = 'timeout'
                break
            for key, _ in sel.select(timeout=min(remaining, 0.1)):
                fd = key.fd
                try:
                    chunk = os.read(fd, 65536 if fd == stdout_fd else 4097)
                except BlockingIOError:
                    continue
                if not chunk:
                    sel.unregister(fd)
                elif fd == stdout_fd:
                    output_bytes_seen += len(chunk)
                    output.extend(chunk[:max(0, output_limit_bytes - len(output))])
                    if output_bytes_seen > output_limit_bytes:
                        stopped_by = 'output_limit'
                        break
                elif len(info_data) + len(chunk) > 4096:
                    info_overflow = True
                    sel.unregister(fd)
                else:
                    info_data.extend(chunk)
            if stopped_by:
                break
    except KeyboardInterrupt:
        _kill_process_group(proc.pid)
        raise
    except (OSError, ValueError):
        stopped_by = 'error'
    finally:
        if stopped_by:
            _kill_process_group(proc.pid)
        if sel is not None:
            sel.close()
        os.close(info_read_fd)
        if proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc.pid)
            stopped_by = 'error'
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass

    elapsed = max(0.0, time.monotonic() - start_time)
    sandbox_started = not info_overflow and _parse_info_bytes(bytes(info_data)) is not None

    if stopped_by == 'error' or not sandbox_started:
        outcome = 'blocked'
        exit_code = None
    elif stopped_by in ('timeout', 'output_limit'):
        outcome = stopped_by
        exit_code = None
    else:
        exit_code = proc.returncode
        outcome = 'success' if exit_code == 0 else 'failure'

    return PreparationCommandResult(
        outcome=outcome,
        exit_code=exit_code,
        output=bytes(output),
        output_bytes_seen=output_bytes_seen,
        elapsed_seconds=elapsed,
        sandbox_started=sandbox_started,
        argv=argv_tuple,
    )
