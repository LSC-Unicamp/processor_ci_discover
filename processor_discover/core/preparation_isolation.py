"""Bubblewrap argv builder for preparation isolation.

This module constructs the exact argv list that a caller must pass to
``subprocess.run`` (or equivalent) to execute a preparation command
inside a Bubblewrap sandbox.  It does **not** execute any command itself.

The mount policy for this slice is explicit: host files are readable
but read-only, only the validated scratch directory is writable, and
network is unshared.  This is write/network isolation, **not**
confidentiality isolation.

The builder clears inherited environment variables and supplies four
fixed variables (``PATH``, ``HOME``, ``TMPDIR``, ``XDG_CACHE_HOME``).
Callers must still enforce output limits, time bounds, and actual
producer routing before any repository script is considered isolated.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Sequence


class IsolationUnavailable(RuntimeError):
    """Raised when Bubblewrap cannot be used on this host."""


def build_preparation_sandbox_argv(
    argv: Sequence[str],
    repo_root: Path,
    config_root: Path,
    scratch_root: Path,
    *,
    bwrap_path: str | None = None,
) -> list[str]:
    """Build an argv list that runs *argv* inside a Bubblewrap sandbox.

    Parameters
    ----------
    argv : Sequence[str]
        Non-empty sequence of strings forming the command to execute
        inside the sandbox (the "inner" command).
    repo_root : Path
        Path to the repository root.  Must resolve to an existing
        directory.
    config_root : Path
        Path to the central config index root.  Must resolve to an
        existing directory.
    scratch_root : Path
        Path to the writable scratch directory.  Must resolve to an
        existing directory.  Must not equal, contain, or be contained
        by either *repo_root* or *config_root*.
    bwrap_path : str | None
        Path to the Bubblewrap binary.  When *None* (default) the
        helper resolves it via ``shutil.which("bwrap")``.

    Returns
    -------
    list[str]
        A complete argv list suitable for
        ``subprocess.run(argv, ...)``.  The list starts with the
        resolved ``bwrap`` path, followed by isolation flags, mount
        bindings, and the inner command.

    Raises
    ------
    ValueError
        If *argv* is empty, contains embedded NUL bytes, or if
        *scratch_root* is not a distinct directory from the protected
        roots.
    IsolationUnavailable
        If Bubblewrap is not available on the host.

    Notes
    -----
    The returned argv applies the following isolation policy:

    * ``--die-with-parent`` — sandbox exits when the caller exits.
    * ``--unshare-user`` — user namespace unshare.
    * ``--unshare-pid`` — PID namespace unshare.
    * ``--unshare-net`` — network namespace unshare (no network).
    * ``--ro-bind / /`` — entire host filesystem read-only from
      inside the sandbox.
    * ``--bind <scratch> <scratch>`` — the scratch directory is
      writable inside the sandbox.
    * ``--chdir <scratch>`` — working directory is scratch.
    * ``--clearenv`` — clears all inherited environment variables.
    * ``--setenv PATH /usr/bin:/bin`` — fixed ``PATH``.
    * ``--setenv HOME <scratch>`` — ``HOME`` points to scratch.
    * ``--setenv TMPDIR <scratch>`` — ``TMPDIR`` points to scratch.
    * ``--setenv XDG_CACHE_HOME <scratch>/cache`` — cache dir under scratch.
    * ``-- <inner argv>`` — the inner command.

    Host files are readable but read-only (via ``--ro-bind / /``);
    only the validated scratch directory is writable.  Network is
    unshared.  This is write/network isolation, **not**
    confidentiality isolation.

    The builder clears inherited environment variables and supplies
    four fixed variables (``PATH``, ``HOME``, ``TMPDIR``,
    ``XDG_CACHE_HOME``).

    Callers must still enforce output limits, time bounds, and actual
    producer routing before any repository script is considered
    isolated.
    """
    # Validate argv
    if isinstance(argv, (str, bytes)) or not argv:
        raise ValueError("argv must be a non-empty sequence")

    for i, arg in enumerate(argv):
        if not isinstance(arg, str):
            raise ValueError(f"argv[{i}] is not a string")
        if "\x00" in arg:
            raise ValueError(f"argv[{i}] contains embedded NUL byte")

    # Resolve directories
    try:
        repo_resolved = repo_root.resolve(strict=True)
    except (OSError, FileNotFoundError):
        raise ValueError(
            f"repo_root does not exist or cannot be resolved: {repo_root}"
        )

    if not repo_resolved.is_dir():
        raise ValueError(f"repo_root is not a directory: {repo_root}")

    try:
        config_resolved = config_root.resolve(strict=True)
    except (OSError, FileNotFoundError):
        raise ValueError(
            f"config_root does not exist or cannot be resolved: {config_root}"
        )

    if not config_resolved.is_dir():
        raise ValueError(f"config_root is not a directory: {config_root}")

    try:
        scratch_resolved = scratch_root.resolve(strict=True)
    except (OSError, FileNotFoundError):
        raise ValueError(
            f"scratch_root does not exist or cannot be resolved: {scratch_root}"
        )

    if not scratch_resolved.is_dir():
        raise ValueError(f"scratch_root is not a directory: {scratch_root}")

    # Validate scratch is distinct from protected roots
    def _nested(parent: Path, child: Path) -> bool:
        """Return True if *child* equals or is inside *parent*."""
        try:
            child.relative_to(parent)
            return True
        except ValueError:
            return False

    if _nested(repo_resolved, scratch_resolved) or _nested(scratch_resolved, repo_resolved):
        raise ValueError(
            "scratch_root must not equal, contain, or be contained by "
            f"repo_root: {scratch_root} vs {repo_root}"
        )

    if _nested(config_resolved, scratch_resolved) or _nested(scratch_resolved, config_resolved):
        raise ValueError(
            "scratch_root must not equal, contain, or be contained by "
            f"config_root: {scratch_root} vs {config_root}"
        )

    # Resolve bwrap path
    if bwrap_path is None:
        bwrap_path = shutil.which("bwrap")

    if bwrap_path is None or not os.path.isfile(bwrap_path) or not os.access(
        bwrap_path, os.X_OK
    ):
        raise IsolationUnavailable(
            "Bubblewrap is not available on this host (not found or not executable)"
        )

    # Build the argv
    result: list[str] = [
        bwrap_path,
        "--die-with-parent",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--ro-bind",
        "/",
        "/",
        "--bind",
        str(scratch_resolved),
        str(scratch_resolved),
        "--chdir",
        str(scratch_resolved),
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "HOME",
        str(scratch_resolved),
        "--setenv",
        "TMPDIR",
        str(scratch_resolved),
        "--setenv",
        "XDG_CACHE_HOME",
        str(scratch_resolved / "cache"),
        "--",
    ]
    result.extend(argv)

    return result
