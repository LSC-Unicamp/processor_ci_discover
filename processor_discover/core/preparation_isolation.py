"""Bubblewrap argv builder for preparation isolation.

This module constructs the exact argv list that a caller must pass to
``subprocess.run`` (or equivalent) to execute a preparation command
inside a Bubblewrap sandbox. A bounded runtime preflight executes only
``/bin/true``; no repository command is executed here.

The mount policy for this slice is explicit: host files are readable
but read-only, only the validated scratch directory is writable, and
network is unshared.  This is write/network isolation, **not**
confidentiality isolation.

The builder clears inherited environment variables and supplies fixed
variables for executable lookup and disposable home/cache paths. SBT and Mill
also receive bounded JVM settings for their scratch-local boot state.
Callers must still enforce output limits, time bounds, and actual
producer routing before any repository script is considered isolated.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Sequence


def source_owned_noop_home(source_root: Path, work_dir: Path) -> Path | None:
    """Recognize the one literal repository-root NOOP_HOME export without running a shell."""
    if source_root != work_dir:
        return None
    declaration = source_root / "env.sh"
    if declaration.is_symlink() or not declaration.is_file():
        return None
    try:
        if declaration.stat().st_size > 128:
            return None
        if declaration.read_bytes().strip() == b"export NOOP_HOME=$(pwd)":
            return source_root
    except OSError:
        pass
    return None


class ArtifactRejected(ValueError):
    """Raised when an artifact path or content violates safety constraints.

    The artifact reader enforces a strict contract:

    * **Relative paths only** — absolute paths, ``..`` components, ``.``,
      and empty strings are rejected.  NUL bytes in the raw path string
      are rejected before any ``Path`` construction.
    * **No symlinks** — the scratch root is opened with ``O_NOFOLLOW``
      and ``O_DIRECTORY``; every intermediate component is opened with
      the same flags via ``dir_fd``.  The leaf is opened with
      ``O_NOFOLLOW`` so symlinks at any level are rejected.
    * **Regular files only** — after opening the leaf, ``S_ISREG`` is
      verified.  Directories, FIFOs, sockets, and device nodes are
      rejected.
    * **Byte cap** — the caller supplies ``max_bytes``.  The streaming
      loop enforces an upper bound on total bytes read.  If the file
      exceeds the cap, ``ArtifactRejected`` is raised.  An ``st_size``
      pre-check is optional; the streaming cap is mandatory because
      file size can change between the stat and the read.
    * **No subprocess, no file creation** — this helper only opens,
      reads, and hashes.  It does not spawn processes or create any
      files.

    **Caller responsibility:** a sandboxed producer must have exited
    before this helper is called.  The helper does not provide
    atomicity guarantees; concurrent writes by another process may
    produce a different digest than expected.
    """


class IsolationUnavailable(RuntimeError):
    """Raised when Bubblewrap cannot be used on this host."""


def digest_preparation_artifact(
    scratch_root: Path,
    artifact_path: str | Path,
    *,
    max_bytes: int,
) -> str:
    """Compute the SHA-256 digest of a sandbox-generated artifact.

    Parameters
    ----------
    scratch_root : Path
        The trusted scratch directory used by the sandbox builder.
        Must be an existing directory.
    artifact_path : str | Path
        A *relative* path to the artifact inside *scratch_root*.
        Absolute paths, ``..`` components, ``.``, empty strings, and
        paths containing NUL bytes are rejected.
    max_bytes : int
        Maximum number of bytes to read.  Must be a positive integer
        (``bool`` values are rejected).

    Returns
    -------
    str
        Lowercase hexadecimal SHA-256 digest of the exact file bytes.

    Raises
    ------
    ArtifactRejected
        If *artifact_path* is unsafe (absolute, ``..``, NUL, empty,
        ``.``), if *max_bytes* is not a positive ``int`` (``bool``
        rejected), if the resolved path is not a regular file, if the
        file exceeds *max_bytes*, or if any OS-level error occurs
        during open / stat / read.
    """
    # --- Validate max_bytes ---
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int):
        raise ArtifactRejected(
            f"max_bytes must be a positive int, got {max_bytes!r}"
        )
    if max_bytes <= 0:
        raise ArtifactRejected(
            f"max_bytes must be positive, got {max_bytes}"
        )

    # --- Validate artifact_path ---
    if isinstance(artifact_path, bytes):
        raise ArtifactRejected("artifact_path must not be bytes")
    if not isinstance(artifact_path, (str, Path)):
        raise ArtifactRejected(
            f"artifact_path must be str or Path, got {type(artifact_path).__name__}"
        )

    raw = str(artifact_path)
    if "\x00" in raw:
        raise ArtifactRejected("artifact_path must not contain NUL bytes")

    try:
        parsed = Path(raw)
    except (TypeError, ValueError):
        raise ArtifactRejected(f"Cannot parse artifact_path: {artifact_path!r}")

    # Reject empty, ".", absolute, and any ".." component.
    if not parsed.parts:
        raise ArtifactRejected(
            f"artifact_path must not be empty or '.': {artifact_path!r}"
        )
    if parsed.is_absolute():
        raise ArtifactRejected("artifact_path must be relative")
    if ".." in parsed.parts:
        raise ArtifactRejected(
            f"artifact_path must not contain '..' components: {artifact_path!r}"
        )

    # --- Open scratch_root as an anchored directory fd ---
    dir_fd: int | None = None
    file_fd: int | None = None
    try:
        try:
            dir_fd = os.open(
                str(scratch_root),
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            )
        except OSError as exc:
            raise ArtifactRejected(
                f"Cannot open scratch_root: {scratch_root}"
            ) from exc

        # Traverse intermediate directory components.
        components = list(parsed.parts)
        for i, component in enumerate(components[:-1]):
            try:
                next_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
            except OSError as exc:
                raise ArtifactRejected(
                    f"Cannot traverse intermediate path component "
                    f"{component!r}: {exc}"
                ) from exc
            os.close(dir_fd)
            dir_fd = next_fd

        # Open the leaf file relative to the last directory fd.
        leaf = components[-1]
        try:
            file_fd = os.open(
                leaf,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=dir_fd,
            )
        except OSError as exc:
            raise ArtifactRejected(
                f"Cannot open artifact {artifact_path!r}: {exc}"
            ) from exc

        # --- Verify regular file ---
        try:
            st = os.fstat(file_fd)
        except OSError as exc:
            raise ArtifactRejected(
                f"Cannot stat artifact {artifact_path!r}: {exc}"
            ) from exc

        if not stat.S_ISREG(st.st_mode):
            raise ArtifactRejected(
                f"Artifact is not a regular file: {artifact_path!r}"
            )

        # --- Stream and hash with inclusive byte cap ---
        h = hashlib.sha256()
        total = 0
        while True:
            chunk_size = min(65536, max_bytes - total + 1)
            try:
                data = os.read(file_fd, chunk_size)
            except OSError as exc:
                raise ArtifactRejected(
                    f"Error reading artifact {artifact_path!r}: {exc}"
                ) from exc

            if not data:
                break  # EOF

            total += len(data)
            if total > max_bytes:
                raise ArtifactRejected(
                    f"Artifact {artifact_path!r} exceeds {max_bytes} bytes"
                )

            h.update(data)

        return h.hexdigest()

    finally:
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError:
                pass
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def build_preparation_sandbox_argv(
    argv: Sequence[str],
    repo_root: Path,
    config_root: Path,
    scratch_root: Path,
    *,
    bwrap_path: str | None = None,
    work_dir: Path | None = None,
    generator_tools: dict | None = None,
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
    * ``--dev /dev`` — private writable standard devices for JVM startup.
    * ``--bind <scratch> <scratch>`` — the scratch directory is
      writable inside the sandbox.
    * ``--chdir <scratch>`` — working directory is scratch.
    * ``--clearenv`` — clears all inherited environment variables.
    * ``--setenv PATH /usr/bin:/bin`` — fixed ``PATH``.
    * ``--setenv HOME <scratch>`` — ``HOME`` points to scratch.
    * ``--setenv TMPDIR <scratch>`` — ``TMPDIR`` points to scratch.
    * ``--setenv XDG_CACHE_HOME <scratch>/cache`` — cache dir under scratch.
    * For SBT/Mill, ``--setenv JAVA_TOOL_OPTIONS ...`` — the JVM uses the
      disposable home and temporary directory for locks and sockets, with
      bounded heap and processor settings for startup under the resource cap.
    * ``-- <inner argv>`` — the inner command.

    Host files are readable but read-only (via ``--ro-bind / /``);
    only the validated scratch directory is writable.  Network is
    unshared.  This is write/network isolation, **not**
    confidentiality isolation.

    The builder clears inherited environment variables and supplies
    fixed variables for executable lookup and disposable home/cache paths.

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

    working = scratch_resolved
    if work_dir is not None:
        candidate = Path(work_dir)
        if candidate.is_symlink() or any(part.is_symlink() for part in candidate.parents if part != scratch_resolved):
            raise ValueError("work_dir contains a symlink")
        try:
            working = candidate.resolve(strict=True)
        except (OSError, FileNotFoundError) as exc:
            raise ValueError("work_dir does not exist") from exc
        if not working.is_dir() or not _nested(scratch_resolved, working):
            raise ValueError("work_dir must be a directory inside scratch_root")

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
        "--dev",
        "/dev",
        "--bind",
        str(scratch_resolved),
        str(scratch_resolved),
        "--chdir",
        str(working),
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
    ]
    if source_owned_noop_home(scratch_resolved, working) is not None:
        result.extend(["--setenv", "NOOP_HOME", str(scratch_resolved)])
    if generator_tools is not None:
        # The trusted caller validated paths and digests before repository access.
        tools = generator_tools["executables"]
        # Generic system tools (for example make) must not put /usr/bin ahead
        # of a separately pinned generator with the same command name.
        tool_dirs = list(dict.fromkeys(
            directory for path in tools.values()
            if (directory := str(Path(path).parent)) not in {"/usr/bin", "/bin"}
        ))
        path_index = result.index("PATH")
        result[path_index + 1] = ":".join([*tool_dirs, "/usr/bin", "/bin"])
        env = {
            "JAVA_HOME": generator_tools["java_home"],
            "COURSIER_REPOSITORIES": generator_tools["maven_repository"],
            "LC_ALL": "C", "TZ": "UTC",
            "SBT_OPTS": " ".join(f"-Dsbt.{key}={scratch_resolved / name}" for key, name in
                                 (("boot.directory", "boot"), ("ivy.home", "ivy"),
                                  ("global.base", "global"))),
            "SBT_ETC_FILE": str(scratch_resolved / "machine-sbtopts"),
        }
        if generator_tools.get("sbt_version"):
            env["SBT_OPTS"] += f" -Dsbt.version={generator_tools['sbt_version']}"
        if "firtool" in tools:
            env["CHISEL_FIRTOOL_PATH"] = str(Path(tools["firtool"]).parent)
        for key, value in env.items():
            result.extend(["--setenv", key, value])
    if Path(argv[0]).name in {"sbt", "mill"} or (generator_tools and Path(argv[0]).name == "make"):
        result.extend([
            "--setenv", "COURSIER_CACHE", str(scratch_resolved / "cache" / "coursier" / "v1"),
            "--setenv", "JAVA_TOOL_OPTIONS",
            (f"-Duser.home={scratch_resolved} -Djava.io.tmpdir={scratch_resolved} "
             "-XX:ActiveProcessorCount=2 -XX:+UseSerialGC -Xmx1g -Xss1m "
             "-XX:CompressedClassSpaceSize=64m -XX:ReservedCodeCacheSize=64m"),
        ])
    result.append("--")
    result.extend(argv)

    return result


def require_preparation_sandbox_runtime(
    repo_root: Path,
    config_root: Path,
    scratch_root: Path,
    *,
    bwrap_path: str | None = None,
) -> None:
    """Bounded runtime preflight for the preparation Bubblewrap builder.

    Invokes ``/bin/true`` inside the builder's sandbox and raises
    :class:`IsolationUnavailable` on any runtime failure.

    Parameters
    ----------
    repo_root : Path
        Path to the repository root.  Must resolve to an existing directory.
    config_root : Path
        Path to the central config index root.  Must resolve to an existing
        directory.
    scratch_root : Path
        Path to the writable scratch directory.  Must resolve to an existing
        directory.  Must not equal, contain, or be contained by either
        *repo_root* or *config_root*.
    bwrap_path : str | None
        Path to the Bubblewrap binary.  When *None* (default) the helper
        resolves it via ``shutil.which("bwrap")``.

    Raises
    ------
    ValueError
        If any root is invalid (propagated from the builder).
    IsolationUnavailable
        If Bubblewrap is missing (propagated from the builder) or the
        sandboxed probe command exits with a non-zero status, times out,
        or raises an ``OSError`` at runtime.

    Notes
    -----
    * The preflight has a **fixed five-second wall timeout**.
    * All stdout/stderr is discarded.
    * It proves only that the current backend can start a sandboxed
      command; it does **not** certify that later, actual commands will
      succeed.
    * No host fallback is attempted — a failure is always raised.
    """
    probe_argv = build_preparation_sandbox_argv(
        ["/bin/true"], repo_root, config_root, scratch_root, bwrap_path=bwrap_path
    )
    try:
        result = subprocess.run(
            probe_argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise IsolationUnavailable(
            "preparation sandbox runtime unavailable"
        ) from exc

    if result.returncode != 0:
        raise IsolationUnavailable(
            f"preparation sandbox runtime unavailable (exit {result.returncode})"
        )
