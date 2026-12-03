"""Narrow Bubblewrap runner for untrusted Phase 6 agent proposal commands.

The caller chooses a trusted executable and its explicit runtime files. The
proposal supplies only argv; it cannot add mounts or change the executable.
This module is deliberately not wired into ordinary preparation execution.
"""

from __future__ import annotations

import json
import math
import os
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


class AgentIsolationUnavailable(RuntimeError):
    """Bubblewrap is missing or could not start a certified sandbox."""


class AgentArtifactRejected(ValueError):
    """An artifact path is unsafe or its content exceeds the byte limit."""


@dataclass(frozen=True, slots=True)
class AgentCommandResult:
    outcome: str  # success, failure, timeout, output_limit, blocked
    exit_code: int | None
    output: bytes
    output_bytes_seen: int
    elapsed_seconds: float
    sandbox_started: bool
    argv: tuple[str, ...]


def _directory(path: Path, label: str) -> Path:
    """Reject symlink components before resolving a trusted mount source."""
    raw = Path(path).absolute()
    for part in (raw, *raw.parents):
        if part.is_symlink():
            raise ValueError(f"{label} contains a symlink: {part}")
    if not raw.is_dir():
        raise ValueError(f"{label} must be an existing directory")
    return raw


def _regular_file(path: Path, label: str) -> Path:
    raw = Path(path).absolute()
    for part in (raw, *raw.parents):
        if part.is_symlink():
            raise ValueError(f"{label} contains a symlink: {part}")
    if not raw.is_file():
        raise ValueError(f"{label} must be an existing regular file")
    return raw


def _within(parent: Path, child: Path) -> bool:
    return child == parent or parent in child.parents


def _relative(raw: str, label: str) -> Path:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ValueError(f"{label} must be a nonempty relative path")
    if raw.startswith("/") or any(p in ("", ".", "..") for p in raw.split("/")):
        raise ValueError(f"{label} must be a clean relative path")
    return Path(raw)


def _no_symlinks_below(root: Path, label: str) -> None:
    # The snapshot is pinned by the caller. Reject links even when they point
    # inward, so path interpretation cannot change across mount boundaries.
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            if (Path(parent) / name).is_symlink():
                raise ValueError(f"{label} contains a symlink")


def build_agent_sandbox_argv(
    proposal_argv: Sequence[str], snapshot_root: Path, scratch_root: Path,
    *, allowed_executable: Path, runtime_files: Sequence[Path],
    work_dir: str = "", bwrap_path: str | None = None,
    runtime_dirs: Sequence[Path] = (), trusted_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Construct a narrow mount namespace; paths inside are /source and /scratch.

    ``runtime_files`` must include the dynamic loader and every required shared
    library at its actual absolute lookup path. It is trusted policy input,
    never parsed from a proposal. Runtime directories are for explicitly
    reviewed language libraries; callers must restrict them to the needed
    toolchain paths. The executable is mounted at its same absolute host path.
    """
    if isinstance(proposal_argv, (str, bytes)) or not proposal_argv:
        raise ValueError("proposal_argv must be nonempty")
    if any(not isinstance(a, str) or "\x00" in a for a in proposal_argv):
        raise ValueError("proposal_argv must contain only strings without NUL")
    source = _directory(snapshot_root, "snapshot_root")
    scratch = _directory(scratch_root, "scratch_root")
    if _within(source, scratch) or _within(scratch, source):
        raise ValueError("snapshot_root and scratch_root must be disjoint")
    _no_symlinks_below(source, "snapshot_root")
    if not Path(allowed_executable).is_absolute():
        raise ValueError("allowed_executable must be absolute")
    executable = _regular_file(allowed_executable, "allowed_executable")
    if proposal_argv[0] != str(executable):
        raise ValueError("proposal executable must exactly match allowed_executable")
    if not os.access(executable, os.X_OK):
        raise ValueError("allowed_executable is not executable")
    if _within(source, executable) or _within(scratch, executable):
        raise ValueError("allowed_executable must be outside mounted roots")
    runtime = []
    for item in runtime_files:
        if not Path(item).is_absolute():
            raise ValueError("runtime_file must be absolute")
        destination = Path(item).absolute()
        file = _regular_file(destination.resolve(strict=True), "runtime_file")
        if _within(source, destination) or _within(scratch, destination):
            raise ValueError("runtime_file must be outside mounted roots")
        runtime.append((file, destination))
    directories = []
    for item in runtime_dirs:
        if not Path(item).is_absolute():
            raise ValueError("runtime_dir must be absolute")
        directory = _directory(item, "runtime_dir")
        if (directory == Path("/") or _within(source, directory)
                or _within(scratch, directory) or _within(directory, source)
                or _within(directory, scratch)):
            raise ValueError("runtime_dir must be disjoint from mounted roots")
        directories.append(directory)
    env = dict(trusted_env or {})
    reserved = {"HOME", "TMPDIR", "PATH"}
    for key, value in env.items():
        if (not isinstance(key, str) or not key.isidentifier() or key in reserved
                or not isinstance(value, str) or "\x00" in value or "\n" in value):
            raise ValueError("invalid trusted environment")
    working = "/scratch"
    if work_dir:
        relative = _relative(work_dir, "work_dir")
        candidate = source / relative
        if not candidate.is_dir() or any(p.is_symlink() for p in (candidate, *candidate.parents) if _within(source, p)):
            raise ValueError("work_dir must be a real directory in snapshot_root")
        working = "/source/" + work_dir
    backend = bwrap_path if bwrap_path is not None else shutil.which("bwrap")
    if backend is None or not Path(backend).is_file() or not os.access(backend, os.X_OK):
        raise AgentIsolationUnavailable("Bubblewrap executable is unavailable")
    argv = [backend, "--die-with-parent", "--unshare-user", "--unshare-pid",
            "--unshare-net", "--unshare-ipc", "--unshare-uts", "--clearenv",
            "--proc", "/proc", "--dev", "/dev",
            "--ro-bind", str(source), "/source",
            "--bind", str(scratch), "/scratch"]
    for file, destination in dict.fromkeys(((executable, executable), *runtime)):
        argv.extend(("--ro-bind", str(file), str(destination)))
    for directory in dict.fromkeys(directories):
        argv.extend(("--ro-bind", str(directory), str(directory)))
    argv.extend(("--chdir", working, "--setenv", "HOME", "/scratch",
                 "--setenv", "TMPDIR", "/scratch", "--setenv", "PATH",
                 "/usr/bin:/bin" if env else "/nonexistent"))
    for key, value in sorted(env.items()):
        argv.extend(("--setenv", key, value))
    argv.extend(("--", *proposal_argv))
    return argv


def _limits(cpu_seconds: int, memory_bytes: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_agent_proposal(
    proposal_argv: Sequence[str], snapshot_root: Path, scratch_root: Path,
    *, allowed_executable: Path, runtime_files: Sequence[Path],
    timeout_seconds: float, output_limit_bytes: int, memory_limit_bytes: int,
    work_dir: str = "", bwrap_path: str | None = None,
    runtime_dirs: Sequence[Path] = (), trusted_env: Mapping[str, str] | None = None,
) -> AgentCommandResult:
    """Execute exact argv under wall, CPU, address-space and output limits.

    ``sandbox_started`` requires Bubblewrap's bounded ``--info-fd`` JSON
    containing a positive child PID. A fake or broken backend with no such
    evidence yields ``blocked``; there is never a host execution fallback.
    """
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be finite and positive")
    for value, label in ((output_limit_bytes, "output_limit_bytes"), (memory_limit_bytes, "memory_limit_bytes")):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label} must be a positive integer")
    outer = build_agent_sandbox_argv(
        proposal_argv, snapshot_root, scratch_root,
        allowed_executable=allowed_executable, runtime_files=runtime_files,
        work_dir=work_dir, bwrap_path=bwrap_path,
        runtime_dirs=runtime_dirs, trusted_env=trusted_env,
    )
    read_fd, write_fd = os.pipe()
    outer[outer.index("--"):outer.index("--")] = ["--info-fd", str(write_fd)]
    started = time.monotonic()
    proc = None
    try:
        proc = subprocess.Popen(outer, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, env={}, pass_fds=(write_fd,),
                                start_new_session=True, close_fds=True,
                                preexec_fn=lambda: _limits(max(1, math.ceil(timeout_seconds)), memory_limit_bytes))
    except (OSError, subprocess.SubprocessError):
        return AgentCommandResult("blocked", None, b"", 0, time.monotonic() - started, False, tuple(outer))
    finally:
        os.close(write_fd)
        if proc is None:
            os.close(read_fd)
    info = bytearray()
    output = bytearray()
    seen = 0
    stopped = None
    selector = selectors.DefaultSelector()
    try:
        assert proc.stdout is not None
        for fd in (proc.stdout.fileno(), read_fd):
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ)
        while selector.get_map() or proc.poll() is None:
            remaining = started + timeout_seconds - time.monotonic()
            if remaining <= 0:
                stopped = "timeout"
                break
            for key, _ in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fd, 65536 if key.fd == proc.stdout.fileno() else 4097)
                if not chunk:
                    selector.unregister(key.fd)
                elif key.fd == read_fd:
                    info.extend(chunk)
                    if len(info) > 4096:
                        stopped = "blocked"
                        break
                else:
                    seen += len(chunk)
                    output.extend(chunk[:max(0, output_limit_bytes - len(output))])
                    if seen > output_limit_bytes:
                        stopped = "output_limit"
                        break
            if stopped:
                break
    except (OSError, ValueError):
        stopped = "blocked"
    finally:
        if stopped:
            _kill_group(proc.pid)
        selector.close()
        os.close(read_fd)
        if proc.stdout is not None:
            proc.stdout.close()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            _kill_group(proc.pid)
            proc.wait(timeout=1)
            stopped = "blocked"
    try:
        evidence = json.loads(info)
        certified = (isinstance(evidence, dict) and type(evidence.get("child-pid")) is int
                     and evidence["child-pid"] > 0)
    except (ValueError, UnicodeError):
        certified = False
    outcome = "blocked" if stopped == "blocked" or not certified else (stopped or ("success" if proc.returncode == 0 else "failure"))
    return AgentCommandResult(outcome, proc.returncode if outcome in ("success", "failure") else None,
                              bytes(output), seen, time.monotonic() - started, certified, tuple(outer))


def read_agent_artifact(scratch_root: Path, relative_path: str, *, max_bytes: int) -> bytes:
    """Read a bounded regular artifact without following links in any component."""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise AgentArtifactRejected("max_bytes must be positive")
    try:
        parts = _relative(relative_path, "artifact_path").parts
        root = _directory(scratch_root, "scratch_root")
    except ValueError as exc:
        raise AgentArtifactRejected(str(exc)) from exc
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise AgentArtifactRejected("scratch_root cannot be opened safely") from exc
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            if not stat.S_ISREG(os.fstat(leaf).st_mode):
                raise AgentArtifactRejected("artifact is not a regular file")
            data = bytearray()
            while True:
                chunk = os.read(leaf, min(65536, max_bytes + 1 - len(data)))
                if not chunk:
                    return bytes(data)
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise AgentArtifactRejected("artifact exceeds max_bytes")
        finally:
            os.close(leaf)
    except OSError as exc:
        raise AgentArtifactRejected("artifact cannot be opened safely") from exc
    finally:
        os.close(fd)
