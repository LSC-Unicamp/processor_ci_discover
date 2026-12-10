"""
Incremental GHDL runner - bottom-up dependency resolution for VHDL.

Similar to verilator_runner_incremental.py, this approach starts with just the
top entity and incrementally adds only the files that are actually needed based
on GHDL's error messages.

Strategy:
1. Start with only the top entity file
2. Run GHDL and parse errors for missing entities/packages
3. Add only the files that provide those missing dependencies
4. Repeat until no more dependencies are needed or we hit a failure

Key differences from Verilator:
- VHDL is strictly order-dependent: packages must come before entities that use them
- Use --std=08 (VHDL-2008) always
- GHDL uses work library concept
- Entity/package resolution is stricter
"""

from __future__ import annotations
from typing import List, Tuple, Set, Dict, Optional
import os
import re
import signal
import select
import subprocess
import sys
import tempfile
import shutil
import time

from .hdl_resources import child_limits, exhaustion, CLEANUP_LIMITATION

from ..utils.log import print_green, print_yellow, print_red, print_blue

from processor_discover.core.api import RunContext, CandidateResult, DiagnosticRecord
from processor_discover.reporting.candidate_export import candidate_identity

_MAX_OUTPUT_BYTES = 1024 * 1024
_OUTPUT_LIMIT_MARKER = b"[OUTPUT_LIMIT]\n"

# Pattern matching --workdir=/tmp/ghdl_work_… temp paths.
# The full-line match regex for this file.  The companion regex in
# ``api._WORKDIR_PATTERNS`` carries the same pattern as its first element.
_WORKDIR_RE = re.compile(r"^--workdir=.*?ghdl_work_.+")


def _make_replay_argv(cmd: List[str]) -> List[str]:
    """Return *cmd* with transient ``--workdir=<temp>`` replaced by ``--workdir=__WORKDIR__``."""
    return [
        "--workdir=__WORKDIR__" if _WORKDIR_RE.match(a) else a
        for a in cmd
    ]


def _run(
    cmd: List[str],
    cwd: str,
    timeout: float,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
    source_files: Optional[List[str]] = None,
    include_dirs: Optional[List[str]] = None,
) -> Tuple[int, str]:
    """Run a subprocess command with wall-clock timeout and clean reaping.

    On POSIX the child is placed in a **new session** so that it becomes
    the session *and* process-group leader.  The ``proc.pid`` is then the
    correct group ID to target during cleanup — we never signal the
    parent's group.

    Uses a manual ``select``-based read loop so that partial output
    is captured even when the wall-clock timeout fires.

    Outcomes
    --------
    * **success**       – process exited 0.
    * **failure**       – process exited non-zero.
    * **timeout**       – wall-clock exceeded *timeout* seconds.
    * **unavailable**   – the executable was not found.
    * **interrupted**   – caller received ``KeyboardInterrupt`` during run.
    """

    if timeout <= 0:
        return 1, "[TIMEOUT] Run deadline exhausted"

    # --- process group (POSIX only) ----------------------------------------
    kwargs: Dict[str, object] = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
    }
    pgid: Optional[int] = None
    if os.name == "posix":
        kwargs["start_new_session"] = True
        kwargs["preexec_fn"] = child_limits
    else:  # pragma: no cover – Windows
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    input_files_arg = [a for a in cmd if a.endswith((".vhd", ".vhdl"))]
    if not input_files_arg and source_files:
        input_files_arg = list(source_files)

    try:
        proc = subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]
        pgid = proc.pid if os.name == "posix" else None
    except FileNotFoundError:
        _record_invocation_for_run(
            cmd, "", 127, "unavailable",
            f"Executable not found: {cmd[0]}",
            invocations, input_files_arg, source_files, include_dirs,
            None, False, None, cwd=cwd,
        )
        return 127, f"[UNAVAILABLE] {cmd[0]}: executable not found"
    except subprocess.SubprocessError:
        reason = "HDL resource limits could not be established"
        _record_invocation_for_run(
            cmd, "", None, "unavailable", reason,
            invocations, input_files_arg, source_files, include_dirs,
            None, False, None, cwd=cwd,
        )
        return 127, f"[UNAVAILABLE] {reason}"

    start = time.monotonic()
    output: str = ""
    timed_out = False
    interrupted = False
    output_limited = False
    total_seen: int = 0

    # --- manual read loop so partial output is captured even on timeout ---
    try:
        output, output_limited, total_seen = _read_with_timeout(proc, timeout, start)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        total_seen = getattr(exc, "total_seen", 0)  # type: ignore[attr-defined]
        # Grab the partial output that _read_with_timeout captured before timing out.
        output = getattr(exc, "partial_output", "") or ""
        output_limited = getattr(exc, "output_limited", False)
        # Kill the child's process group so no orphan processes remain.
        _kill_process_group(proc, pgid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        # Capture remaining output after kill.
        if not output_limited:
            output += _drain_stdout(proc, _MAX_OUTPUT_BYTES - len(output.encode("utf-8")))
        else:
            _drain_stdout(proc, 0)
    except KeyboardInterrupt:
        interrupted = True
        timed_out = False
        # _read_with_timeout may have captured partial output before the interrupt.
        output = output or ""
        _kill_process_group(proc, pgid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        output += _drain_stdout(proc, _MAX_OUTPUT_BYTES - len(output.encode("utf-8")))
    except Exception as exc:
        err_msg = f"[EXCEPTION] {exc}"
        _kill_process_group(proc, pgid)
        _record_invocation_for_run(
            cmd, err_msg, 1, "failure",
            f"{type(exc).__name__}: {exc}",
            invocations, input_files_arg, source_files, include_dirs,
            total_seen, output_limited, _MAX_OUTPUT_BYTES, cwd=cwd,
        )
        return 1, err_msg

    elapsed = time.monotonic() - start
    rc = proc.returncode
    if rc is None:
        rc = 1

    raw_log = output

    # --- outcome classification -------------------------------------------
    if timed_out:
        outcome = "timeout"
        reason = f"GHDL exceeded {timeout}s timeout"
        if rc <= 0:
            rc = 1
    elif interrupted:
        outcome = "interrupted"
        reason = f"Subprocess interrupted after {elapsed:.1f}s"
        if rc <= 0:
            rc = 1
    elif output_limited:
        outcome = "output_limit"
        reason = f"GHDL output exceeded {_MAX_OUTPUT_BYTES} bytes"
        if rc <= 0:
            rc = 1
    elif os.name == "posix" and (limit := exhaustion(rc, raw_log)):
        outcome = "resource_limit"
        reason = limit
    elif rc != 0:
        outcome = "failure"
        reason = f"GHDL exited with code {rc}"
    else:
        outcome = "success"
        reason = "GHDL operation succeeded"

    _record_invocation_for_run(
        cmd, raw_log, rc, outcome, reason,
        invocations, input_files_arg, source_files, include_dirs,
        total_seen, output_limited, _MAX_OUTPUT_BYTES,
        CLEANUP_LIMITATION if (timed_out or interrupted) and os.name == "posix" else None,
        cwd=cwd,
    )
    return rc, raw_log


# ---------------------------------------------------------------------------
# Helpers for _run
# ---------------------------------------------------------------------------

def _kill_process_group(
    proc: "subprocess.Popen", pgid: Optional[int]
) -> None:
    """Terminate *proc* and its entire process group (POSIX).

    Uses the **child's own process group** (``pgid == proc.pid`` after
    ``start_new_session=True``) so the parent's group is never touched.
    Falls back to killing the process directly if the group kill fails.
    """
    if pgid is None or pgid <= 0:
        # No valid process group — kill the process directly.
        _kill_process(proc)
        return

    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # process already gone
    except OSError:
        # Process group kill failed — kill the process directly.
        _kill_process(proc)


def _kill_process(proc: "subprocess.Popen") -> None:
    """Kill *proc* directly (no group targeting)."""
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass  # process already gone


def _record_invocation_for_run(
    cmd: List[str],
    raw_log: str,
    exit_code: Optional[int],
    outcome: str,
    reason: str,
    invocations: Optional[List["CandidateInvocationRecord"]],
    input_files: List[str],
    source_files: Optional[List[str]],
    include_dirs: Optional[List[str]],
    bytes_seen: Optional[int],
    output_limited: bool,
    limit_bytes: Optional[int],
    cleanup_limitation: Optional[str] = None,
    cwd: Optional[str] = None,
) -> None:
    """Append a :class:`~processor_discover.core.api.CandidateInvocationRecord`."""
    from processor_discover.core.api import CandidateInvocationRecord

    if invocations is None:
        return
    invocations.append(
        CandidateInvocationRecord(
            command=cmd[0] if cmd else "",
            argv=list(cmd),
            replay_argv=_make_replay_argv(cmd),
            cwd=cwd,
            input_files=input_files,
            source_files=list(source_files) if source_files else [],
            include_dirs=list(include_dirs) if include_dirs else [],
            raw_log=raw_log,
            exit_code=exit_code,
            outcome=outcome,
            reason=reason,
            output_truncated=output_limited,
            output_bytes_seen=bytes_seen,
            output_limit_bytes=limit_bytes,
            cleanup_limitation=cleanup_limitation,
        )
    )


def _drain_stdout(proc: "subprocess.Popen", max_bytes: int = _MAX_OUTPUT_BYTES) -> str:
    """Retain only the remaining output budget after cleanup, then close the pipe."""
    if proc.stdout is None:
        return ""
    chunks = []
    retained = 0
    try:
        fd = proc.stdout.fileno()
        while retained < max_bytes and select.select([fd], [], [], 0)[0]:
            raw = os.read(fd, 4096)
            if not raw:
                break
            piece = raw[:max_bytes - retained]
            chunks.append(piece)
            retained += len(piece)
    except (OSError, ValueError):
        pass
    finally:
        proc.stdout.close()
    return b"".join(chunks).decode("utf-8", errors="replace")


def _read_with_timeout(
    proc: "subprocess.Popen", timeout: int, start: float
) -> Tuple[str, bool, int]:
    """Read from *proc*'s stdout until it closes or *timeout* elapses.

    Reads **raw bytes** via ``os.read`` on the underlying fd so that
    partial lines (no trailing newline) are still captured before the
    timeout fires.  Raises ``subprocess.TimeoutExpired`` on timeout
    (after which the caller must kill the child).

    The partial output captured before the timeout is stored on the
    exception's ``.partial_output`` attribute so the caller can
    retrieve it when handling ``TimeoutExpired``.

    Returns ``(retained_output, output_limited, total_seen_bytes)``.
    """
    if proc.stdout is None:  # pragma: no cover – shouldn't happen
        return "", False, 0
    budget = _MAX_OUTPUT_BYTES - len(_OUTPUT_LIMIT_MARKER)
    prefix_budget = budget * 9 // 10
    tail_budget = _MAX_OUTPUT_BYTES - prefix_budget
    prefix = bytearray()
    tail = bytearray()
    total_seen = 0

    def retained_output() -> str:
        limited = total_seen > _MAX_OUTPUT_BYTES
        marker = _OUTPUT_LIMIT_MARKER if limited else b""
        retained_tail = tail[len(_OUTPUT_LIMIT_MARKER):] if limited else tail
        # Ignore an incomplete multibyte character at a retention boundary.
        return (prefix + marker + retained_tail).decode("utf-8", errors="ignore")

    fd = proc.stdout.fileno()

    while True:
        now = time.monotonic()
        if now - start >= timeout:
            exc = subprocess.TimeoutExpired(proc.args, timeout)  # type: ignore[arg-type]
            exc.partial_output = retained_output()  # type: ignore[attr-defined]
            exc.output_limited = total_seen > _MAX_OUTPUT_BYTES  # type: ignore[attr-defined]
            exc.total_seen = total_seen  # type: ignore[attr-defined]
            raise exc

        try:
            ready, _, _ = select.select([fd], [], [], min(0.05, timeout - (now - start)))
        except OSError:
            break

        if not ready:
            continue

        try:
            raw = os.read(fd, 4096)
        except OSError:
            break

        if raw:
            total_seen += len(raw)
            head_count = min(len(raw), prefix_budget - len(prefix))
            prefix.extend(raw[:head_count])
            tail.extend(raw[head_count:])
            if len(tail) > tail_budget:
                del tail[:-tail_budget]
        else:
            if proc.poll() is not None:
                break
            time.sleep(0.02)

    proc.wait(timeout=max(0.01, timeout - (time.monotonic() - start)))
    return retained_output(), total_seen > _MAX_OUTPUT_BYTES, total_seen


def _normalize_path(path: str, repo_root: str) -> str:
    """Normalize a path to be relative to repo_root."""
    if os.path.isabs(path):
        try:
            return os.path.relpath(path, repo_root)
        except ValueError:
            return path
    return path


# ---------------------------------------------------------------------------
# Source-plan integration (D3-D)
# ---------------------------------------------------------------------------

def _resolve_top_entity_file(
    top_entity_file: str, source_plan: Dict[str, object]
) -> Optional[str]:
    """Return the repo-relative path of *top_entity_file* from the source plan.

    Returns ``None`` when the plan has no effective_files or the file is not
    listed, signalling that the plan cannot be used for this top.
    """
    effective = source_plan.get("effective_files")
    if not effective or not isinstance(effective, list):
        return None
    return top_entity_file if top_entity_file in effective else None


def _collect_transitive_prerequisites(
    top_entity_file: str,
    effective_files: list[str],
    edges: list[dict[str, str]],
) -> set[str]:
    """Return the set of files that are the top entity and its transitive
    package prerequisites, as determined by *edges* from the source plan.

    Edges are ``{"prerequisite": ..., "consumer": ..., ...}``.  We walk
    backwards from the top entity file through every edge whose consumer
    matches the current set, collecting the prerequisite side.
    """
    required: set[str] = {top_entity_file}
    frontier: set[str] = {top_entity_file}
    while frontier:
        next_frontier: set[str] = set()
        for consumer in frontier:
            for edge in edges:
                prereq = edge.get("prerequisite", "")
                if edge.get("consumer") == consumer and prereq:
                    if prereq not in required:
                        required.add(prereq)
                        next_frontier.add(prereq)
        frontier = next_frontier
    return required


def _build_plan_file_list(
    top_entity_file: str,
    source_plan: Dict[str, object],
    has_dependency_target: bool,
) -> tuple[list[str], bool]:
    """Return ``(file_list, strict_mode)`` based on the source plan.

    * ``strict_mode`` is ``True`` for manifest-selected plans where we must
      not add files or reorder on failure.
    * ``strict_mode`` is ``False`` for heuristic plans (incremental
      discovery still allowed).
    * An empty list means no usable plan — caller falls back to current
      behaviour.
    """
    effective = source_plan.get("effective_files")
    if not effective or not isinstance(effective, list):
        return [], False
    effective = [path for path in effective if path.lower().endswith((".vhd", ".vhdl"))]
    if top_entity_file not in effective:
        return [], False

    edges_raw: list[dict[str, str]] = source_plan.get("edges") or []
    if not isinstance(edges_raw, list):
        edges_raw = []

    if has_dependency_target:
        # Manifest-selected: use the full authored list (strict mode).
        return list(effective), True

    # Heuristic plan: take only the top entity and its transitive package
    # prerequisites, in effective_files order.
    resolved = _resolve_top_entity_file(top_entity_file, source_plan)
    if resolved is None:
        return [], False

    prereqs = _collect_transitive_prerequisites(
        resolved, effective, edges_raw
    )
    plan_files = [f for f in effective if f in prereqs]
    return plan_files, False


def _local_vhdl_filelist(repo_root: str, top_entity_file: str) -> list[str] | None:
    """Read a top-local, literal VHDL Filelist in its authored order.

    The file list is repository evidence, not a reference configuration.  An
    incomplete or ambiguous list is ignored so the ordinary planner can run.
    """
    from pathlib import Path, PurePosixPath

    root = Path(repo_root).resolve()
    top = (root / top_entity_file).resolve()
    if not top.is_relative_to(root) or not top.is_file():
        return None
    manifest = top.parent / "Filelist"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 65536:
        return None
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    if len(lines) > 4096:
        return None
    files: list[str] = []
    seen: set[str] = set()
    for line in lines:
        value = line.strip()
        if not value or value.startswith(("#", "--")):
            continue
        part = PurePosixPath(value)
        if (part.is_absolute() or ".." in part.parts or "\\" in value
                or any(ord(char) < 32 for char in value)
                or part.suffix.lower() not in {".vhd", ".vhdl"}):
            return None
        candidate = (manifest.parent / value).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        relative = candidate.relative_to(root).as_posix()
        if relative in seen:
            return None
        seen.add(relative)
        files.append(relative)
    return files if top_entity_file in files else None


def _parse_missing_entities(log_text: str) -> List[str]:
    """Parse GHDL output for missing entity errors.

    We need to distinguish entities from packages. GHDL uses "unit X not found"
    for both. Key distinction:
    - If the SAME line has "entity <lib>.X" -> it's an entity
    - If same/previous line has "use <lib>.X" -> it's a package

    Example entity error:
    rtl/core/neorv32_cpu.vhd:192:45:error: unit "neorv32_cpu_frontend" not found in library "neorv32"
      neorv32_cpu_frontend_inst: entity neorv32.neorv32_cpu_frontend
                                                ^
    """
    missing = set()

    # Split into lines to check context
    lines = log_text.split("\n")
    for i, line in enumerate(lines):
        # Look for "unit "X" not found in library" errors (any library)
        match = re.search(r'unit "([^"]+)" not found in library "[^"]+"', line)
        if match:
            unit_name = match.group(1)

            # Check context: look at next few lines (error context shown after error line)
            is_entity = False
            is_package = False

            # Check the next 1-3 lines for the source code line that caused the error
            for offset in range(1, min(4, len(lines) - i)):
                next_line = lines[i + offset].lower() if i + offset < len(lines) else ""

                # If we see "entity <lib>.<name>" it's an entity instantiation
                if "entity " in next_line and unit_name.lower() in next_line:
                    is_entity = True
                    break

                # If we see "use <lib>.<name>" it's a package import
                if "use " in next_line and unit_name.lower() in next_line:
                    is_package = True
                    break

                # Stop if we hit the next error (but not caret - that's expected)
                if "error:" in next_line:
                    break

            # Also check previous line for "use" statements
            if not is_entity and i > 0:
                prev_line = lines[i - 1].lower()
                if "use " in prev_line and unit_name.lower() in prev_line:
                    is_package = True

            # If it's identified as entity (not package), add it
            if is_entity and not is_package:
                if unit_name.lower() not in [
                    "std",
                    "ieee",
                    "work",
                    "std_logic",
                    "std_logic_vector",
                ]:
                    missing.add(unit_name)

    # Also check for explicit entity errors
    entity_patterns = [
        r'entity "([^"]+)" not found',
        r"entity '([^']+)' not found",
        r'cannot find entity "([^"]+)"',
        r"cannot find entity '([^']+)'",
        r'no declaration for "([^"]+)"',  # GHDL "no declaration" errors
    ]
    for pat in entity_patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            entity_name = m.group(1)
            if entity_name.lower() not in ["std", "ieee", "work"]:
                missing.add(entity_name)

    # Also check for elaboration errors: "instance X of component Y is not bound"
    # This catches direct instantiations of missing entities
    elab_pattern = r'instance\s+"[^"]+"\s+of\s+component\s+"([^"]+)"\s+is\s+not\s+bound'
    for m in re.finditer(elab_pattern, log_text, flags=re.IGNORECASE):
        entity_name = m.group(1)
        if entity_name.lower() not in ["std", "ieee", "work"]:
            missing.add(entity_name)

    return list(missing)


def _parse_missing_packages(log_text: str) -> List[str]:
    """Parse GHDL output for missing package errors.

    GHDL reports missing packages as:
    - unit "package_name" not found in library "work"
    - unit "package_name" not found in library "custom_lib"

    We need to distinguish these from entity errors by checking context.
    """
    missing = set()
    patterns = [
        # Pattern for any library (work, custom, etc): unit "X" not found in library "Y"
        r'unit "([^"]+)" not found in library "[^"]+"',
        # Backup patterns
        r'package "([^"]+)" not found',
        r"package '([^']+)' not found",
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            pkg_name = m.group(1)
            # Filter out IEEE/STD libraries
            if pkg_name.lower() not in [
                "std",
                "ieee",
                "work",
                "std_logic_1164",
                "numeric_std",
            ]:
                missing.add(pkg_name)
    return list(missing)


def _normalize_file_path(file_path: str, repo_name: str) -> str:
    """Normalize file path by removing temp/reponame/ prefix if present."""
    if file_path.startswith(f"temp/{repo_name}/"):
        return file_path.replace(f"temp/{repo_name}/", "")
    return file_path


def _detect_custom_library(repo_root: str, files: List[str]) -> Optional[str]:
    """Detect if files use a custom library name instead of 'work'.

    Scans the first few files to check for 'library <name>;' declarations
    where <name> is not ieee/std/work.

    Returns: custom library name or None if using default 'work'
    """
    custom_libs = set()

    for file_path in files[: min(5, len(files))]:  # Check first 5 files
        full_path = (
            os.path.join(repo_root, file_path)
            if not os.path.isabs(file_path)
            else file_path
        )
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read(5000)  # Read first 5KB
                # Look for: library <name>;
                for match in re.finditer(
                    r"^\s*library\s+(\w+)\s*;",
                    content,
                    flags=re.IGNORECASE | re.MULTILINE,
                ):
                    lib_name = match.group(1).lower()
                    # Ignore standard libraries
                    if lib_name not in ["ieee", "std", "work"]:
                        custom_libs.add(lib_name)
        except Exception:
            continue

    # If we found a consistent custom library name, return it
    if len(custom_libs) == 1:
        custom_lib = custom_libs.pop()
        print_blue(f"[GHDL-INCREMENTAL] Detected custom library name: {custom_lib}")
        return custom_lib

    return None


def _search_repo_for_declaration(
    repo_root: str, symbol_name: str, symbol_type: str, repo_name: str = None
) -> List[str]:
    """
    Search the entire repository for files declaring a specific symbol (entity or package).

    Args:
        repo_root: Repository root directory
        symbol_name: Name of the symbol to find
        symbol_type: "entity" or "package"
        repo_name: Repository name for path normalization

    Returns:
        List of relative file paths that declare the symbol
    """
    candidates = []
    symbol_lower = symbol_name.lower()

    # Pattern to match: "entity <name> is" or "package <name> is"
    pattern = re.compile(
        rf"^\s*{symbol_type}\s+{re.escape(symbol_name)}\s+is\b",
        flags=re.IGNORECASE | re.MULTILINE,
    )

    # Walk through all VHDL files in repo
    for root, dirs, files in os.walk(repo_root):
        for file in files:
            if not file.lower().endswith((".vhd", ".vhdl")):
                continue

            full_path = os.path.join(root, file)
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                    content = (
                        fh.read()
                    )  # Read entire file to ensure we find all symbol declarations
                    if pattern.search(content):
                        # Convert to relative path
                        rel_path = os.path.relpath(full_path, repo_root)
                        # Normalize path
                        rel_path = (
                            _normalize_file_path(rel_path, repo_name)
                            if repo_name
                            else rel_path
                        )
                        candidates.append(rel_path)
                        print_yellow(
                            f"[GHDL-INCREMENTAL] Found {symbol_type} '{symbol_name}' in: {rel_path}"
                        )
            except Exception:
                continue

    return candidates


def _find_file_declaring_entity(
    repo_root: str,
    entity_name: str,
    modules: List[Tuple[str, str]],
    repo_name: str = None,
) -> List[str]:
    """Find files that declare a specific entity.

    Args:
        repo_root: Repository root directory
        entity_name: Name of the entity to find
        modules: List of (module_name, file_path) tuples
        repo_name: Repository name for path normalization

    Returns:
        List of file paths that might contain the entity
    """
    candidates = []
    entity_lower = entity_name.lower()

    # First check modules list for exact matches (fast path)
    for mod_name, file_path in modules:
        if mod_name.lower() == entity_lower:
            normalized_path = (
                _normalize_file_path(file_path, repo_name) if repo_name else file_path
            )
            candidates.append(normalized_path)

    # If not found in modules, search entire repository
    if not candidates:
        candidates = _search_repo_for_declaration(
            repo_root, entity_name, "entity", repo_name
        )

    return candidates


def _find_file_declaring_package(
    repo_root: str,
    package_name: str,
    modules: List[Tuple[str, str]],
    repo_name: str = None,
) -> List[str]:
    """Find files that declare a specific package.

    Args:
        repo_root: Repository root directory
        package_name: Name of the package to find
        modules: List of (module_name, file_path) tuples
        repo_name: Repository name for path normalization

    Returns:
        List of file paths that might contain the package
    """
    # Packages are usually not in the modules list (which typically only has entities)
    # So go straight to repository-wide search
    candidates = _search_repo_for_declaration(
        repo_root, package_name, "package", repo_name
    )

    return candidates


def _parse_missing_entities_with_context(log_text: str) -> List[Tuple[str, str]]:
    """Parse GHDL output for missing entity errors with the file context.
    Returns list of (file_with_error, missing_entity_name) tuples.

    Example error:
    Project/Components/microcontroller.vhd:59:24:error: no declaration for "controller"
    """
    missing = []
    # Pattern: filename:line:col:error: no declaration for "entity_name"
    pattern = (
        r'([^\s:]+\.vhdl?):\d+:\d+:.*?no\s+declaration\s+for\s+["\']([^"\']+)["\']'
    )
    for m in re.finditer(pattern, log_text, flags=re.IGNORECASE):
        filename = m.group(1)
        entity = m.group(2)
        # Filter out IEEE/STD libraries
        if entity.lower() not in [
            "std",
            "ieee",
            "work",
            "std_logic",
            "std_logic_vector",
        ]:
            missing.append((filename, entity))
    return missing


def _parse_missing_packages_with_context(log_text: str) -> List[Tuple[str, str]]:
    """Parse GHDL output for missing package errors with the file context.
    Returns list of (file_with_error, missing_package_name) tuples.

    Example error:
    src/pp_potato.vhd:8:10:error: unit "pp_types" not found in library "work"
    """
    missing = []
    # Pattern: filename:line:col:error: unit "package_name" not found
    pattern = r'([^\s:]+\.vhdl?):\d+:\d+:.*?unit\s+["\']([^"\']+)["\']\s+not\s+found'
    for m in re.finditer(pattern, log_text, flags=re.IGNORECASE):
        filename = m.group(1)
        package = m.group(2)
        # Filter out IEEE/STD libraries
        if package.lower() not in [
            "std",
            "ieee",
            "work",
            "std_logic",
            "std_logic_vector",
        ]:
            missing.append((filename, package))
    return missing


def _reorder_by_dependencies(
    files: List[str], log_text: str, repo_root: str
) -> List[str]:
    """
    Reorder files based on GHDL error messages showing dependencies.
    If file A needs package/entity from file B, ensure B comes before A.

    Returns reordered file list.
    """
    missing_pkg_deps = _parse_missing_packages_with_context(log_text)
    missing_ent_deps = _parse_missing_entities_with_context(log_text)

    if not missing_pkg_deps and not missing_ent_deps:
        return files

    print_yellow(
        f"[GHDL-INCREMENTAL] Found dependencies - packages: {len(missing_pkg_deps)}, entities: {len(missing_ent_deps)}"
    )

    # Build a map: package/entity name -> file that declares it
    symbol_to_file: Dict[str, str] = {}
    for f in files:
        full_path = os.path.join(repo_root, f) if not os.path.isabs(f) else f
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read()  # Read entire file to catch all entity declarations
                # Look for ALL "package <name> is" declarations
                for pkg_match in re.finditer(
                    r"^\s*package\s+(\w+)\s+is\b",
                    content,
                    flags=re.IGNORECASE | re.MULTILINE,
                ):
                    pkg_name = pkg_match.group(1).lower()
                    symbol_to_file[pkg_name] = f
                # Also look for ALL "entity <name> is" declarations
                for ent_match in re.finditer(
                    r"^\s*entity\s+(\w+)\s+is\b",
                    content,
                    flags=re.IGNORECASE | re.MULTILINE,
                ):
                    ent_name = ent_match.group(1).lower()
                    symbol_to_file[ent_name] = f
        except Exception:
            continue

    print_blue(f"[GHDL-INCREMENTAL] Symbol map: {symbol_to_file}")

    # Build constraints: provider_file must come before dependent_file
    must_come_before: Dict[str, Set[str]] = (
        {}
    )  # provider_file -> set of files that need it

    # Handle package dependencies
    for error_file, missing_symbol in missing_pkg_deps:
        # Normalize error_file path to match our file list
        error_file_normalized = None
        error_basename = os.path.basename(error_file)
        for f in files:
            if os.path.basename(f) == error_basename:
                error_file_normalized = f
                break

        if not error_file_normalized:
            continue

        # Find which file provides this symbol
        provider_file = symbol_to_file.get(missing_symbol.lower())
        if provider_file and provider_file != error_file_normalized:
            if provider_file not in must_come_before:
                must_come_before[provider_file] = set()
            must_come_before[provider_file].add(error_file_normalized)
            print_green(
                f"[GHDL-INCREMENTAL] Package dependency: {provider_file} must come before {error_file_normalized} (provides {missing_symbol})"
            )

    # Handle entity dependencies
    for error_file, missing_symbol in missing_ent_deps:
        # Normalize error_file path to match our file list
        error_file_normalized = None
        error_basename = os.path.basename(error_file)
        for f in files:
            if os.path.basename(f) == error_basename:
                error_file_normalized = f
                break

        if not error_file_normalized:
            continue

        # Find which file provides this symbol
        provider_file = symbol_to_file.get(missing_symbol.lower())
        if provider_file and provider_file != error_file_normalized:
            if provider_file not in must_come_before:
                must_come_before[provider_file] = set()
            must_come_before[provider_file].add(error_file_normalized)
            print_green(
                f"[GHDL-INCREMENTAL] Entity dependency: {provider_file} must come before {error_file_normalized} (provides {missing_symbol})"
            )

    if not must_come_before:
        print_yellow(
            "[GHDL-INCREMENTAL] No actionable dependencies found for reordering"
        )
        return files

    # Reorder: move provider files before their dependents
    result = list(files)

    for provider, dependents in must_come_before.items():
        if provider not in result:
            continue

        provider_idx = result.index(provider)

        # Find the earliest position needed (before all dependents)
        earliest_needed = provider_idx
        for dep in dependents:
            if dep in result:
                dep_idx = result.index(dep)
                if dep_idx < earliest_needed:
                    earliest_needed = dep_idx

        # Move provider to earliest needed position if it's currently after dependents
        if earliest_needed < provider_idx:
            result.remove(provider)
            result.insert(earliest_needed, provider)
            print_yellow(
                f"[GHDL-INCREMENTAL] Reordered: moved {provider} before {len(dependents)} dependent(s)"
            )

    return result


def _order_vhdl_files(files: List[str], repo_root: str) -> List[str]:
    """
    Order VHDL files with packages first, then entities.
    VHDL requires packages to be analyzed before entities that use them.
    """
    packages = []
    entities = []

    for f in files:
        full_path = os.path.join(repo_root, f) if not os.path.isabs(f) else f
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read(10000)  # Read first 10KB
                # Check if it's a package file (must come before entities)
                if re.search(
                    r"^\s*package\s+\w+\s+is\b",
                    content,
                    flags=re.IGNORECASE | re.MULTILINE,
                ):
                    packages.append(f)
                else:
                    entities.append(f)
        except Exception:
            entities.append(f)

    # Packages first, then entities - critical for VHDL!
    return packages + entities


def _ghdl_clean_work(repo_root: str, workdir: str, library_name: str = "work") -> None:
    """Clean GHDL work library files to ensure fresh analysis.

    GHDL uses <library>-obj08.cf in the workdir to store analyzed units.
    Between iterations, we need to clean this to avoid stale analysis results.
    For custom libraries (like neorv32), we clean the custom library file.
    """
    # Clean the specific library file
    library_file = os.path.join(workdir, f"{library_name}-obj08.cf")
    if os.path.exists(library_file):
        try:
            os.remove(library_file)
            print_blue(f"[GHDL-INCREMENTAL] Cleaned library: {library_file}")
        except Exception as e:
            print_yellow(
                f"[GHDL-INCREMENTAL] Warning: Could not clean library file: {e}"
            )

    # Also clean work-obj08.cf if it exists (for backwards compatibility)
    if library_name != "work":
        work_file = os.path.join(workdir, "work-obj08.cf")
        if os.path.exists(work_file):
            try:
                os.remove(work_file)
            except Exception:
                pass


def _detect_vendor_libraries(files: List[str], repo_root: str) -> List[str]:
    """
    Detect files that use vendor-specific libraries that are incompatible with GHDL.
    Returns list of problematic files that should be excluded.
    """
    vendor_patterns = [
        r"library\s+altera_mf\b",  # Altera/Intel libraries
        r"library\s+altera\b",
        r"library\s+xilinx\b",  # Xilinx libraries
        r"library\s+unisim\b",  # Xilinx simulation library
        r"library\s+unimacro\b",  # Xilinx macro library
        r"use\s+altera_mf\.",  # Direct use statements
        r"use\s+xilinx\.",
        r"use\s+unisim\.",
        r"use\s+unimacro\.",
    ]

    problematic_files = []

    for file in files:
        full_path = os.path.join(repo_root, file) if not os.path.isabs(file) else file
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read()
                for pattern in vendor_patterns:
                    if re.search(pattern, content, re.IGNORECASE):
                        print_yellow(
                            f"[GHDL-INCREMENTAL] Detected vendor-specific library in {file}, excluding from compilation"
                        )
                        problematic_files.append(file)
                        break  # No need to check other patterns for this file
        except Exception:
            continue

    return problematic_files


def _detect_synopsys_packages(files: List[str], repo_root: str) -> bool:
    """
    Detect if any of the VHDL files use Synopsys non-standard packages.
    Returns True if -fsynopsys flag should be added.
    """
    synopsys_patterns = [
        r"use\s+ieee\.std_logic_unsigned\.",
        r"use\s+ieee\.std_logic_signed\.",
        r"use\s+ieee\.std_logic_arith\.",
        r"library\s+synopsys\b",
    ]

    for file in files:
        full_path = os.path.join(repo_root, file) if not os.path.isabs(file) else file
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read()
                for pattern in synopsys_patterns:
                    if re.search(pattern, content, re.IGNORECASE):
                        print_yellow(
                            f"[GHDL-INCREMENTAL] Detected Synopsys package usage in {file}"
                        )
                        return True
        except Exception:
            continue

    return False


def _validation_flags(
    ghdl_extra_flags: List[str] = None, files: List[str] = None, repo_root: str = None
) -> List[str]:
    """
    Return flags for proper validation:
    - keep relaxed parsing (-frelaxed) for VHDL features
    - keep unbound component diagnostics as warnings, as in RV-Bench validation
    - add -fsynopsys if Synopsys packages are detected
    - disable hide warnings (-Wno-hide) to avoid signal/port naming conflicts
    """
    # Analyze/elaborate still fail for missing units and source errors.
    # A stale binding-only fatal override must not turn technology component
    # warnings into failures under Discover's default validation policy.
    base = [flag for flag in (ghdl_extra_flags or []) if flag != "--warn-error=binding"]

    # Disable hide warnings to avoid signal/port naming conflicts (common in VHDL designs)
    has_no_hide = any(f == "-Wno-hide" for f in base)
    if not has_no_hide:
        base.append("-Wno-hide")

    # Auto-detect and add -fsynopsys if needed
    has_synopsys = any(f == "-fsynopsys" for f in base)
    if not has_synopsys and files and repo_root:
        if _detect_synopsys_packages(files, repo_root):
            base.append("-fsynopsys")
            print_green(
                "[GHDL-INCREMENTAL] Added -fsynopsys flag for Synopsys package support"
            )

    return base


def _build_ghdl_cmd(
    files: List[str],
    top_entity: str,
    workdir: str,
    ghdl_extra_flags: List[str] = None,
    work_library: str = None,
    repo_root: str = None,
) -> List[str]:
    """Build the GHDL analyze command with validation flags.

    Args:
        files: List of VHDL files to analyze
        top_entity: Top entity name (unused in analyze, but kept for consistency)
        workdir: Working directory for GHDL
        ghdl_extra_flags: Additional GHDL flags
        work_library: Custom library name (default: "work")
        repo_root: Repository root for Synopsys package detection
    """
    cmd = ["ghdl", "-a", "--std=08", f"--workdir={workdir}"]

    # Add custom library name if specified
    if work_library and work_library != "work":
        cmd.append(f"--work={work_library}")

    # Apply the common validation flags.
    flags = _validation_flags(ghdl_extra_flags, files, repo_root)
    if flags:
        cmd.extend(flags)

    cmd.extend(files)

    return cmd


def _build_elab_cmd(
    top_entity: str,
    workdir: str,
    ghdl_extra_flags: List[str] = None,
    work_library: str = None,
    files: List[str] = None,
    repo_root: str = None,
) -> List[str]:
    """Build the GHDL elaboration command.

    Args:
        top_entity: Top entity name to elaborate
        workdir: Working directory for GHDL
        ghdl_extra_flags: Additional GHDL flags
        work_library: Custom library name (default: "work")
        files: List of files for Synopsys detection
        repo_root: Repository root for Synopsys package detection
    """
    cmd = ["ghdl", "-e", "--std=08", f"--workdir={workdir}"]

    # Add custom library name if specified
    if work_library and work_library != "work":
        cmd.append(f"--work={work_library}")

    # Use validation flags
    flags = _validation_flags(ghdl_extra_flags, files, repo_root)
    if flags:
        cmd.extend(flags)

    cmd.append(top_entity)

    return cmd


def _selected_generic_cmd(
    cmd: List[str], top_entity: str, context: RunContext | None,
) -> List[str]:
    """Validate selected generics on their requested top at simulation time zero."""
    if (context is None or context.selected_projection is None
            or top_entity != context.top_module_override):
        return cmd
    generics = context.selected_projection["vhdl_generics"]
    if not generics:
        return cmd
    return ([cmd[0], "-r", *cmd[2:],
             *(f"-g{name}={value}" for name, value in generics.items()),
             "--stop-time=0ns"])


def _compile_bound_vhdl(repo_root, top_entity, top_entity_file, flags, timeout,
                        context, invocations, workdir):
    """Analyze an audited ordered closure one file at a time in its library."""
    from .vhdl_binding import resolve_binding
    from processor_discover.core.api import CandidateInvocationRecord
    context.cache.pop("vhdl_binding_evidence", None)
    try:
        binding = resolve_binding(context.cache["vhdl_source_contract"], repo_root,
                                  top_entity_file)
    except ImportError as exc:
        reason = f"vhdl_binding_dependency_unavailable: {exc}"
        invocations.append(CandidateInvocationRecord(
            command="ghdl", argv=[], input_files=[], source_files=[],
            outcome="unavailable", reason=reason))
        return 1, reason, [], [], []
    except ValueError as exc:
        reason = f"vhdl_binding_input: {exc}"
        invocations.append(CandidateInvocationRecord(
            command="ghdl", argv=[], input_files=[], source_files=[],
            outcome="skipped", reason=reason))
        return 1, reason, [], [], []
    context.cache["vhdl_binding_evidence"] = binding
    files = binding["files"]
    libraries = binding["libraries"]
    last_cmd = []
    log = ""
    for path in files:
        cmd = _build_ghdl_cmd([path], top_entity, workdir, flags,
                              libraries[path], repo_root)
        # All analyzed libraries share this isolated work directory.
        cmd.insert(4, f"-P{workdir}")
        last_cmd = cmd
        limit = context.command_timeout(timeout)
        if limit <= 0:
            return 1, "[TIMEOUT] Run deadline exhausted", files, [], last_cmd
        rc, output = _run(cmd, repo_root, limit, invocations=invocations,
                          source_files=[path])
        log += output
        if context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and limit < timeout) or rc:
            return rc or 1, log, files, [], last_cmd
    cmd = _build_elab_cmd(top_entity, workdir, flags, binding["top_library"],
                          files, repo_root)
    cmd.insert(4, f"-P{workdir}")
    cmd = _selected_generic_cmd(cmd, top_entity, context)
    last_cmd = cmd
    limit = context.command_timeout(timeout)
    if limit <= 0:
        return 1, log + "\n[TIMEOUT] Run deadline exhausted", files, [], last_cmd
    rc, output = _run(cmd, repo_root, limit, invocations=invocations,
                      source_files=files)
    context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and limit < timeout)
    return rc, log + output, files, [], last_cmd


def _compile_manifest_libraries(repo_root, top_entity, flags, timeout,
                                context, invocations, workdir, plan):
    """Compile a source-owned VHDL closure in its declared libraries."""
    files = list(plan.files)
    context.cache["vhdl_binding_evidence"] = {
        "files": files, "libraries": dict(plan.libraries),
        "top_library": plan.top_library,
        "source_origin": "repository_vhdl_manifests",
    }
    log = ""
    last_cmd = []
    # The generic Discover runner supplies --std=08. These repository
    # manifests include VHDL-93 sources (including simulation packages that
    # are invalid under 08), so keep one effective standard in each command.
    effective_flags = [flag for flag in (flags or []) if not flag.startswith("--std=")]
    for path in files:
        cmd = _build_ghdl_cmd([path], top_entity, workdir, effective_flags,
                              plan.libraries[path], repo_root)
        cmd[2] = "--std=93c"
        cmd.insert(4, f"-P{workdir}")
        last_cmd = cmd
        limit = context.command_timeout(timeout)
        if limit <= 0:
            return 1, log + "\n[TIMEOUT] Run deadline exhausted", files, [], last_cmd
        rc, output = _run(cmd, repo_root, limit, invocations=invocations,
                          source_files=[path])
        log += output
        if context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and limit < timeout) or rc:
            return rc or 1, log, files, [], last_cmd
    cmd = _build_elab_cmd(top_entity, workdir, effective_flags, plan.top_library,
                          files, repo_root)
    cmd[2] = "--std=93c"
    cmd.insert(4, f"-P{workdir}")
    cmd = _selected_generic_cmd(cmd, top_entity, context)
    last_cmd = cmd
    limit = context.command_timeout(timeout)
    if limit <= 0:
        return 1, log + "\n[TIMEOUT] Run deadline exhausted", files, [], last_cmd
    rc, output = _run(cmd, repo_root, limit, invocations=invocations,
                      source_files=files)
    context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and limit < timeout)
    return rc, log + output, files, [], last_cmd


def compile_incremental(
    repo_root: str,
    repo_name: str,
    top_entity: str,
    top_entity_file: str,
    modules: List[Tuple[str, str]],
    ghdl_extra_flags: List[str] = None,
    max_iterations: int = 20,
    timeout: int = 300,
    context: RunContext | None = None,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
) -> Tuple[int, str, List[str], List[str], str]:
    """
    Incrementally compile VHDL starting from the top entity.

    Args:
        repo_root: Repository root directory
        repo_name: Repository name for path normalization
        top_entity: Name of the top entity
        top_entity_file: Path to the file containing the top entity
        modules: List of (module_name, file_path) tuples
        ghdl_extra_flags: Additional GHDL flags
        max_iterations: Maximum number of iterations
        timeout: Timeout for each GHDL command

    Returns: (return_code, log, final_files, include_dirs, last_cmd)
    """
    if context is not None:
        max_iterations = context.maximize_attempts or max_iterations

    print_green(
        f"[GHDL-INCREMENTAL] Starting incremental compilation for top entity: {top_entity}"
    )
    print_blue(f"[GHDL-INCREMENTAL] Top entity file: {top_entity_file}")
    print_blue(f"[GHDL-INCREMENTAL] Repo root (absolute): {repo_root}")

    # Each call gets an independent temporary GHDL library directory.
    workdir = tempfile.mkdtemp(prefix="ghdl_work_", dir=repo_root)

    try:
        if context is not None:
            context.cache.pop("vhdl_binding_evidence", None)
        if context is not None and "vhdl_source_contract" in context.cache:
            return _compile_bound_vhdl(repo_root, top_entity, top_entity_file,
                                       ghdl_extra_flags, timeout, context,
                                       invocations if invocations is not None else [], workdir)
        if context is not None and not context.dependency_target:
            from processor_discover.sources.vhdl_library_plan import plan_vhdl_libraries
            library_plan = plan_vhdl_libraries(repo_root, top_entity_file)
            if library_plan is not None:
                return _compile_manifest_libraries(
                    repo_root, top_entity, ghdl_extra_flags, timeout, context,
                    invocations if invocations is not None else [], workdir,
                    library_plan,
                )
        # --- source-plan integration (D3-D) --------------------------------
        source_plan: Dict[str, object] | None = None
        if context is not None:
            source_plan = context.cache.get("source_plan")
        has_dependency_target = bool(
            context is not None and context.dependency_target
            and (context.cache.get("manifest_selection") or {}).get("status") == "supported"
        )
        plan_files, strict_mode = _build_plan_file_list(
            top_entity_file, source_plan or {}, has_dependency_target
        )
        if not has_dependency_target:
            authored_files = _local_vhdl_filelist(repo_root, top_entity_file)
            if authored_files is not None:
                plan_files, strict_mode = authored_files, True
        if has_dependency_target and not plan_files:
            reason = "selected manifest has no matching VHDL top source"
            if invocations is not None:
                from processor_discover.core.api import CandidateInvocationRecord
                invocations.append(CandidateInvocationRecord(
                    command="ghdl", argv=[], input_files=[], source_files=[],
                    outcome="skipped", reason=reason,
                ))
            return 1, reason, [], [], []

        if plan_files:
            # Use the plan-derived file list.
            current_files = list(plan_files)
            added_files_history: set[str] = set(current_files)
            if strict_mode:
                print_blue(
                    f"[GHDL-INCREMENTAL] Manifest-selected plan: "
                    f"{len(current_files)} files, strict mode"
                )
            else:
                print_blue(
                    f"[GHDL-INCREMENTAL] Heuristic plan: "
                    f"{len(current_files)} files (top + prerequisites)"
                )
        else:
            # No usable plan — fall back to current incremental behaviour.
            current_files = [top_entity_file]
            added_files_history = set([top_entity_file])
            strict_mode = False

        last_cmd = []

        # Detect and filter out vendor-specific files
        vendor_files = _detect_vendor_libraries([top_entity_file], repo_root)
        if vendor_files:
            print_red(
                f"[GHDL-INCREMENTAL] ✗ Top entity file uses vendor-specific libraries, cannot compile with GHDL"
            )
            if invocations is not None:
                from processor_discover.core.api import CandidateInvocationRecord

                invocations.append(
                    CandidateInvocationRecord(
                        command="ghdl",
                        argv=[],
                        input_files=[],
                        raw_log="",
                        exit_code=-1,
                        outcome="skipped",
                        reason="Top entity file uses vendor-specific libraries incompatible with GHDL",
                    )
                )
            return (
                1,
                "Top entity file contains vendor-specific libraries incompatible with GHDL",
                current_files,
                [],
                last_cmd,
            )

        # Detect if files use a custom library name (like "neorv32" instead of "work")
        work_library = _detect_custom_library(repo_root, [top_entity_file])

        # Track if files have been reordered by dependency analysis
        # If True, don't re-order them with the simple package-first sort
        files_are_dependency_ordered = bool(plan_files)

        for iteration in range(1, max_iterations + 1):
            print_blue(
                f"[GHDL-INCREMENTAL] Iteration {iteration}/{max_iterations} | files={len(current_files)}"
            )

            # Clean work library from previous iteration to avoid stale analysis
            _ghdl_clean_work(repo_root, workdir, work_library)

            # Order files (packages first, then fine-tune based on dependencies)
            # But if files are already dependency-ordered, preserve that order
            if files_are_dependency_ordered:
                ordered_files = current_files  # Keep existing dependency order
            else:
                ordered_files = _order_vhdl_files(current_files, repo_root)

            # Build and run GHDL command
            cmd = _build_ghdl_cmd(
                ordered_files,
                top_entity,
                workdir,
                ghdl_extra_flags,
                work_library,
                repo_root,
            )
            last_cmd = cmd

            print_blue(f"[GHDL-INCREMENTAL] Files: {', '.join(ordered_files)}")

            effective_timeout = context.command_timeout(timeout) if context else timeout
            if effective_timeout <= 0:
                return 1, "[TIMEOUT] Run deadline exhausted", current_files, [], invocations[-1].argv if invocations else []
            rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations, source_files=ordered_files)
            if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                return rc, output, current_files, [], last_cmd

            # In strict (manifest) mode, a failed analyze means the authored
            # source list cannot be compiled — report failure immediately.
            if strict_mode and rc != 0:
                print_red(
                    f"[GHDL-INCREMENTAL] ✗ Analyze failed in strict mode — "
                    f"reporting failure with authored source list"
                )
                break

            if rc == 0:
                # Analysis successful, now try elaboration to catch missing entity instantiations
                print_blue(
                    f"[GHDL-INCREMENTAL] Analysis succeeded, running elaboration..."
                )
                elab_cmd = _build_elab_cmd(
                    top_entity,
                    workdir,
                    ghdl_extra_flags,
                    work_library,
                    ordered_files,
                    repo_root,
                )
                elab_cmd = _selected_generic_cmd(elab_cmd, top_entity, context)
                last_cmd = elab_cmd
                effective_timeout = context.command_timeout(timeout) if context else timeout
                if effective_timeout <= 0:
                    return 1, output + "\n[TIMEOUT] Run deadline exhausted", current_files, [], invocations[-1].argv if invocations else []
                rc_elab, output_elab = _run(elab_cmd, repo_root, effective_timeout, invocations=invocations, source_files=ordered_files)
                if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                    return rc_elab, output + "\n" + output_elab, current_files, [], last_cmd

                if rc_elab == 0:
                    print_green(
                        f"[GHDL-INCREMENTAL] ✓ Elaboration successful after {iteration} iterations!"
                    )
                    return rc_elab, output + "\n" + output_elab, current_files, [], last_cmd

                # Elaboration failed - parse errors from elaboration output
                print_yellow(
                    f"[GHDL-INCREMENTAL] Elaboration failed, need to add more dependencies..."
                )
                if strict_mode:
                    # In manifest/strict mode, do not add files on elaboration failure.
                    print_red(
                        f"[GHDL-INCREMENTAL] ✗ Elaboration failed in strict mode — "
                        f"reporting failure with authored source list"
                    )
                    break
                output = (
                    output + "\n" + output_elab
                )  # Combine both outputs for error parsing

            # Try dynamic reordering based on error messages
            reordered_files = _reorder_by_dependencies(ordered_files, output, repo_root)
            if reordered_files != ordered_files:
                # Files were reordered, try compiling again with new order
                print_yellow(f"[GHDL-INCREMENTAL] Trying with reordered files...")
                # Clean work library before retry to ensure fresh analysis
                _ghdl_clean_work(repo_root, workdir, work_library)
                cmd = _build_ghdl_cmd(
                    reordered_files, top_entity, workdir, ghdl_extra_flags, work_library
                )
                last_cmd = cmd
                effective_timeout = context.command_timeout(timeout) if context else timeout
                if effective_timeout <= 0:
                    return 1, "[TIMEOUT] Run deadline exhausted", current_files, [], invocations[-1].argv if invocations else []
                rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations, source_files=reordered_files)
                if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                    return rc, output, current_files, [], last_cmd

                # Mark files as dependency-ordered so we preserve this order in next iteration
                files_are_dependency_ordered = True

                if rc == 0:
                    # Analysis successful after reordering, try elaboration
                    print_blue(
                        f"[GHDL-INCREMENTAL] Analysis succeeded after reordering, running elaboration..."
                    )
                    elab_cmd = _build_elab_cmd(
                        top_entity, workdir, ghdl_extra_flags, work_library
                    )
                    elab_cmd = _selected_generic_cmd(elab_cmd, top_entity, context)
                    last_cmd = elab_cmd
                    effective_timeout = context.command_timeout(timeout) if context else timeout
                    if effective_timeout <= 0:
                        return 1, output + "\n[TIMEOUT] Run deadline exhausted", current_files, [], invocations[-1].argv if invocations else []
                    rc_elab, output_elab = _run(elab_cmd, repo_root, effective_timeout, invocations=invocations, source_files=reordered_files)
                    if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                        return rc_elab, output + "\n" + output_elab, current_files, [], last_cmd

                    if rc_elab == 0:
                        print_green(
                            f"[GHDL-INCREMENTAL] ✓ Elaboration successful after reordering!"
                        )
                        return rc_elab, output + "\n" + output_elab, current_files, [], last_cmd

                    # Elaboration failed - parse errors
                    print_yellow(
                        f"[GHDL-INCREMENTAL] Elaboration failed after reordering..."
                    )
                    if strict_mode:
                        print_red(
                            f"[GHDL-INCREMENTAL] ✗ Elaboration failed after reordering "
                            f"in strict mode — reporting failure"
                        )
                        break
                    output = output + "\n" + output_elab

                # Update current_files to maintain the new order
                current_files = reordered_files

            # Parse errors
            missing_entities = _parse_missing_entities(output)
            missing_packages = _parse_missing_packages(output)

            # Filter out packages that are actually entities (avoid duplicates)
            # If a symbol appears as both, it's an entity
            entity_names_lower = set(e.lower() for e in missing_entities)
            missing_packages = [
                p for p in missing_packages if p.lower() not in entity_names_lower
            ]

            print_blue(
                f"[GHDL-INCREMENTAL] Missing: entities={len(missing_entities)} packages={len(missing_packages)}"
            )

            added_something = False

            # Add missing packages first (they must come before entities)
            for pkg_name in missing_packages:
                pkg_files = _find_file_declaring_package(
                    repo_root, pkg_name, modules, repo_name
                )

                if pkg_files:
                    for pkg_file in pkg_files:
                        if pkg_file not in added_files_history:
                            # Check for vendor-specific libraries before adding
                            vendor_files = _detect_vendor_libraries(
                                [pkg_file], repo_root
                            )
                            if vendor_files:
                                print_yellow(
                                    f"[GHDL-INCREMENTAL] Skipping {pkg_file} due to vendor-specific libraries"
                                )
                                continue

                            # Just append - let the reordering functions handle proper positioning
                            current_files.append(pkg_file)
                            added_files_history.add(pkg_file)
                            print_green(
                                f"[GHDL-INCREMENTAL] + Adding package file: {pkg_file} (provides '{pkg_name}')"
                            )
                            added_something = True
                            break  # Use first candidate

            # Add missing entities
            for entity_name in missing_entities:
                entity_files = _find_file_declaring_entity(
                    repo_root, entity_name, modules, repo_name
                )

                if entity_files:
                    for entity_file in entity_files:
                        if entity_file not in added_files_history:
                            # Check for vendor-specific libraries before adding
                            vendor_files = _detect_vendor_libraries(
                                [entity_file], repo_root
                            )
                            if vendor_files:
                                print_yellow(
                                    f"[GHDL-INCREMENTAL] Skipping {entity_file} due to vendor-specific libraries"
                                )
                                continue

                            # Just append - let the reordering functions handle proper positioning
                            current_files.append(entity_file)
                            added_files_history.add(entity_file)
                            print_green(
                                f"[GHDL-INCREMENTAL] + Adding entity file: {entity_file} (provides '{entity_name}')"
                            )
                            added_something = True
                            break  # Use first candidate

            # If we added new files, reset dependency ordering flag
            # so the new files get properly ordered in the next iteration
            if added_something:
                files_are_dependency_ordered = False
                print_yellow(
                    f"[GHDL-INCREMENTAL] Added new files, will reorder in next iteration"
                )
                print_blue(
                    f"[GHDL-INCREMENTAL] Current file order: {', '.join(current_files)}"
                )

                # Immediately try reordering to fix dependency issues
                reordered_files = _reorder_by_dependencies(
                    current_files, output, repo_root
                )
                if reordered_files != current_files:
                    print_yellow(
                        f"[GHDL-INCREMENTAL] Reordering files after adding dependencies..."
                    )
                    print_blue(
                        f"[GHDL-INCREMENTAL] New file order: {', '.join(reordered_files)}"
                    )
                    current_files = reordered_files
                    files_are_dependency_ordered = True
                else:
                    print_yellow(f"[GHDL-INCREMENTAL] No reordering needed or possible")
                    # Try basic VHDL ordering (packages first, then entities)
                    basic_ordered = _order_vhdl_files(current_files, repo_root)
                    if basic_ordered != current_files:
                        print_yellow(
                            f"[GHDL-INCREMENTAL] Applying basic VHDL ordering..."
                        )
                        print_blue(
                            f"[GHDL-INCREMENTAL] Basic ordered: {', '.join(basic_ordered)}"
                        )
                        current_files = basic_ordered

            # Check if we're stuck
            if not added_something:
                print_red(
                    f"[GHDL-INCREMENTAL] ✗ No progress made in iteration {iteration}"
                )
                print_red("[GHDL-INCREMENTAL] Still have unresolved dependencies:")
                for e in missing_entities:
                    print_red(f"  - Entity: {e}")
                for p in missing_packages:
                    print_red(f"  - Package: {p}")

                print_blue(f"[GHDL-INCREMENTAL] Current files in order:")
                for i, f in enumerate(current_files):
                    print_blue(f"  {i+1}. {f}")

                # Fallback: if we've made significant progress but are stuck, try including all VHDL files
                # (skipped in strict/manifest mode — the authored list is authoritative)
                if not strict_mode and iteration > 2 and len(current_files) > 5:
                    print_yellow(
                        "[GHDL-INCREMENTAL] Attempting fallback: including ALL VHDL files..."
                    )
                    all_vhdl_files = []
                    for mod_name, file_path in modules:
                        normalized_path = (
                            _normalize_file_path(file_path, repo_name)
                            if repo_name
                            else file_path
                        )
                        if (
                            normalized_path.lower().endswith((".vhd", ".vhdl"))
                            and normalized_path not in added_files_history
                        ):
                            # Check for vendor-specific libraries before adding
                            vendor_files = _detect_vendor_libraries(
                                [normalized_path], repo_root
                            )
                            if vendor_files:
                                print_yellow(
                                    f"[GHDL-INCREMENTAL] Skipping {normalized_path} in fallback due to vendor-specific libraries"
                                )
                                continue
                            all_vhdl_files.append(normalized_path)

                    if all_vhdl_files:
                        # Just append all files - let the reordering functions handle proper positioning
                        current_files.extend(all_vhdl_files)
                        for vhdl_file in all_vhdl_files:
                            added_files_history.add(vhdl_file)

                        print_green(
                            f"[GHDL-INCREMENTAL] Added {len(all_vhdl_files)} additional VHDL files for fallback"
                        )

                        # Force a complete reordering with all files
                        ordered_all = _order_vhdl_files(current_files, repo_root)
                        if ordered_all != current_files:
                            print_yellow("[GHDL-INCREMENTAL] Reordering all files...")
                            current_files = ordered_all

                        added_something = True
                        files_are_dependency_ordered = False  # Trigger reordering

                if not added_something:
                    break

        print_red(
            f"[GHDL-INCREMENTAL] ✗ Failed to achieve clean compilation after {max_iterations} iterations"
        )
        return 1, output, current_files, [], last_cmd  # Explicitly return failure code

    finally:
        # Clean up work directory
        try:
            shutil.rmtree(workdir, ignore_errors=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# GHDL diagnostic adapter
# ---------------------------------------------------------------------------

_GHDL_ERROR_RE = re.compile(r"^(\S+\.vhdl?):(\d+):(\d+):(error|warning):\s*(.*)$", re.I)


def _classify_ghdl_category(message: str) -> str:
    """Map a GHDL error message to a diagnostic category."""
    lower = message.lower()
    if "no declaration for" in lower or 'unit "' in lower and "not found in library" in lower or 'unit "' in lower and "not found" in lower:
        return "missing_entity"
    if "package" in lower and ("not found" in lower or "not declared" in lower or "missing" in lower):
        return "missing_package"
    if "syntax error" in lower or "unexpected" in lower or "expecting" in lower or "reserved keyword" in lower:
        return "syntax_error"
    if "missing or unreadable" in lower:
        return "missing_include"
    # Source ordering: elaboration before declaration, body mismatch, etc.
    if "elaborated before" in lower or "body" in lower and ("elaborat" in lower or "mismatch" in lower or "incomple" in lower):
        return "source_ordering"
    if "not found" in lower and "unit" in lower:
        return "source_ordering"
    # Vendor IP dependency — require specific vendor name in quoted identifier
    if re.search(r"[\"']\S*(?:intel|xilinx|altera|nvidia|quartus|vivado|ip_core|aldec)\S*[\"']", lower):
        return "vendor_ip_dependency"
    return "unknown"


def _classify_ghdl_recovery(category: str) -> str:
    """Map a GHDL category to a recovery class."""
    if category in ("missing_entity", "missing_package"):
        return "auto_add_file"
    if category == "source_ordering":
        return "auto_add_file"
    if category == "missing_include":
        return "auto_add_include_dir"
    if category == "syntax_error":
        return "manual_edit"
    if category == "parameter_port_mismatch":
        return "manual_edit"
    if category == "unsupported_language_construct":
        return "manual_edit"
    if category == "vendor_ip_dependency":
        return "fallback"
    return "none"


def _parse_ghdl_error_location(line: str):
    """Extract (file, line, col) from a GHDL error line.

    Format: file.vhd:line:col:(error|warning): message
    Returns (file, line, col) where line/col are ints or None.
    """
    m = _GHDL_ERROR_RE.match(line)
    if m:
        return m.group(1), int(m.group(2)), int(m.group(3))
    return None, None, None


def _resolve_path_safe(repo_root: str, rel_path: str) -> Optional[str]:
    """Resolve *rel_path* relative to *repo_root* and verify it stays inside root.

    Returns the canonical (real) path when it is a regular file inside the
    repository, or ``None`` when traversal is detected.
    """
    if rel_path is None:
        return None
    try:
        joined = os.path.join(repo_root, rel_path)
        real = os.path.realpath(joined)
    except Exception:
        return None
    # Must be inside the canonical repo root
    canon_root = os.path.realpath(repo_root)
    if not real.startswith(canon_root + os.sep) and real != canon_root:
        return None
    # Must be an existing regular file
    if not os.path.isfile(real):
        return None
    return real


def _extract_ghdl_source_context(log_text: str, file: Optional[str], line: Optional[int], repo_root: Optional[str] = None) -> Optional[str]:
    """Extract a short source snippet around (file, line) from log text or actual file."""
    if file is None or line is None:
        return None
    # Security: ensure file path stays within repo_root before reading
    if repo_root:
        safe_path = _resolve_path_safe(repo_root, file)
        if safe_path is None:
            return None
        try:
            with open(safe_path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
                if 1 <= line <= len(lines):
                    ctx = lines[line - 1].rstrip("\n")
                    return ctx
        except Exception:
            pass
    return None


def build_ghdl_diagnostics(
    log_text: str,
    candidate_id: str,
    invocation_id: str,
    repo_root: Optional[str] = None,
) -> List["DiagnosticRecord"]:
    """Parse a GHDL log and return structured DiagnosticRecords.

    Handles GHDL error format: file:line:col:error: message
    as well as plain "no declaration for" messages.

    Args:
        log_text: Full GHDL log output (stdout + stderr).
        candidate_id: The candidate_id for all produced diagnostics.
        invocation_id: The invocation_id that produced these diagnostics.
        repo_root: Repository root for source context extraction.

    Returns:
        List of DiagnosticRecord instances.
    """
    diagnostics: List["DiagnosticRecord"] = []
    seen: set = set()

    # Check for tool failure indicators (process killed, OOM, missing executable, launch exception)
    lower_log = log_text.lower()
    if any(kw in lower_log for kw in ["killed", "out of memory", "oom", "permission denied"]) or "[exception]" in lower_log:
        key = "tool_failure"
        if key not in seen:
            seen.add(key)
            diagnostics.append(DiagnosticRecord(
                category="tool_failure",
                severity="unknown",
                raw_message=log_text.strip()[:1024],
                candidate_id=candidate_id,
                invocation_id=invocation_id,
                recovery_class="none",
            ))
        return diagnostics

    for line in log_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        # Parse structured GHDL errors and warnings with source positions
        file, line_num, col_num = _parse_ghdl_error_location(stripped)
        if file and line_num is not None:
            # Extract message after the severity marker
            msg_match = _GHDL_ERROR_RE.match(stripped)
            message = msg_match.group(5) if msg_match else stripped
            raw_message = stripped
            category = _classify_ghdl_category(message)
            recovery = _classify_ghdl_recovery(category)
            source_ctx = _extract_ghdl_source_context(log_text, file, line_num, repo_root)

            key = (file, line_num, col_num, raw_message)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category=category,
                    severity=msg_match.group(4).lower(),
                    raw_message=raw_message,
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class=recovery,
                ))
            continue

        # Source ordering: elaboration before declaration, body mismatch, etc.
        lower_stripped = stripped.lower()
        is_source_ordering = ("elaborated before" in lower_stripped or
                ("body" in lower_stripped and
                 ("elaborat" in lower_stripped or "mismatch" in lower_stripped or "incomple" in lower_stripped)))
        if is_source_ordering:
            file, line_num, col_num = _parse_ghdl_error_location(stripped)
            source_ctx = _extract_ghdl_source_context(log_text, file, line_num, repo_root)
            key = ("source_ordering", file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="source_ordering",
                    raw_message=stripped,
                    severity="error" if re.search(r"(?:^|:)\s*error\s*:", stripped, re.I) else "unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class="auto_add_file",
                ))
            continue

        # Vendor IP dependency — only on error-context lines
        if (re.search(r"\b[\w.-]*(?:intel|xilinx|altera|nvidia|quartus|vivado|ip_core|aldec)[\w.-]*\b", lower_stripped)
                and any(kw in lower_stripped for kw in ("not found", "missing", "undefined", "no declaration"))):
            key = ("vendor_ip_dependency", None, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="vendor_ip_dependency",
                    raw_message=stripped,
                    severity="error" if re.search(r"(?:^|:)\s*error\s*:", stripped, re.I) else "unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="fallback",
                ))
            continue

        # Fallback: plain error lines that don't match structured format.
        # Catches error-like lines that GHDL emits without the file:line:col:error: format
        # (e.g. "no declaration for ...") as well as lines containing "error".
        # All unstructured error lines get "unknown" since we can't extract location info.
        lower_stripped = stripped.lower()
        if stripped and any(kw in lower_stripped for kw in ("error", "no declaration", "undefined", "unexpected", "syntax", "missing")) and stripped not in seen:
            seen.add(stripped)
            recovery = _classify_ghdl_recovery("unknown")
            diagnostics.append(DiagnosticRecord(
                category="unknown",
                raw_message=stripped,
                severity="error" if re.search(r"(?:^|:)\s*error\s*:", stripped, re.I) else "unknown",
                candidate_id=candidate_id,
                invocation_id=invocation_id,
                recovery_class=recovery,
            ))

    return diagnostics


def _diagnostics_for_invocations(candidate: CandidateResult, repo_root: str) -> List[DiagnosticRecord]:
    """Parse each captured GHDL output with the ID of its producing call.

    Invocation IDs are finalized by CandidateResult.__post_init__, so this
    must run after constructing the candidate. Repeated messages from retries
    remain separate evidence because each call has a distinct invocation ID.
    """
    diagnostics: List[DiagnosticRecord] = []
    for invocation in candidate.invocations:
        if invocation.raw_log:
            parsed = build_ghdl_diagnostics(
                invocation.raw_log, candidate.candidate_id,
                invocation.invocation_id, repo_root,
            )
            if not parsed and invocation.outcome != "success":
                parsed = [DiagnosticRecord(
                    category="unknown", raw_message=line.strip(),
                    candidate_id=candidate.candidate_id,
                    invocation_id=invocation.invocation_id,
                ) for line in invocation.raw_log.splitlines() if line.strip()]
            diagnostics.extend(parsed)
    return diagnostics


def incremental_compilation(
    repo_root: str,
    repo_name: str,
    top_candidates: List[str | Tuple[str, str]],
    modules: List[Tuple[str, str]],
    ghdl_extra_flags: List[str] = None,
    timeout: int = 300,
    top_module_override: Optional[str] = None,
    context: RunContext | None = None,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
) -> Tuple[bool, str, List[str], str, str]:
    """
    Try incremental compilation with multiple top entity candidates.

    Args:
        repo_root: Repository root directory
        repo_name: Repository name
        top_candidates: Names for legacy callers, or (name, file) pairs for
            declaration-specific attempts.
        modules: List of (module_name, file_path) tuples
        ghdl_extra_flags: Additional GHDL flags
        timeout: Timeout for each operation

    Returns: (success, log, final_files, selected_top, last_cmd)
    """
    if context is not None and context.top_module_override is not None:
        top_module_override = context.top_module_override

    print_green(
        f"[GHDL-INCREMENTAL] Trying incremental bottom-up approach for {repo_name}"
    )
    def _name_file(entry: str | Tuple[str, str]) -> tuple[str, str]:
        return entry if isinstance(entry, tuple) else (entry, "")

    def _untried(entry: str | Tuple[str, str], reason: str) -> dict:
        name, source = _name_file(entry)
        record = {"top_module": name, "reason": reason}
        if isinstance(entry, tuple):
            record["top_file"] = source
        return record

    print_blue(
        f"[GHDL-INCREMENTAL] Candidates to try: {', '.join(_name_file(c)[0] for c in top_candidates[:10])}"
    )

    # Deduplicate by pair while preserving order.
    top_candidates = list(dict.fromkeys(top_candidates))
    # Limit attempted distinct candidates, including a requested top.
    MAX_CANDIDATES = context.max_candidates if context else 10
    if len(top_candidates) > MAX_CANDIDATES:
        if context is not None:
            context.stop_reason = "candidate_limit"
            context.untried_candidates.extend(
                _untried(entry, "candidate_limit")
                for entry in top_candidates[MAX_CANDIDATES:]
            )
        print_yellow(
            f"[GHDL-INCREMENTAL] Limiting to top {MAX_CANDIDATES} candidates (out of {len(top_candidates)})"
        )
        top_candidates = top_candidates[:MAX_CANDIDATES]

    first_success = None
    def _first_heuristic(name: str) -> bool:
        return bool(
            context and name == context.cache.get("heuristic_first_top")
            and not any("first_heuristic" in prior.roles for prior in context.candidates)
        )

    for idx, entry in enumerate(top_candidates, 1):
        candidate, top_entity_file = _name_file(entry)
        if context is not None and (context.remaining() == 0 or context.stop_reason in {"command_timeout", "output_limit", "interrupted", "resource_limit"}):
            reason = "run_timeout" if context.remaining() == 0 else context.stop_reason
            context.untried_candidates.extend(
                _untried(item, reason) for item in top_candidates[idx - 1:]
            )
            break
        # Each candidate gets its own invocations list so that records
        # from one candidate never leak into another candidate's report.
        candidate_invocations: List["CandidateInvocationRecord"] = []
        print_blue(
            f"[GHDL-INCREMENTAL] === Candidate {idx}/{len(top_candidates)}: {candidate} ==="
        )
        print_green(f"[GHDL-INCREMENTAL] Testing top entity: {candidate}")

        # Phase 3C: Use the exact file from the pair.  When the pair carries
        # an empty file (legacy / fallback path), fall back to searching.
        if top_entity_file:
            # Normalise to repo-relative path
            if os.path.isabs(top_entity_file):
                top_entity_file = os.path.relpath(top_entity_file, repo_root)
            # Strip temp/reponame/ prefix if present
            if top_entity_file.startswith(f"temp/{repo_name}/"):
                top_entity_file = top_entity_file.replace(f"temp/{repo_name}/", "")
                print_blue(
                    f"[GHDL-INCREMENTAL] Adjusted top entity file: {top_entity_file}"
                )
        else:
            # Legacy fallback: search for the entity file
            entity_files = _find_file_declaring_entity(
                repo_root, candidate, modules, repo_name
            )
            if not entity_files:
                print_yellow(
                    f"[GHDL-INCREMENTAL] Could not find file for entity '{candidate}'"
                )
                from processor_discover.core.api import CandidateInvocationRecord

                candidate_invocations.append(
                    CandidateInvocationRecord(
                        command="ghdl",
                        argv=[],
                        input_files=[],
                        raw_log="",
                        exit_code=-1,
                        outcome="skipped",
                        reason=f"Entity '{candidate}' was not found in the source list",
                    )
                )
                if context is not None:
                    roles = ["requested"] if candidate == context.top_module_override else ["first_heuristic" if _first_heuristic(candidate) else "fallback"]
                    message = f"Entity '{candidate}' was not found in the source list"
                    log_path = None
                    if context.config_path:
                        log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                        os.makedirs(log_dir, exist_ok=True)
                        log_path = os.path.join(log_dir, f"ghdl-attempt-{idx}.log")
                        with open(log_path, "w", encoding="utf-8") as log_file:
                            log_file.write(message + "\n")
                    context.candidates.append(CandidateResult(
                        top_module=candidate, roles=roles, status="failure",
                        errors=[message], log_path=log_path,
                        validation_level="analyze_elaborate",
                        build_context=({"selected_binding": context.selected_projection}
                                       if context.selected_projection is not None else {}),
                        repo_root=repo_root,
                        invocations=list(candidate_invocations),
                    ))
                    if context.config_path:
                        from processor_discover.core.config import save_failed_candidate_config
                        from processor_discover.reporting.output import create_output_json

                        partial = create_output_json(repo_name, context.repository_url or "", [], [], candidate, "08", False)
                        partial["discovery"] = {"has_successful_candidate": False, "candidate_status": "failure", "roles": roles, "errors": [message]}
                        save_failed_candidate_config(str(context.config_path), partial, repo_name, top_module=candidate, attempt_index=idx)
                continue
            top_entity_file = entity_files[0]

        if os.path.isabs(top_entity_file):
            top_entity_file = os.path.relpath(top_entity_file, repo_root)
        print_blue(f"[GHDL-INCREMENTAL] Top entity file (final): {top_entity_file}")
        print_blue(f"[GHDL-INCREMENTAL] Repo root: {repo_root}")
        print_blue(f"[GHDL-INCREMENTAL] Repo basename: {repo_name}")

        # Check if file exists
        full_path = (
            os.path.join(repo_root, top_entity_file)
            if not os.path.isabs(top_entity_file)
            else top_entity_file
        )
        if not os.path.exists(full_path):
            print_yellow(f"[GHDL-INCREMENTAL] ✗ File does not exist: {full_path}")
            from processor_discover.core.api import CandidateInvocationRecord

            candidate_invocations.append(
                CandidateInvocationRecord(
                    command="ghdl",
                    argv=[],
                    input_files=[],
                    raw_log="",
                    exit_code=-1,
                    outcome="skipped",
                    reason=f"Missing source file: {top_entity_file}",
                )
            )
            if context is not None:
                roles = ["requested"] if candidate == context.top_module_override else ["first_heuristic" if _first_heuristic(candidate) else "fallback"]
                message = f"Missing source file: {top_entity_file}"
                log_path = None
                if context.config_path:
                    log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                    os.makedirs(log_dir, exist_ok=True)
                    log_path = os.path.join(log_dir, f"missing-source-{idx}.log")
                    with open(log_path, "w", encoding="utf-8") as log_file:
                        log_file.write(message + "\n")
                context.candidates.append(CandidateResult(
                    top_module=candidate, top_file=top_entity_file, roles=roles,
                    status="failure", files=[top_entity_file], errors=[message], log_path=log_path,
                    validation_level="analyze_elaborate",
                    build_context=({"selected_binding": context.selected_projection}
                                   if context.selected_projection is not None else {}),
                    repo_root=repo_root,
                    invocations=list(candidate_invocations),
                ))
            continue

        print_green(f"[GHDL-INCREMENTAL] ✓ File exists: {full_path}")

        # Try incremental compilation
        rc, log, final_files, _include_dirs, last_cmd = compile_incremental(
            repo_root,
            repo_name,
            candidate,
            top_entity_file,
            modules,
            ghdl_extra_flags=ghdl_extra_flags,
            timeout=timeout,
            context=context,
            invocations=candidate_invocations,
        )
        normalized_files = [
            os.path.relpath(path, repo_root) if os.path.isabs(path) else path
            for path in final_files
        ]
        build_context = {
            "dependency_target": context.dependency_target if context else None,
            "language_version": context.language_version if context else "08",
        }
        if context and context.selected_projection is not None:
            build_context["selected_binding"] = context.selected_projection
        if context and "vhdl_binding_evidence" in context.cache:
            build_context["vhdl_binding"] = context.cache["vhdl_binding_evidence"]
        identity_files = normalized_files
        attempt_key = candidate_identity(CandidateResult(
            top_module=candidate, top_file=top_entity_file, files=identity_files,
            extra_flags=list(ghdl_extra_flags or []), build_context=build_context,
        ))
        _ghdl_existing = next(
            (prior for prior in context.candidates if candidate_identity(prior) == attempt_key),
            None,
        ) if context else None

        # Keep heuristic identity independent of an explicit request.
        requested = bool(context and candidate == context.top_module_override)
        first_heuristic = _first_heuristic(candidate)
        roles = (["requested"] if requested else []) + (["first_heuristic"] if first_heuristic else [])
        if not roles:
            roles = ["fallback"]
        rank = 1 if first_heuristic else (0 if requested else idx)
        log_path = None
        if context and context.config_path:
            log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, f"ghdl-attempt-{idx}.log")
            with open(log_path, "w", encoding="utf-8") as log_file:
                log_file.write(log or "")

        if rc == 0:
            print_green(f"[GHDL-INCREMENTAL] ✓ Success with top entity: {candidate}")
            print_blue(f"[GHDL-INCREMENTAL] Final files: {len(final_files)}")
            # Convert absolute paths to relative paths (relative to repo_root)
            normalized_files = []
            for f in final_files:
                if os.path.isabs(f):
                    # Make it relative to repo_root
                    try:
                        rel_path = os.path.relpath(f, repo_root)
                        normalized_files.append(rel_path)
                    except ValueError:
                        # If relpath fails (different drives on Windows), keep as is
                        normalized_files.append(f)
                else:
                    normalized_files.append(f)
            # Record the successful candidate (only if not already recorded)
            if _ghdl_existing is not None:
                _ghdl_existing.roles = list(dict.fromkeys(_ghdl_existing.roles + roles))
            elif context is not None:
                context.candidates.append(
                    CandidateResult(
                        top_module=candidate,
                        top_file=top_entity_file,
                        roles=roles,
                        heuristic_rank=rank,
                        status="compilation_success",
                        files=list(normalized_files),
                        include_dirs=[],
                        extra_flags=list(ghdl_extra_flags or []),
                        parameters={},
                        build_context=build_context,
                        compile_command=last_cmd,
                        exit_code=0,
                        errors=[],
                        log_path=log_path,
                        repo_root=repo_root,
                        invocations=list(candidate_invocations),
                    )
                )
            if first_success is None:
                first_success = (True, log, normalized_files, candidate, last_cmd)
            continue

        # Record failure candidate (only if not already recorded)
        if _ghdl_existing is not None:
            _ghdl_existing.roles = list(dict.fromkeys(_ghdl_existing.roles + roles))
        elif context is not None:
            context.candidates.append(
                CandidateResult(
                    top_module=candidate,
                    top_file=top_entity_file,
                    roles=roles,
                    heuristic_rank=rank,
                    status="inconclusive" if (context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}) or any(i.outcome in {"timeout", "unavailable", "interrupted", "output_limit", "resource_limit"} for i in candidate_invocations) or "[TIMEOUT]" in (log or "") else "failure",
                    files=list(normalized_files),
                    include_dirs=[],
                    extra_flags=list(ghdl_extra_flags or []),
                    parameters={},
                    build_context=build_context,
                    compile_command=last_cmd,
                    exit_code=rc,
                    errors=[line.strip() for line in log.splitlines() if "error" in line.lower()] or log.splitlines()[-5:],
                    log_path=log_path,
                    repo_root=repo_root,
                    invocations=list(candidate_invocations),
                )
            )
            context.candidates[-1].diagnostics = _diagnostics_for_invocations(
                context.candidates[-1], repo_root,
            )
            if context.config_path:
                from processor_discover.core.config import save_failed_candidate_config
                from processor_discover.reporting.output import create_output_json

                failed_config = create_output_json(
                    repo_name, context.repository_url or "", list(normalized_files),
                    [], candidate, "08", False,
                )
                failed_config["discovery"] = {
                    "has_successful_candidate": False,
                    "candidate_status": "inconclusive" if "[TIMEOUT]" in (log or "") else "failure",
                    "roles": roles,
                    "validation_level": "ghdl_analyze_or_elaborate",
                }
                save_failed_candidate_config(
                    str(context.config_path), failed_config, repo_name,
                    top_module=candidate, attempt_index=idx,
                )
        if (
            top_module_override
            and candidate == top_module_override
            and len(top_candidates) > 1
        ):
            print_yellow(
                f"[GHDL-INCREMENTAL] Override '{top_module_override}' failed, falling back to heuristic candidates..."
            )
        print_yellow(f"[GHDL-INCREMENTAL] ✗ Failed with top entity: {candidate}")

    if first_success is not None:
        return first_success
    print_red("[GHDL-INCREMENTAL] All candidates failed")
    return False, "", [], "", ""
