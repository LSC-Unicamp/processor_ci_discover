"""
Incremental Verilator runner - bottom-up dependency resolution.

Instead of starting with all files and removing problematic ones,
this approach starts with just the top module and incrementally adds
only the files that are actually needed based on Verilator's error messages.

Strategy:
1. Start with only the top module file
2. Run Verilator and parse errors for missing modules/packages/includes
3. Add only the files that provide those missing dependencies
4. Repeat until no more dependencies are needed or we hit a failure

This avoids the cascading exclusion problem by never adding files we don't need.
"""

from __future__ import annotations
from typing import List, Tuple, Set, Dict, Optional, Iterable
import os
import re
import signal
import select
import subprocess
import sys
import time
from pathlib import Path

from .hdl_resources import child_limits, exhaustion, CLEANUP_LIMITATION

from ..utils.log import print_green, print_yellow, print_red, print_blue

from processor_discover.sources.file_manager import find_missing_modules, find_missing_module_files
from processor_discover.core.api import RunContext, DiagnosticRecord

# ---------------------------------------------------------------------------
# Bounded-output constants (1 MiB cap, matching GHDL runner)
# ---------------------------------------------------------------------------
_MAX_OUTPUT_BYTES: int = 1024 * 1024  # 1 MiB
_OUTPUT_LIMIT_MARKER: bytes = b"[OUTPUT_LIMIT]\n"


def _detect_systemverilog_keyword_conflict(log_text: str) -> bool:
    """
    Detect if errors are caused by SystemVerilog reserved keywords being used as identifiers.
    Common keywords: dist, randomize, constraint, covergroup, inside, with, etc.

    Returns True if we should retry with plain Verilog mode.
    """
    # Pattern: syntax error, unexpected <KEYWORD>, expecting IDENTIFIER
    # This indicates the code uses a SystemVerilog keyword as an identifier
    sv_keywords = [
        "dist",
        "randomize",
        "constraint",
        "covergroup",
        "inside",
        "with",
        "foreach",
        "unique",
        "priority",
        "final",
        "alias",
        "matches",
        "tagged",
        "extern",
        "pure",
        "context",
        "solve",
        "before",
        "after",
    ]

    for keyword in sv_keywords:
        # Pattern: "syntax error, unexpected <keyword>, expecting IDENTIFIER"
        pattern = rf"syntax error, unexpected {keyword}, expecting IDENTIFIER"
        if re.search(pattern, log_text, re.IGNORECASE):
            print_yellow(
                f"[INCREMENTAL] Detected SystemVerilog keyword conflict: '{keyword}' used as identifier"
            )
            return True

    return False


def _normalize_path(path: str, repo_root: str) -> str:
    """Normalize a file path to be relative to repo_root."""
    try:
        if os.path.isabs(path):
            return os.path.relpath(path, repo_root).replace("\\", "/")
        return path.replace("\\", "/")
    except Exception:
        return path.replace("\\", "/")


def _run(
    cmd: List[str],
    cwd: str,
    timeout: float = 300,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
    source_files: Optional[List[str]] = None,
) -> Tuple[int, str]:
    """Run a subprocess command with wall-clock timeout and clean reaping.

    On POSIX the child is placed in a **new session** so that it becomes
    the session *and* process-group leader.  The ``proc.pid`` is then the
    correct group ID to target during cleanup — we never signal the
    parent's group.

    Uses a bounded ``select`` read loop so a descendant retaining stdout
    cannot extend the command's wall-clock deadline.

    Outcomes
    --------
    * **success**       – process exited 0 and ``raw_log`` had no error markers.
    * **failure**       – process exited non-zero.
    * **timeout**       – wall-clock exceeded *timeout* seconds.
    * **unavailable**   – the executable was not found (``FileNotFoundError``).
    * **interrupted**   – the caller received ``KeyboardInterrupt`` during run.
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

    try:
        proc = subprocess.Popen(cmd, **kwargs)  # type: ignore[arg-type]
        pgid = proc.pid if os.name == "posix" else None
    except FileNotFoundError:
        _record_missing(cmd, invocations, source_files)
        return 127, f"[UNAVAILABLE] {cmd[0]}: executable not found"
    except subprocess.SubprocessError:
        reason = "HDL resource limits could not be established"
        _record_invocation(cmd, "", None, "unavailable", reason, invocations, source_files)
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
        output_limited = getattr(exc, "output_limited", False)  # type: ignore[attr-defined]
        # Kill the child's process group so no orphan processes remain.
        _kill_process_group(proc, pgid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        # Capture remaining output after kill, respecting the budget.
        output += _drain_stdout(proc, _MAX_OUTPUT_BYTES - len(output.encode("utf-8")))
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
        _record_invocation(
            cmd, err_msg, 1, "failure",
            f"{type(exc).__name__}: {exc}", invocations, source_files,
            total_seen, output_limited, _MAX_OUTPUT_BYTES,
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
        reason = f"Verilator exceeded {timeout}s timeout"
        if rc <= 0:
            rc = 1
    elif interrupted:
        outcome = "interrupted"
        reason = f"Subprocess interrupted after {elapsed:.1f}s"
        if rc <= 0:
            rc = 1
    elif output_limited:
        outcome = "output_limit"
        reason = f"Output exceeded {_MAX_OUTPUT_BYTES} bytes"
        if rc <= 0:
            rc = 1
    elif os.name == "posix" and (limit := exhaustion(rc, raw_log)):
        outcome = "resource_limit"
        reason = limit
    elif re.search(r"(?m)^%Error(?:-|:)", raw_log):
        outcome = "failure"
        reason = "Verilator reported an error diagnostic"
        if rc == 0:
            rc = 1
    elif rc != 0:
        outcome = "failure"
        reason = f"Verilator exited with code {rc}"
    else:
        outcome = "success"
        reason = "Compilation succeeded"

    _record_invocation(
        cmd, raw_log, rc, outcome, reason, invocations, source_files,
        total_seen, output_limited, _MAX_OUTPUT_BYTES,
        CLEANUP_LIMITATION if (timed_out or interrupted) and os.name == "posix" else None,
    )

    return rc, raw_log


# ---------------------------------------------------------------------------
# Helper functions for _run
# ---------------------------------------------------------------------------

def _record_invocation(
    cmd: List[str],
    raw_log: str,
    exit_code: Optional[int],
    outcome: str,
    reason: str,
    invocations: Optional[List["CandidateInvocationRecord"]],
    source_files: Optional[List[str]] = None,
    bytes_seen: Optional[int] = None,
    output_limited: bool = False,
    limit_bytes: Optional[int] = None,
    cleanup_limitation: Optional[str] = None,
) -> None:
    """Append a :class:`~processor_discover.core.api.CandidateInvocationRecord`."""
    from processor_discover.core.api import CandidateInvocationRecord

    if invocations is None:
        return

    input_files = [
        a for a in cmd if a.endswith((".v", ".sv", ".svh", ".vhd", ".vhdl", ".h"))
    ]
    invocations.append(
        CandidateInvocationRecord(
            command=cmd[0] if cmd else "",
            argv=list(cmd),
            input_files=input_files,
            source_files=list(source_files) if source_files else [],
            include_dirs=[arg[2:] for arg in cmd if arg.startswith("-I")],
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

    Output is bounded to ``_MAX_OUTPUT_BYTES`` (1 MiB).  When the cap
    is exceeded a retained prefix and tail are returned with an
    ``[OUTPUT_LIMIT]`` sentinel between them.

    Returns ``(output_text, output_limited, total_seen_bytes)``.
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
            # fd may have been closed if process died unexpectedly.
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


def _record_missing(cmd: List[str], invocations, source_files=None) -> None:
    """Record a missing-executable invocation when *cmd[0]* not found."""
    if invocations is None:
        return
    from processor_discover.core.api import CandidateInvocationRecord

    input_files = [
        a for a in cmd if a.endswith((".v", ".sv", ".svh", ".vhd", ".vhdl", ".h"))
    ]
    invocations.append(
        CandidateInvocationRecord(
            command=cmd[0] if cmd else "",
            argv=list(cmd),
            input_files=input_files,
            source_files=list(source_files) if source_files else [],
            raw_log="",
            exit_code=127,
            outcome="unavailable",
            reason=f"Executable not found: {cmd[0]}",
            output_truncated=False,
            output_bytes_seen=None,
            output_limit_bytes=None,
        )
    )


def _parse_missing_modules(log_text: str) -> List[str]:
    """Extract missing module names from Verilator errors."""
    missing = set()
    patterns = [
        r"Cannot find file containing module: '([^']+)'",
        r'Cannot find file containing module: "([^"]+)"',
        r"Can't resolve module reference: '([^']+)'",  # For "Can't resolve module reference: 'module_name'"
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            missing.add(m.group(1))
    # Recovered modules enter the executable source list in this order.
    # A set's hash order would change the failed candidate's source order and ID.
    return sorted(missing)


def _parse_missing_packages(log_text: str) -> List[str]:
    """Extract missing package names from Verilator errors."""
    missing = set()
    patterns = [
        r"Package/class '([^']+)' not found",
        r"%Error-PKGNODECL:\s*[^:]+:\d+:\d+:\s*Package/class '([^']+)' not found",
        r"Importing from missing package '([^']+)'",  # For "Importing from missing package 'pkg_name'"
        r"Can't find typedef/interface:\s*'([^']+)'",  # Typedefs often come from packages
        r"Package/class for ':: reference' not found:\s*'([^']+)'",  # For namespace reference errors
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            missing.add(m.group(1))
    return list(missing)


def _parse_package_scope_references(log_text: str) -> List[str]:
    """
    Extract package names from scope resolution syntax errors (pkg::identifier).
    When Verilator sees 'pkg_name::something' but pkg_name is not defined,
    it reports "syntax error, unexpected ':'" - we can detect the package name
    from the source line shown in the error.
    """
    missing = set()
    # Look for patterns like: "localparam X = pkg_name::Something"
    # The error will show the line with the :: usage
    pattern = r"\b([a-zA-Z_][a-zA-Z0-9_]*)::"
    for m in re.finditer(pattern, log_text):
        pkg_name = m.group(1)
        # Filter out common non-package prefixes
        if pkg_name not in ["std", "this", "super", "local"]:
            missing.add(pkg_name)
    return list(missing)


def _parse_missing_includes(log_text: str) -> List[str]:
    """Extract missing include file names from Verilator errors."""
    missing = set()
    patterns = [
        r"Cannot find include file: ['\"]([^'\"]+)['\"]",
        r"can't find file \"([^\"]+)\"",
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            missing.add(m.group(1))
    return list(missing)


def _parse_missing_interfaces(log_text: str) -> List[str]:
    """Extract missing interface names from Verilator errors."""
    missing = set()
    patterns = [
        r"Cannot find file containing interface: '([^']+)'",
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            missing.add(m.group(1))
    return list(missing)


def _parse_included_files_with_errors(log_text: str, repo_root: str) -> List[str]:
    """
    Extract files that have typedef/package errors and are included from other files.
    These files (especially interfaces) often need to be compiled as standalone files.

    Pattern:
        %Error: path/to/file.sv:30:5: Can't find typedef/interface: 'TypeName'
           30 |     TypeName variable;
              |     ^~~~~~~~~
                parent/file.sv:110:1: ... note: In file included from 'parent.sv'

    Returns list of relative file paths that should be added to compilation.
    """
    files = set()
    # Pattern to match error in a file followed by "included from" note (with possible intervening lines)
    # Capture the file with the error
    pattern = r"%Error:\s*([a-zA-Z0-9_/.\\-]+\.sv[h]?):\d+:\d+:\s*Can't find (?:typedef/interface|package)[^\n]*(?:\n(?!%Error:)[^\n]*){0,5}?In file included from"

    for m in re.finditer(pattern, log_text, flags=re.MULTILINE):
        file_path = m.group(1)
        # Normalize path relative to repo_root
        rel_path = _normalize_path(file_path, repo_root)
        files.add(rel_path)

    return list(files)


def _autoloaded_unit_import_sources(
    log_text: str, repo_root: str, current_files: List[str]
) -> List[str]:
    """Find autoloaded modules whose unit-scope import needs explicit order.

    Verilator may find a module through an include directory while compiling
    the selected top. A package imported before that module declaration can
    then lose its compilation-unit context. Only promote a diagnostic-linked
    in-repository module when its imported package is already an explicit
    input and the error concerns a constant or unresolved imported name.
    """
    pattern = re.compile(
        r"^%Error(?:-[A-Z0-9_]+)?:\s+([^:\n]+\.(?:sv|v)):\d+:\d+:\s*"
        r"(?:Expecting expression to be constant|Can't convert defparam value to constant|"
        r"Can't find definition of variable)", re.MULTILINE,
    )
    matches = list(pattern.finditer(log_text))
    if not matches:
        return []

    root = Path(repo_root).resolve()
    providers: set[str] = set()
    for name in current_files:
        source = root / name
        if (not source.is_file() or source.is_symlink()
                or not source.resolve().is_relative_to(root)
                or source.stat().st_size > 1024 * 1024):
            continue
        content = _mask_sv_comments_strings(source.read_text(encoding="utf-8", errors="ignore"))
        providers.update(re.findall(r"\bpackage\s+([A-Za-z_]\w*)\s*;", content))
    if not providers:
        return []

    found: dict[str, None] = {}
    for match in matches:
        authored = Path(match.group(1))
        if authored.is_absolute() or ".." in authored.parts:
            continue
        source = root / authored
        resolved = source.resolve()
        if (not resolved.is_relative_to(root) or not source.is_file()
                or source.is_symlink() or source.stat().st_size > 1024 * 1024):
            continue
        relative = source.relative_to(root).as_posix()
        if relative in current_files:
            continue
        content = _mask_sv_comments_strings(source.read_text(encoding="utf-8", errors="ignore"))
        module = re.search(r"\bmodule\s+[A-Za-z_]\w*", content)
        if module is None:
            continue
        imports = re.finditer(r"^\s*import\s+([A-Za-z_]\w*)::\*\s*;", content, re.MULTILINE)
        if any(item.start() < module.start() and item.group(1) in providers for item in imports):
            found[relative] = None
    return list(found)


def _parse_missing_interfaces(log_text: str) -> List[str]:
    """Extract missing interface names from Verilator errors."""
    missing = set()
    patterns = [
        r"Cannot find file containing interface: '([^']+)'",
    ]
    for pat in patterns:
        for m in re.finditer(pat, log_text, flags=re.IGNORECASE):
            missing.add(m.group(1))
    return list(missing)


def _parse_forward_declaration_files(log_text: str, repo_root: str) -> List[str]:
    """
    Extract file paths from 'Reference before declaration' errors.
    These files contain type definitions that need to be compiled first.

    Example error:
        %Error: file.sv:23:14: Reference to 'bp_params_e' before declaration
            file.sv:599:5: ... Location of original declaration

    Returns list of relative file paths that need to be added to compilation.
    """
    files = set()
    # Pattern: ... Location of original declaration
    # Followed by filename:line:col on next line
    pattern = r"Location of original declaration\s*\n\s*(\d+)\s*\|\s*"

    # Alternative pattern: look for lines with file paths after "Location of" messages
    # Format:     bp_common/src/include/file.svh:599:5: ... Location of original declaration
    decl_pattern = (
        r"^\s*([a-zA-Z0-9_/.\\-]+\.[sv]+h?):\d+:\d+:.*Location of original declaration"
    )

    for m in re.finditer(decl_pattern, log_text, flags=re.MULTILINE):
        file_path = m.group(1)
        # Normalize path relative to repo_root
        rel_path = _normalize_path(file_path, repo_root)
        files.add(rel_path)

    return list(files)


def _parse_missing_import_packages(log_text: str) -> List[str]:
    """Extract package names from 'Import package not found' errors."""
    missing = set()
    pattern = r"Import package not found: '([^']+)'"
    for m in re.finditer(pattern, log_text, flags=re.IGNORECASE):
        missing.add(m.group(1))
    return list(missing)


def _parse_missing_defines(log_text: str) -> List[str]:
    """
    Extract undefined macro/define names from Verilator errors.

    Example error:
        %Error: rtl/nox.sv:20:38: Define or directive not defined: '`M_HART_ID'

    Returns list of define names (without the backtick).
    """
    missing = set()
    # Pattern: Define or directive not defined: '`NAME'
    pattern = r"Define or directive not defined:\s*'`([^']+)'"
    for m in re.finditer(pattern, log_text, flags=re.IGNORECASE):
        missing.add(m.group(1))
    return list(missing)


def _source_parameter_macro_default(
    repo_root: str, top_file: str, top_module: str, macro_name: str,
) -> str | None:
    """Find one literal top parameter default for an undefined same-name macro.

    This is a narrow source-backed recovery for RTL which passes a top
    parameter through a preprocessor macro.  Unknown and conflicting defaults
    remain unresolved, as do values outside a simple decimal integer form.
    """
    from processor_discover.sources.sv_parameters import extract_sv_parameters

    root = Path(repo_root).resolve()
    source = root / top_file
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 1024 * 1024:
        return None
    if not source.resolve().is_relative_to(root):
        return None
    declarations = extract_sv_parameters([top_file], repo_root=repo_root).declarations
    matches = [item for item in declarations
               if item.module_name == top_module and item.name == macro_name]
    if len(matches) != 1 or matches[0].disposition != "known":
        return None
    value = matches[0].default
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value) else None


def _find_header_with_define(
    repo_root: str, define_name: str, module_graph: Dict[str, Dict],
    preferred_file: str | None = None,
) -> List[str]:
    """
    Find header files (.vh, .svh) that define a specific macro.

    Searches through all header files in the repository to find files containing
    `define MACRO_NAME definitions.

    Args:
        repo_root: Root directory of the repository
        define_name: Name of the define to search for (without backtick)
        module_graph: Optional module graph with file information

    Returns:
        List of relative paths to header files that define this macro
    """
    candidates = []

    # Pattern to match: `define MACRO_NAME
    pattern = re.compile(
        rf"^\s*`define\s+{re.escape(define_name)}\b", re.IGNORECASE | re.MULTILINE
    )

    # Search through the repository for header files
    for root, dirs, files in os.walk(repo_root):
        # Skip common non-source directories
        dirs[:] = [
            d
            for d in dirs
            if d not in {".git", "obj_dir", "build", "sim_build", "__pycache__"}
        ]

        for file in files:
            if not (
                file.endswith((".h", ".H"))
                or file.endswith(".vh")
                or file.endswith(".svh")
                or file.endswith(".v")
                or file.endswith(".sv")
            ):
                continue

            full_path = os.path.join(root, file)
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                    if pattern.search(content):
                        # Convert to relative path
                        rel_path = os.path.relpath(full_path, repo_root)
                        candidates.append(rel_path)
                        print_yellow(
                            f"[INCREMENTAL] Found define '{define_name}' in: {rel_path}"
                        )
            except Exception:
                continue

    # A repository can contain testbench and alternate-variant definitions of
    # the same macro.  Choose only an unambiguous provider closest to the
    # selected top's directory; never concatenate conflicting configurations.
    if preferred_file and candidates:
        preferred_parts = Path(preferred_file).parts[:-1]

        def shared_directory_depth(path: str) -> int:
            depth = 0
            for left, right in zip(preferred_parts, Path(path).parts[:-1]):
                if left != right:
                    break
                depth += 1
            return depth

        best_depth = max(shared_directory_depth(path) for path in candidates)
        closest = sorted(path for path in candidates if shared_directory_depth(path) == best_depth)
        if len(closest) > 1:
            print_yellow(f"[INCREMENTAL] Ambiguous macro provider for '{define_name}': {closest}")
            return []
        return closest
    return sorted(candidates)


def _find_package_including_file(
    repo_root: str, include_file: str, module_graph: Dict[str, Dict]
) -> List[str]:
    """
    Find package (.sv) files that include a given .svh file.

    When a .svh file contains typedefs used before declaration, we need to compile
    the package file that includes it, not the .svh itself.

    Args:
        repo_root: Repository root
        include_file: Relative path to .svh file (e.g., "bp_common/src/include/bp_common_aviary_pkgdef.svh")
        module_graph: Module dependency graph

    Returns:
        List of package files (.sv) that include this file
    """
    package_files: List[str] = []
    include_basename = os.path.basename(include_file)

    # Always use filesystem fallback as it's more reliable than module_graph for this use case
    # Scan the repository filesystem for .sv files that include the .svh
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in {".git", "obj_dir", "build", "out"}]
        for fname in files:
            if not fname.lower().endswith(".sv"):
                continue
            full_path = os.path.join(root, fname)
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as fh:
                    content = fh.read(50000)
                    include_pattern = re.compile(
                        rf'`include\s+["\']([^"\']*{re.escape(include_basename)})["\']',
                        re.IGNORECASE,
                    )
                    if include_pattern.search(content) and re.search(
                        r"^\s*package\s+\w+\s*;", content, re.MULTILINE | re.IGNORECASE
                    ):
                        rel = _normalize_path(
                            os.path.relpath(full_path, repo_root), repo_root
                        )
                        package_files.append(rel)
            except Exception:
                continue

    return package_files


def _find_file_declaring_module(
    repo_root: str, module_name: str, module_graph: Dict[str, Dict]
) -> List[str]:
    """
    Find file(s) that declare a given module using the module graph.

    Args:
        repo_root: Repository root path
        module_name: Name of the module to find
        module_graph: Module dependency graph from config_generator_core

    Returns:
        List of relative paths to files declaring the module (may be empty or have multiple)
    """
    if not module_graph:
        # Fallback to file system search
        return _find_file_by_search(repo_root, module_name, "module")

    # Search in the module graph
    found_files = []
    for file_path, info in module_graph.items():
        if "modules" in info and module_name in info["modules"]:
            found_files.append(_normalize_path(file_path, repo_root))

    if found_files:
        return found_files

    # Module not in graph, try file search fallback
    return _find_file_by_search(repo_root, module_name, "module")


def _find_file_declaring_package(
    repo_root: str, package_name: str, module_graph: Dict[str, Dict]
) -> List[str]:
    """Find the file(s) that declare a given package. Returns list of file paths (can be multiple for versioned packages)."""
    if not module_graph:
        return _find_file_by_search(repo_root, package_name, "package")

    # Search in the module graph - collect ALL files that declare this package
    found_files = []
    for file_path, info in module_graph.items():
        if "packages" in info and package_name in info["packages"]:
            rel_path = _normalize_path(file_path, repo_root)
            found_files.append(rel_path)

    if found_files:
        return found_files

    # Package not in graph, try file search fallback
    return _find_file_by_search(repo_root, package_name, "package")


def _find_file_declaring_interface(
    repo_root: str, interface_name: str, module_graph: Dict[str, Dict]
) -> List[str]:
    """Find the file(s) that declare a given interface. Returns list of file paths."""
    if not module_graph:
        return _find_file_by_search(repo_root, interface_name, "interface")

    # Search in the module graph
    found_files = []
    for file_path, info in module_graph.items():
        if "interfaces" in info and interface_name in info["interfaces"]:
            found_files.append(_normalize_path(file_path, repo_root))

    if found_files:
        return found_files

    # Interface not in graph, try file search fallback
    return _find_file_by_search(repo_root, interface_name, "interface")


def _find_file_by_search(
    repo_root: str, symbol_name: str, symbol_type: str
) -> List[str]:
    """
    Fallback: search the repository for files declaring the given symbol.

    Args:
        repo_root: Repository root
        symbol_name: Name of the symbol (module/package/interface)
        symbol_type: Type of symbol ("module", "package", or "interface")

    Returns:
        List of relative paths to files (may be empty or have multiple matches)
    """
    # Build search patterns - for modules, also try interface since Verilator
    # sometimes reports missing interfaces as missing modules
    patterns = []
    if symbol_type == "module":
        # Try both module and interface patterns
        patterns.append(
            re.compile(
                rf"^\s*module\s+{re.escape(symbol_name)}\b",
                re.IGNORECASE | re.MULTILINE,
            )
        )
        patterns.append(
            re.compile(
                rf"^\s*interface\s+{re.escape(symbol_name)}\b",
                re.IGNORECASE | re.MULTILINE,
            )
        )
    else:
        # For package and interface, use exact type
        patterns.append(
            re.compile(
                rf"^\s*{symbol_type}\s+{re.escape(symbol_name)}\b",
                re.IGNORECASE | re.MULTILINE,
            )
        )

    found_files = []

    for root, dirs, files in os.walk(repo_root):
        # Skip common non-source directories
        dirs[:] = [d for d in dirs if d not in {".git", "obj_dir", "build", "out"}]

        for fname in files:
            if not fname.endswith((".sv", ".v", ".svh", ".vh")):
                continue

            full_path = os.path.join(root, fname)
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()  # Read entire file
                    # Check if any pattern matches
                    for pattern in patterns:
                        if pattern.search(content):
                            found_files.append(_normalize_path(full_path, repo_root))
                            break  # Found in this file, no need to check other patterns
            except Exception:
                continue

    return found_files


def _find_package_with_typedef(
    repo_root: str, typedef_name: str, module_graph: Dict[str, Dict]
) -> List[str]:
    """
    Find the package file(s) that contain a given typedef/struct.

    When Verilator reports "Can't find typedef/interface: 'TypeName'", the type might be
    defined inside a package. This function searches for files containing the typedef and
    determines which package declares it.

    Args:
        repo_root: Repository root
        typedef_name: Name of the typedef (e.g., 'BypassControll')
        module_graph: Module dependency graph

    Returns:
        List of file paths declaring the package containing this typedef
    """
    # Search for files containing this typedef
    # Pattern matches:
    # 1. } TypeName; (closing brace of struct/enum/union)
    # 2. typedef struct/enum/union ... TypeName;
    typedef_pattern = re.compile(
        rf"\}}\s*{re.escape(typedef_name)}\s*;"  # } TypeName;
        rf"|typedef\s+(?:struct|enum|union)\s+.*\s+{re.escape(typedef_name)}\s*;",  # typedef struct/enum/union ... TypeName;
        re.MULTILINE | re.IGNORECASE,
    )

    package_pattern = re.compile(r"^\s*package\s+(\w+)\s*;", re.MULTILINE)

    found_packages = set()
    files_searched = 0
    matches_found = 0

    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in {".git", "obj_dir", "build", "out"}]

        for fname in files:
            if not fname.endswith((".sv", ".svh")):
                continue

            files_searched += 1
            full_path = os.path.join(root, fname)
            try:
                with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()

                    # Check if this file contains the typedef
                    if typedef_pattern.search(content):
                        matches_found += 1
                        # Find which package this typedef is in
                        pkg_match = package_pattern.search(content)
                        if pkg_match:
                            package_name = pkg_match.group(1)
                            # Now find the file declaring this package
                            pkg_files = _find_file_declaring_package(
                                repo_root, package_name, module_graph
                            )
                            if pkg_files:
                                found_packages.update(pkg_files)
                            else:
                                print_yellow(
                                    f"[INCREMENTAL] Found typedef '{typedef_name}' in package '{package_name}', but package file not found"
                                )
                        else:
                            print_yellow(
                                f"[INCREMENTAL] Found typedef '{typedef_name}' in {os.path.relpath(full_path, repo_root)}, but no package declaration"
                            )
            except Exception as e:
                continue

    if not found_packages:
        print_yellow(
            f"[INCREMENTAL] Searched {files_searched} files ({matches_found} matches), typedef '{typedef_name}' package not found"
        )

    return list(found_packages)


def _find_global_typedef_source(repo_root: str, typedef_name: str, preferred_file: str) -> str | None:
    """Find one source in the selected tree declaring a compilation-unit type.

    A type in a package cannot satisfy an unqualified ``decoded_instr`` use;
    package-only matches therefore stay with package recovery instead.
    """
    if not re.fullmatch(r"[A-Za-z_]\w*", typedef_name):
        return None
    declaration = re.compile(
        rf"\btypedef\s+(?:struct|union|enum)\b[\s\S]*?\}}\s*{re.escape(typedef_name)}\s*;"
        rf"|\btypedef\b[^;{{}}]*\b{re.escape(typedef_name)}\s*;",
        re.MULTILINE,
    )
    preferred_parts = Path(preferred_file).parts[:-1]
    candidates: list[tuple[int, str]] = []
    root_path = Path(repo_root).resolve()
    for directory, dirs, files in os.walk(root_path):
        dirs[:] = sorted(
            d for d in dirs
            if d not in {".git", "obj_dir", "build", "out"}
            and not (Path(directory) / d).is_symlink()
        )
        for name in sorted(files):
            if not name.endswith((".sv", ".v")):
                continue
            source = Path(directory) / name
            if (source.is_symlink() or not source.resolve().is_relative_to(root_path)
                    or source.stat().st_size > 1024 * 1024):
                continue
            content = _mask_sv_comments_strings(source.read_text(encoding="utf-8", errors="ignore"))
            if re.search(r"^\s*package\s+[A-Za-z_]\w*\s*;", content, re.MULTILINE):
                continue
            if not declaration.search(content):
                continue
            relative = source.relative_to(root_path).as_posix()
            depth = 0
            for left, right in zip(preferred_parts, Path(relative).parts[:-1]):
                if left != right:
                    break
                depth += 1
            candidates.append((depth, relative))
    if not candidates:
        return None
    best_depth = max(depth for depth, _ in candidates)
    nearest = [path for depth, path in candidates if depth == best_depth]
    return nearest[0] if len(nearest) == 1 else None


def _find_include_file(
    repo_root: str, include_name: str, current_includes: Set[str]
) -> Optional[str]:
    """
    Find an include file by searching include directories.

    Returns the include directory containing the file (to be added to -I flags).
    """
    # First check existing include directories
    for inc_dir in current_includes:
        full_inc_dir = (
            os.path.join(repo_root, inc_dir) if not os.path.isabs(inc_dir) else inc_dir
        )
        potential_file = os.path.join(full_inc_dir, include_name)
        if os.path.exists(potential_file):
            return inc_dir

    # Search the entire repository
    for root, dirs, files in os.walk(repo_root):
        dirs[:] = [d for d in dirs if d not in {".git", "obj_dir", "build", "out"}]

        if include_name in files:
            rel_dir = _normalize_path(root, repo_root)
            return rel_dir

    return None


def _is_pkg_file(path: str) -> bool:
    """Heuristic: treat files that define packages as package files.
    Common convention is *_pkg.sv or *_pkg.svh. Many repos also use *_types.sv or *_config*.sv.
    Also catch paths with '/pkg/' in them.
    """
    p = path.lower()
    base = os.path.basename(p)
    return (
        base.endswith("_pkg.sv")
        or base.endswith("_pkg.svh")
        or base.endswith("_types.sv")
        or base.endswith("types.sv")
        or base.endswith("_types.svh")
        or base.endswith("types.svh")
        or base.endswith("_config.sv")
        or base.endswith("_config.svh")
        or "config_and_types" in base
        or "/pkg/" in p.replace("\\", "/")
    )


def _order_sv_files(
    files: List[str],
    repo_root: str | None = None,
    *,
    preserve_order: bool = False,
) -> List[str]:
    """Order SV files generically so that package providers compile before importers.

    When *preserve_order* is *True* the input order is returned verbatim
    (after deduplication), which is used when a manifest has already
    authored the correct compilation order.

    Generic algorithm (when *preserve_order* is *False*):
    - Detect which of the given files declare a SystemVerilog package.
    - Parse "import <pkg>::*;" and similar forms in all files to build a dependency graph
      between files via package usage.
    - Detect explicit ordering constraints via `ifdef/`ifndef with `error directives.
    - Topologically sort files so that package definitions appear before files that import them.
    - Fall back to a heuristic (package-like files first) when content can't be read.
    """

    if preserve_order:
        # Deduplicate while preserving first-occurrence order.
        seen: set[str] = set()
        ordered: List[str] = []
        for f in files:
            if f not in seen:
                seen.add(f)
                ordered.append(f)
        return ordered

    if not repo_root:
        # Fallback: simple, generic package-first ordering without hard-coded names
        indexed = list(enumerate(files))
        indexed.sort(key=lambda t: (0 if _is_pkg_file(t[1]) else 1, t[0]))
        return [f for _i, f in indexed]

    # Build mapping: package name -> file declaring it (within the provided file set)
    pkg_decl_re = re.compile(r"^\s*package\s+(\w+)\s*;", re.IGNORECASE | re.MULTILINE)
    import_re = re.compile(
        r"^\s*import\s+([a-zA-Z_]\w*)\s*::\s*\*\s*;", re.IGNORECASE | re.MULTILINE
    )
    # Also catch inline/import lists: import a::*, b::*;
    import_list_re = re.compile(r"^\s*import\s+([^;]+);", re.IGNORECASE | re.MULTILINE)
    # Detect namespace references like package_name::type_name
    namespace_ref_re = re.compile(r"\b([a-zA-Z_]\w+)::[a-zA-Z_]\w+", re.MULTILINE)
    # Detect explicit ordering constraints: `ifdef DEFINE + `error means this file must come before files defining DEFINE
    ifdef_error_re = re.compile(
        r"^\s*`ifdef\s+(\w+)\s*\n\s*`error", re.IGNORECASE | re.MULTILINE
    )
    # Detect define declarations
    define_re = re.compile(r"^\s*`define\s+(\w+)", re.IGNORECASE | re.MULTILINE)
    # Detect typedef declarations (enum, struct, union) - these need to be compiled before use
    typedef_re = re.compile(
        r"^\s*}\s*(\w+)\s*;", re.IGNORECASE | re.MULTILINE
    )  # } type_name;
    # Detect parameter type usage: parameter TYPE_NAME param_name = ...
    param_type_re = re.compile(
        r"^\s*#?\s*\(\s*parameter\s+([a-zA-Z_]\w+)\s+", re.IGNORECASE | re.MULTILINE
    )

    file_to_imports: Dict[str, Set[str]] = {f: set() for f in files}
    pkg_to_file: Dict[str, str] = {}
    # Map: define name -> file that defines it
    define_to_file: Dict[str, str] = {}
    # Map: file -> set of defines it requires to NOT be defined yet (must come before definer)
    file_to_forbidden_defines: Dict[str, Set[str]] = {f: set() for f in files}
    # Map: typedef name -> file that defines it
    typedef_to_file: Dict[str, str] = {}
    # Map: file -> set of typedefs it uses as parameter types
    file_to_param_types: Dict[str, Set[str]] = {f: set() for f in files}

    def _read(rel_path: str) -> str:
        p = os.path.join(repo_root, rel_path)
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as fh:
                return fh.read()
        except Exception:
            return ""

    # Track any files that declare a package (provider files)
    provider_files: Set[str] = set()

    for f in files:
        text = _read(f)
        if not text:
            continue
        # Package declarations in this file
        for m in pkg_decl_re.finditer(text):
            pkg = m.group(1)
            # only first package per file is considered for mapping
            if pkg and pkg not in pkg_to_file:
                pkg_to_file[pkg] = f
                provider_files.add(f)
                break
        # Define declarations in this file
        for m in define_re.finditer(text):
            define = m.group(1)
            if define and define not in define_to_file:
                define_to_file[define] = f
        # Typedef declarations in this file (enum, struct, union)
        for m in typedef_re.finditer(text):
            typedef = m.group(1)
            if typedef and typedef not in typedef_to_file:
                typedef_to_file[typedef] = f
        # Explicit ordering constraints: ifdef + error means must come before definer
        for m in ifdef_error_re.finditer(text):
            define = m.group(1)
            if define:
                file_to_forbidden_defines[f].add(define)
        # Parameter type usage: #(parameter TYPE_NAME param_name = ...)
        for m in param_type_re.finditer(text):
            param_type = m.group(1)
            # Filter out built-in types and common parameter patterns
            if param_type not in [
                "int",
                "integer",
                "logic",
                "bit",
                "reg",
                "wire",
                "real",
                "string",
                "signed",
                "unsigned",
            ]:
                file_to_param_types[f].add(param_type)
    # Collect imports per file
    for f in files:
        text = _read(f)
        if not text:
            continue
        # Fast path for common form
        for m in import_re.finditer(text):
            file_to_imports[f].add(m.group(1))
        # Handle list imports (import a::*, b::c, d::*;)
        for m in import_list_re.finditer(text):
            part = m.group(1)
            # Split by comma and extract package names before '::'
            for seg in part.split(","):
                seg = seg.strip()
                if "::" in seg:
                    pkg = seg.split("::", 1)[0].strip()
                    if re.match(r"^[a-zA-Z_]\w*$", pkg):
                        file_to_imports[f].add(pkg)
        # Detect namespace references (package_name::identifier)
        # This catches cases where packages are used without explicit import
        for m in namespace_ref_re.finditer(text):
            pkg = m.group(1)
            # Only consider it if the package exists in our file set
            # and it's not a common false positive (like $unit::, etc.)
            if (
                pkg not in ["$unit", "std", "this", "super", "local"]
                and pkg in pkg_to_file
            ):
                file_to_imports[f].add(pkg)

    # Build graph: edge from provider file -> importer file
    nodes = list(files)
    index_map = {f: i for i, f in enumerate(nodes)}  # for stable tie-breaks
    adj: Dict[str, Set[str]] = {f: set() for f in nodes}
    indeg: Dict[str, int] = {f: 0 for f in nodes}

    # Add edges for package imports
    for f, imports in file_to_imports.items():
        for pkg in imports:
            provider = pkg_to_file.get(pkg)
            if provider and provider != f:
                if f not in adj[provider]:
                    adj[provider].add(f)
                    indeg[f] += 1

    # Add edges for explicit ordering constraints (ifdef + error)
    # If file A checks ifdef DEFINE and errors, and file B defines DEFINE,
    # then A must come before B: add edge A -> B
    for f, forbidden in file_to_forbidden_defines.items():
        for define in forbidden:
            definer = define_to_file.get(define)
            if definer and definer != f:
                if definer not in adj[f]:
                    adj[f].add(definer)
                    indeg[definer] += 1

    # Add edges for typedef dependencies
    # If file A uses a typedef as a parameter type, and file B defines that typedef,
    # then B must come before A: add edge B -> A
    for f, param_types in file_to_param_types.items():
        for typedef in param_types:
            definer = typedef_to_file.get(typedef)
            if definer and definer != f:
                if f not in adj[definer]:
                    adj[definer].add(f)
                    indeg[f] += 1

    # Kahn's algorithm for topo sort, preserving original order among equals
    zero_indeg = sorted([n for n in nodes if indeg[n] == 0], key=lambda x: index_map[x])
    ordered: List[str] = []
    while zero_indeg:
        n = zero_indeg.pop(0)
        ordered.append(n)
        for m in sorted(adj[n], key=lambda x: index_map[x]):
            indeg[m] -= 1
            if indeg[m] == 0:
                zero_indeg.append(m)
                zero_indeg.sort(key=lambda x: index_map[x])

    if len(ordered) != len(nodes):
        # Cycle or unreadable content; append remaining by original order to avoid loss
        remaining = [n for n in nodes if n not in ordered]
        remaining.sort(key=lambda x: index_map[x])
        ordered.extend(remaining)

    # As a final gentle nudge, ensure actual package-declaring files (by content)
    # appear as early as possible without violating the topo order: stable partition.
    # If we failed to read contents (empty provider set), fallback to filename heuristics.
    config_headers = [f for f in ordered if str(f).lower().endswith(".h")]
    ordered = [f for f in ordered if f not in config_headers]
    if not provider_files:
        pkg_like = [f for f in ordered if _is_pkg_file(f)]
        non_pkg = [f for f in ordered if not _is_pkg_file(f)]
        return config_headers + pkg_like + non_pkg
    else:
        pkg_like = [f for f in ordered if f in provider_files]
        non_pkg = [f for f in ordered if f not in provider_files]
        return config_headers + pkg_like + non_pkg


def _mask_sv_comments_strings(source: str) -> str:
    """Keep only HDL tokens when inferring language from source text."""
    ignored = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"')
    return ignored.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), source)


def _has_sv_keyword_as_identifier(repo_root: str, files: List[str]) -> bool:
    """
    Check if files use SystemVerilog keywords as identifiers (like block labels, variable names, etc.).
    Common problematic keywords: type, dist, randomize, constraint, etc.
    """
    import re

    # SystemVerilog keywords that might be used as identifiers in Verilog code
    # Note: 'bit' and 'logic' are removed since they're fundamental SV types and often used correctly
    # Note: 'with' is removed since it matches comments too often
    sv_keywords = [
        "type",
        "dist",
        "randomize",
        "constraint",
        "covergroup",
        "coverpoint",
        "bins",
        "illegal_bins",
        "ignore_bins",
        "cross",
        "matches",
        "inside",
        "tagged",
        "priority",
        "unique",
    ]

    # Pattern to detect keyword used as identifier (e.g., "begin:dist", "wire dist", "reg [7:0] bit", "reg[7:0] type", etc.)
    identifier_patterns = [
        re.compile(
            r"\bbegin\s*:\s*(" + "|".join(sv_keywords) + r")\b", re.I
        ),  # begin:keyword
        re.compile(
            r"\b(wire|reg|logic|input|output|inout)\s*(\[[^\]]+\])?\s+("
            + "|".join(sv_keywords)
            + r")\b",
            re.I,
        ),  # wire keyword or reg[N:0] keyword
        re.compile(
            r"\bparameter\s+(" + "|".join(sv_keywords) + r")\s*=", re.I
        ),  # parameter keyword =
    ]

    print_blue(
        f"[KEYWORD CHECK] Checking {len(files)} files for SV keywords as identifiers"
    )
    for file_rel in files:
        file_path = (
            os.path.join(repo_root, file_rel)
            if not os.path.isabs(file_rel)
            else file_rel
        )
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = _mask_sv_comments_strings(f.read())

                for pattern in identifier_patterns:
                    match = pattern.search(content)
                    if match:
                        print_yellow(
                            f"[KEYWORD CHECK] FOUND SV keyword in {file_rel}: {match.group(0)}"
                        )
                        return True
        except Exception:
            continue

    return False


def _detect_language_for_files(
    repo_root: str,
    files: List[str],
    module_graph: Dict[str, Dict] = None,
    include_dirs: Set[str] = None,
) -> str:
    """
    Detect the appropriate language version for the given files.
    This checks for SystemVerilog features (logic, interface, always_ff, etc.) in the actual files.
    Also checks for SystemVerilog keywords used as identifiers, which requires Verilog mode.

    Order matters: Check for SV features FIRST, then check for keyword conflicts.
    This way, files with legitimate SV features get SV mode even if they use keywords as identifiers.

    If module_graph is provided, also checks all dependency files (recursively).
    If include_dirs is provided, also checks all .v/.sv files in those directories.
    """
    import re

    # Collect all files to check: direct files + dependencies from module graph + files in include dirs
    files_to_check = set(files)

    if module_graph:
        # For each file in our compilation list, add all its dependencies
        def collect_dependencies(file_path: str, visited: Set[str]):
            if file_path in visited:
                return
            visited.add(file_path)

            if file_path in module_graph:
                info = module_graph[file_path]
                # Add files from dependencies (modules, includes, etc.)
                for dep_file in info.get("files", []):
                    if dep_file not in visited:
                        files_to_check.add(dep_file)
                        collect_dependencies(dep_file, visited)

        visited = set()
        for file_path in files:
            collect_dependencies(file_path, visited)

    # Add all .v/.sv files from include directories
    if include_dirs:
        for inc_dir in include_dirs:
            full_inc_dir = (
                os.path.join(repo_root, inc_dir)
                if not os.path.isabs(inc_dir)
                else inc_dir
            )
            if os.path.isdir(full_inc_dir):
                try:
                    for file in os.listdir(full_inc_dir):
                        if file.endswith((".v", ".sv", ".svh")):
                            # Use relative path from repo_root
                            rel_path = (
                                os.path.join(inc_dir, file)
                                if not os.path.isabs(inc_dir)
                                else os.path.join(full_inc_dir, file)
                            )
                            files_to_check.add(rel_path)
                except Exception:
                    pass

    # Also scan all .v/.sv files in the same directories as files we're compiling
    # This catches cases where files in the same directory might use SV keywords but aren't in the initial list
    scanned_dirs = set()
    initial_file_count = len(files_to_check)
    for file_rel in list(files_to_check):
        file_dir = os.path.dirname(file_rel)
        if file_dir and file_dir not in scanned_dirs:
            scanned_dirs.add(file_dir)
            full_dir = (
                os.path.join(repo_root, file_dir)
                if not os.path.isabs(file_dir)
                else file_dir
            )
            if os.path.isdir(full_dir):
                try:
                    dir_files = []
                    for file in os.listdir(full_dir):
                        if file.endswith((".v", ".sv", ".svh")):
                            rel_path = (
                                os.path.join(file_dir, file) if file_dir else file
                            )
                            if rel_path not in files_to_check:
                                dir_files.append(file)
                            files_to_check.add(rel_path)
                    if dir_files:
                        print_blue(f"[LANG DETECT]   Dir {file_dir}: added {dir_files}")
                except Exception:
                    pass

    # FIRST: Check for keyword conflicts (highest priority)
    # Plain Verilog code using SV keywords as identifiers must use Verilog mode
    # These constructs are unambiguously SystemVerilog even when stored in
    # legacy .v files. Detect them before the keyword-as-identifier check,
    # which can otherwise force a valid source into Verilog-2005 mode.
    sva_pattern = re.compile(
        r"\b(?:assert|assume|cover|restrict)\s+property\b"
        r"|\b(?:property|sequence)\s+[A-Za-z_]"
        r"|\$fatal\s*\("
        r"|\bfor\s*\([^;\n]*;[^;\n]*;[^)\n]*(?:\+\+|--)[^)\n]*\)"
        r"|(?<![\w$])\d+\s*'\s*\(",
        re.I,
    )
    for file_rel in files_to_check:
        file_path = file_rel if os.path.isabs(file_rel) else os.path.join(repo_root, file_rel)
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as source:
                if sva_pattern.search(_mask_sv_comments_strings(source.read())):
                    print_blue(f"[LANG DETECT] SystemVerilog syntax found in {file_rel}; using SystemVerilog")
                    return "1800-2023"
        except OSError:
            continue

    # Explicit SystemVerilog extensions take precedence over the heuristic
    # keyword-conflict detector. Otherwise legitimate declarations such as
    # `logic signed` can be mistaken for Verilog identifiers and force an
    # invalid downgrade to 1364 mode.
    if any(str(path).lower().endswith((".sv", ".svh")) for path in files_to_check):
        return "1800-2023"

    has_keyword_conflict = _has_sv_keyword_as_identifier(
        repo_root, list(files_to_check)
    )
    if has_keyword_conflict:
        return "1364-2005"

    # SECOND: Check for SystemVerilog features
    # If no keyword conflicts but has SV features, use SystemVerilog mode
    has_sv_features = False
    has_logic_keyword = False
    has_interface = False
    has_always_ff = False

    print_blue(
        f"[LANG DETECT] No keyword conflicts, checking {len(files_to_check)} files for SV features..."
    )

    # Patterns for SystemVerilog features
    sv_patterns = {
        "logic": re.compile(r"\blogic\b", re.I),
        "interface": re.compile(r"\binterface\b|\bmodport\b", re.I),
        "always_ff": re.compile(
            r"\balways_ff\b|\balways_comb\b|\balways_latch\b", re.I
        ),
        "class": re.compile(r"\bclass\b", re.I),
        "typedef_struct": re.compile(r"\btypedef\s+(enum|struct|union)", re.I),
    }

    for file_rel in files_to_check:
        file_path = (
            os.path.join(repo_root, file_rel)
            if not os.path.isabs(file_rel)
            else file_rel
        )
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = _mask_sv_comments_strings(f.read())

                # Check for SystemVerilog features
                if sv_patterns["logic"].search(content):
                    has_logic_keyword = True
                    has_sv_features = True
                if sv_patterns["interface"].search(content):
                    has_interface = True
                    has_sv_features = True
                if sv_patterns["always_ff"].search(content):
                    has_always_ff = True
                    has_sv_features = True
                if sv_patterns["class"].search(content):
                    has_sv_features = True
                if sv_patterns["typedef_struct"].search(content):
                    has_sv_features = True

        except Exception as e:
            continue

    # If we found SV features, use SystemVerilog mode
    if has_sv_features:
        return "1800-2023"

    print_blue(f"[LANG DETECT] No SV features found either")
    # Check file extensions
    has_sv_ext = any(f.endswith((".sv", ".svh")) for f in files_to_check)
    if has_sv_ext:
        return "1800-2023"

    return "1364-2005"  # Default to Verilog-2005


def _build_verilator_cmd(
    repo_root: str,
    files: List[str],
    include_dirs: Iterable[str],
    top_module: str,
    language_version: str = "1800-2023",
    extra_flags: List[str] = None,
    module_graph: Dict[str, Dict] = None,
    *,
    preserve_order: bool = False,
    legacy_global_defines: bool = True,
    language_override: str | None = None,
) -> List[str]:
    """Build the Verilator command line.

    When *preserve_order* is *True* the file order from the caller is
    retained (after filtering and deduplication) instead of being
    topologically re-ordered.  Include directories are also emitted
    in the caller's order rather than sorted.
    """
    timing_mode = "--timing" if "--timing" in (extra_flags or []) else "--no-timing"
    cmd = [
        "verilator",
        "--lint-only",
        "-Wall",
        "-Wno-fatal",
        timing_mode,
        "-Wno-PROCASSWIRE",
        "--relative-includes",
    ]
    if legacy_global_defines:
        cmd.extend(("-DEN_EXCEPT", "-DEN_RVZICSR"))

    # Dynamically detect language for current file set AND their dependencies from module graph
    # Also check files in include directories
    detected_lang = language_override or _detect_language_for_files(
        repo_root, files, module_graph, include_dirs
    )

    # Always set the language version
    cmd.extend(["--language", detected_lang])

    # Additionally, if SystemVerilog features detected, add --sv flag
    if detected_lang.startswith("1800"):
        cmd.append("--sv")

    # Top module
    if top_module:
        cmd.extend(["--top-module", top_module])

    # Include directories
    if preserve_order or isinstance(include_dirs, list):
        for inc_dir in include_dirs:
            cmd.append(f"-I{inc_dir}")
    else:
        for inc_dir in sorted(include_dirs):
            cmd.append(f"-I{inc_dir}")

    # Extra flags
    if extra_flags:
        cmd.extend(flag for flag in extra_flags if flag not in {"--timing", "--no-timing"})

    # A selected HDL configuration header is a positional Verilator input:
    # its macros must be defined before the RTL that consumes them.  Merely
    # adding its directory to -I does not define those macros.
    compilable_files = list(files)

    # Use topological sorting to ensure packages come before importers,
    # unless the manifest has already authored the correct order.
    ordered_files = _order_sv_files(compilable_files, repo_root, preserve_order=preserve_order)
    cmd.extend(ordered_files)

    return cmd


def _run_dependency_probe(
    cmd: List[str], repo_root: str, timeout: float,
    context: Optional[RunContext], invocations: Optional[List["CandidateInvocationRecord"]],
    source_files: List[str],
) -> Tuple[int, str]:
    """Run a dependency probe within the same budget and evidence stream."""
    effective_timeout = context.command_timeout(timeout) if context else timeout
    if effective_timeout <= 0:
        return 1, "[TIMEOUT] Run deadline exhausted"
    rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations,
                      source_files=source_files)
    if context and invocations:
        context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout)
    return rc, output


def _try_package_candidates(
    pkg_name: str,
    pkg_files: List[str],
    current_files: List[str],
    current_includes: Set[str],
    repo_root: str,
    top_module: str,
    language_version: str,
    extra_flags: List[str],
    timeout: int,
    context: Optional[RunContext] = None,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
) -> Optional[str]:
    """
    Try multiple package file candidates and select the best one based on scoring.

    Returns: The best package file path, or None if no candidate resolves the package.
    """
    if len(pkg_files) == 1:
        return pkg_files[0]

    print_yellow(
        f"[INCREMENTAL] Found {len(pkg_files)} candidates for package '{pkg_name}', trying each..."
    )

    best_candidate = None
    best_score = None

    for idx, pkg_file in enumerate(pkg_files):
        if pkg_file in current_files:
            print_yellow(
                f"[INCREMENTAL]   Candidate {idx+1}/{len(pkg_files)}: {pkg_file} (already in file list)"
            )
            return pkg_file

        # Try this candidate
        print_yellow(
            f"[INCREMENTAL]   Trying candidate {idx+1}/{len(pkg_files)}: {pkg_file}"
        )
        test_files = current_files + [pkg_file]
        test_includes = current_includes.copy()

        # Add its directory as include
        pkg_dir = os.path.dirname(pkg_file)
        if pkg_dir:
            test_includes.add(pkg_dir)

        # Test compile with this candidate
        test_cmd = _build_verilator_cmd(
            repo_root,
            test_files,
            test_includes,
            top_module,
            language_version,
            extra_flags,
            legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
        )
        test_rc, test_output = _run_dependency_probe(
            test_cmd, repo_root, timeout, context, invocations, test_files)
        if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
            return None

        # Check if this candidate resolved the package error
        package_not_found = (
            f"Cannot find file containing package: '{pkg_name}'" in test_output
            or f"Can't find package '{pkg_name}'" in test_output
        )

        if not package_not_found:
            # Count errors that indicate wrong package version (can't be auto-resolved)
            undefined_vars = test_output.count("Can't find definition of variable:")
            unexpected_identifiers = test_output.count(
                "syntax error, unexpected IDENTIFIER"
            )

            # Parse remaining dependencies (just for reporting, not scoring)
            remaining_modules = _parse_missing_modules(test_output)
            remaining_packages = _parse_missing_packages(test_output)
            remaining_other = len(_parse_missing_includes(test_output)) + len(
                _parse_missing_interfaces(test_output)
            )

            # Score: (compiles, fewer undefined vars, fewer unexpected identifiers)
            # Don't penalize missing modules/packages - those can be resolved in next iterations
            candidate_score = (
                test_rc == 0,  # True > False, so compiling is best
                -undefined_vars,  # Penalize undefined variables (missing constants)
                -unexpected_identifiers,  # Penalize unexpected identifiers (missing typedefs)
            )

            if test_rc == 0:
                # Perfect - compiles successfully
                print_green(
                    f"[INCREMENTAL]   ✓ Candidate {idx+1} works perfectly for '{pkg_name}' (compiles)"
                )
                return pkg_file
            else:
                # Package found but has errors - score it
                deps_msg = f"undef={undefined_vars}, unexpected={unexpected_identifiers}, modules={len(remaining_modules)}, packages={len(remaining_packages)}, other={remaining_other}"
                # Use different symbols based on error severity
                if undefined_vars > 10 or unexpected_identifiers > 5:
                    symbol = "⚠"  # High error count - likely wrong version
                elif undefined_vars > 0 or unexpected_identifiers > 0:
                    symbol = "~"  # Some errors - might be version mismatch
                else:
                    symbol = "✓"  # No version errors - likely good
                print_yellow(
                    f"[INCREMENTAL]   {symbol} Candidate {idx+1} resolves '{pkg_name}' but has errors: {deps_msg}"
                )
                if best_score is None or candidate_score > best_score:
                    best_candidate = pkg_file
                    best_score = candidate_score
        else:
            print_yellow(
                f"[INCREMENTAL]   ✗ Candidate {idx+1} didn't resolve '{pkg_name}'"
            )

    # Report which candidate was selected
    if best_candidate:
        best_idx = pkg_files.index(best_candidate) + 1
        print_green(
            f"[INCREMENTAL] → Selected candidate {best_idx}/{len(pkg_files)} for '{pkg_name}': {os.path.basename(best_candidate)}"
        )

    return best_candidate


def _try_module_candidates(
    mod_name: str,
    mod_files: List[str],
    current_files: List[str],
    current_includes: Set[str],
    repo_root: str,
    top_module: str,
    language_version: str,
    extra_flags: List[str],
    timeout: int,
    module_graph: Dict,
    context: Optional[RunContext] = None,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
) -> Tuple[Optional[str], List[str]]:
    """
    Try multiple module file candidates with dependency resolution mini-loop.

    Returns: (best_module_file, dependencies_to_add) or (None, []) if no candidate works.
    """
    if len(mod_files) == 1:
        return mod_files[0], []

    print_yellow(
        f"[INCREMENTAL] Found {len(mod_files)} candidates for module '{mod_name}', trying each..."
    )

    best_candidate = None
    best_candidate_deps = []

    for idx, mod_file in enumerate(mod_files):
        if mod_file in current_files:
            print_yellow(
                f"[INCREMENTAL]   Candidate {idx+1}/{len(mod_files)}: {mod_file} (already in file list)"
            )
            return mod_file, []

        # Try this candidate with dependency resolution
        print_yellow(
            f"[INCREMENTAL]   Trying candidate {idx+1}/{len(mod_files)}: {mod_file}"
        )
        test_files = current_files + [mod_file]
        test_includes = current_includes.copy()
        candidate_added_deps = []

        # Add its directory as include
        mod_dir = os.path.dirname(mod_file)
        if mod_dir:
            test_includes.add(mod_dir)

        # Mini-loop: Try to resolve packages/includes for this candidate
        max_mini_iterations = 3
        for mini_iter in range(max_mini_iterations):
            test_cmd = _build_verilator_cmd(
                repo_root,
                test_files,
                test_includes,
                top_module,
                language_version,
                extra_flags,
                module_graph,
                legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
            )
            test_rc, test_output = _run_dependency_probe(
                test_cmd, repo_root, timeout, context, invocations, test_files)
            if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
                return None, []

            # Check if the ORIGINAL module reference error is resolved
            module_not_found = (
                f"Cannot find file containing module: '{mod_name}'" in test_output
                or f"Can't resolve module reference to '{mod_name}'" in test_output
                or f"Can't resolve module reference: '{mod_name}'" in test_output
            )

            if module_not_found:
                # Original error still present - this candidate doesn't provide the module
                print_yellow(
                    f"[INCREMENTAL]     Module '{mod_name}' not found in candidate {idx+1}"
                )
                break

            # CRITICAL: Module reference is resolved! Even if there are other errors,
            # this candidate successfully provides the module we're looking for.
            # Check what kind of remaining errors we have:
            missing_pkgs_local = _parse_missing_packages(test_output)
            missing_incs_local = _parse_missing_includes(test_output)
            undefined_vars = test_output.count("Can't find definition of variable:")
            missing_typedefs = test_output.count("Can't find typedef/interface:")

            # If no dependency errors remain, this candidate is perfect
            if (
                not missing_pkgs_local
                and not missing_incs_local
                and undefined_vars == 0
                and missing_typedefs == 0
            ):
                if test_rc == 0:
                    print_green(
                        f"[INCREMENTAL]   ✓ Candidate {idx+1} works perfectly for '{mod_name}' (compiles)"
                    )
                    return mod_file, candidate_added_deps
                else:
                    # Module resolved, no dependency errors, but has other errors (e.g., PINNOTFOUND)
                    print_green(
                        f"[INCREMENTAL]   ✓ Candidate {idx+1} resolves '{mod_name}' (module found, other errors present)"
                    )
                    if best_candidate is None:
                        best_candidate = mod_file
                        best_candidate_deps = candidate_added_deps
                    break

            # Module is resolved but has dependency errors - try to fix them in mini-loop
            if mini_iter == 0:
                deps_msg = f"packages={len(missing_pkgs_local)}, includes={len(missing_incs_local)}, undef_vars={undefined_vars}, typedefs={missing_typedefs}"
                print_yellow(
                    f"[INCREMENTAL]     Mini-loop iter {mini_iter+1}: Candidate {idx+1} resolves module but has deps: {deps_msg}"
                )

            # Try to resolve missing packages/includes
            resolved_something = False

            for pkg_name in missing_pkgs_local:
                pkg_files = _find_file_declaring_package(
                    repo_root, pkg_name, module_graph
                )
                if pkg_files:
                    # Just add the first one (or we could do sub-iteration here too)
                    pkg_file = pkg_files[0]
                    if pkg_file not in test_files:
                        test_files.append(pkg_file)
                        candidate_added_deps.append(pkg_file)
                        resolved_something = True
                        print_yellow(
                            f"[INCREMENTAL]     Mini-loop: Added package {pkg_file} for '{pkg_name}'"
                        )

            for inc_name in missing_incs_local:
                inc_dir = _find_include_file(repo_root, inc_name, test_includes)
                if inc_dir and inc_dir not in test_includes:
                    test_includes.add(inc_dir)
                    resolved_something = True
                    print_yellow(
                        f"[INCREMENTAL]     Mini-loop: Added include {inc_dir} for '{inc_name}'"
                    )

            if not resolved_something:
                # Can't resolve any more dependencies
                if undefined_vars > 0 or missing_typedefs > 0:
                    print_yellow(
                        f"[INCREMENTAL]     Candidate {idx+1} has version incompatibility (undef_vars={undefined_vars}, missing_typedefs={missing_typedefs})"
                    )
                else:
                    print_yellow(
                        f"[INCREMENTAL]     Candidate {idx+1} has unresolvable dependencies"
                    )

                # IMPORTANT: Even if we couldn't resolve all dependencies, if the ORIGINAL
                # module reference error is gone AND there are no PINNOTFOUND errors,
                # this candidate is still valid!
                # Re-check one more time if the module is resolved
                test_cmd = _build_verilator_cmd(
                    repo_root,
                    test_files,
                    test_includes,
                    top_module,
                    language_version,
                    extra_flags,
                    module_graph,
                    legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
                )
                test_rc, test_output = _run_dependency_probe(
                    test_cmd, repo_root, timeout, context, invocations, test_files)
                if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
                    return None, []
                module_still_missing = (
                    f"Can't resolve module reference to '{mod_name}'" in test_output
                    or f"Can't resolve module reference: '{mod_name}'" in test_output
                    or f"Cannot find file containing module: '{mod_name}'"
                    in test_output
                )

                # Check for PINNOTFOUND errors - these indicate wrong module version/interface
                pin_errors = test_output.count("PINNOTFOUND")

                if not module_still_missing and pin_errors == 0:
                    # Module IS resolved without pin errors - good candidate!
                    print_green(
                        f"[INCREMENTAL]   ✓ Candidate {idx+1} resolves '{mod_name}' (module found, some dependencies unresolved)"
                    )
                    if best_candidate is None:
                        best_candidate = mod_file
                        best_candidate_deps = candidate_added_deps
                elif not module_still_missing and pin_errors > 0:
                    # Module found but has pin errors - wrong version
                    print_yellow(
                        f"[INCREMENTAL]     Candidate {idx+1} resolves '{mod_name}' but has {pin_errors} pin errors (likely wrong version)"
                    )

                break  # Exit mini-loop, try next candidate if needed

        # After mini-loop, check if this candidate succeeded
        if best_candidate == mod_file:
            break  # Found a good candidate, stop trying others

    return best_candidate, best_candidate_deps


def _classify_verilator_category(message: str, repo_root: Optional[str] = None) -> str:
    """Map a Verilator error message to a diagnostic category.

    Recognises severity-code prefixes such as ``%Error-MODMISSING:``
    before falling back to substring matching on the message body.
    """
    # 1. Try the %-prefixed severity code first
    code_m = re.search(r"%Error-(\w+):", message)
    if code_m:
        code = code_m.group(1).upper()
        if code in ("MODMISSING", "MODMISS", "PORT"):
            return "missing_module"
        if code in ("PKGMISSING", "PKGMISS"):
            return "missing_package"
        if code in ("INCMISSING", "INCMISS"):
            return "missing_include"
        if code in ("SYNTAX", "EXPR"):
            return "syntax_error"
        if code in ("UNDEF",):
            return "source_ordering"
        if code in ("PARAMETER", "PARAM"):
            return "parameter_port_mismatch"
        if code in ("PORTMISMATCH",):
            return "parameter_port_mismatch"
        if code in ("UNSUPPORTED",):
            return "unsupported_language_construct"

    # 2. Boilerplate / summary lines are NOT structured diagnostics
    boilerplate = (
        "exiting due to",
        "error count",
        "warning count",
        "compile failed",
        "elaborate failed",
        "lint failed",
        "verilator C++ compiler",
        "verilated cpp",
    )
    if any(bp in message.lower() for bp in boilerplate):
        return "unknown"

    lower = message.lower()

    missing_module = "cannot find file containing module" in lower or "can't resolve module reference" in lower
    if missing_module and re.search(
        r"(?:module|reference)\s+['\"](?:intel|xilinx|altera|nvidia|quartus|vivado|ip_core|aldec)[\w./-]*['\"]",
        lower,
    ):
        return "vendor_ip_dependency"
    if missing_module:
        return "missing_module"
    if "package/class" in lower or "importing from missing package" in lower or "import package not found" in lower:
        return "missing_package"
    if "include file" in lower or "included files with errors" in lower:
        return "missing_include"
    if "define or directive not defined" in lower or "macro" in lower or "undefined" in lower:
        return "undefined_macro"
    if "syntax error" in lower or "unexpected" in lower or "conflict" in lower or "reserved keyword" in lower:
        return "syntax_error"

    # New categories checked before generic fallbacks
    # Source ordering: forward references / usage before definition
    if "reference to" in lower and ("before" in lower or "unresolved" in lower):
        return "source_ordering"
    if "can't resolve" in lower and "reference" in lower:
        # Distinguish from vendor IP
        if not re.search(r"(?:intel|xilinx|altera|amd|nvidia|quartus|vivado|ip_core|aldec)", lower):
            return "source_ordering"

    # Parameter / port mismatch — checked before generic missing_port
    if "parameter" in lower and ("mismatch" in lower or "not found" in lower or "can't resolve" in lower):
        return "parameter_port_mismatch"
    if "port" in lower and ("mismatch" in lower or "width" in lower or "direction" in lower):
        return "parameter_port_mismatch"

    # Generic port missing / forward declaration (less specific)
    if "port" in lower and "not found" in lower:
        return "missing_port"
    if "reference to" in lower and "before declaration" in lower:
        return "forward_declaration"

    # Unsupported language construct
    if "future validation" in lower or "future validation failure" in lower:
        return "unsupported_language_construct"
    if "unhandled" in lower and ("feature" in lower or "construct" in lower or "sv" in lower):
        return "unsupported_language_construct"
    if "sv_2012" in lower or "sv_2017" in lower or "sv_2005" in lower:
        return "unsupported_language_construct"

    return "unknown"


def _classify_verilator_recovery(category: str) -> str:
    """Map a Verilator category to a recovery class."""
    if category in ("missing_module", "missing_package"):
        return "auto_add_file"
    if category in ("source_ordering",):
        return "auto_add_file"
    if category == "missing_include":
        return "auto_add_include_dir"
    if category in ("undefined_macro",):
        return "auto_define"
    if category in ("syntax_error",):
        return "manual_edit"
    if category in ("parameter_port_mismatch",):
        return "manual_edit"
    if category in ("unsupported_language_construct",):
        return "manual_edit"
    if category in ("vendor_ip_dependency",):
        return "fallback"
    return "none"


def _normalize_verilator_path(file_path: str, repo_root: Optional[str] = None) -> str:
    """Convert a Verilator file path to repo-relative."""
    if not file_path or not repo_root:
        return file_path
    # Remove trailing colon/whitespace leftovers
    file_path = file_path.rstrip(":")
    # If already repo-relative, return as-is
    if os.path.isabs(file_path):
        try:
            rel = os.path.relpath(file_path, repo_root)
            if not rel.startswith(".."):
                return rel
        except ValueError:
            pass
    return file_path


def _parse_verilator_error_location(message: str, repo_root: Optional[str] = None):
    """Extract (file, line, col) from a Verilator %Error line.

    Handles both ``%Error: file.sv:23:14: msg`` and
    ``%Error-CODE: file.sv:23:14: msg`` forms.  Paths are
    normalised to repo-relative when *repo_root* is provided.

    Returns (file, line, col) where line/col are ints or None.
    """
    # Pattern: %Error[-CODE]: file.sv:23:14: error message
    m = re.search(r"%Error(?:-\w+)?:\s*(\S+):(\d+):(\d+):\s*", message)
    if m:
        file_path = _normalize_verilator_path(m.group(1), repo_root)
        return file_path, int(m.group(2)), int(m.group(3))
    # Pattern: file.sv:23:14: error message (without %Error prefix)
    m = re.search(r"(\S+\.[sv]+h?):(\d+):(\d+):\s*", message)
    if m:
        file_path = _normalize_verilator_path(m.group(1), repo_root)
        return file_path, int(m.group(2)), int(m.group(3))
    return None, None, None


def _resolve_path_safe(repo_root: str, rel_path: str) -> Optional[str]:
    """Resolve *rel_path* relative to *repo_root* and verify it stays inside root.

    Returns the canonical (real) path when it is a regular file inside the
    repository, or ``None`` when traversal is detected.
    """
    if rel_path is None:
        return None
    # Normalise backslashes (Verilator on Windows can emit them)
    rel_path = rel_path.replace("\\", "/")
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


def _extract_source_context(log_text: str, file: Optional[str], line: Optional[int], repo_root: Optional[str] = None) -> Optional[str]:
    """Extract a short source snippet around (file, line) from the log text.

    The log_text contains the full Verilator output which includes file
    content in some error messages (e.g. the line with `^` markers).
    """
    if file is None or line is None:
        return None
    # Security: ensure file path stays within repo_root before reading
    if repo_root:
        safe_path = _resolve_path_safe(repo_root, file.replace("\\", "/"))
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


def build_verilator_diagnostics(
    log_text: str,
    candidate_id: str,
    invocation_id: str,
    repo_root: Optional[str] = None,
) -> List["DiagnosticRecord"]:
    """Parse a Verilator log and return structured DiagnosticRecords.

    This function handles the full Verilator error output including:
    - %Error lines with file:line:col locations
    - Missing module/package/include messages
    - Undefined macro/define messages
    - Syntax errors and keyword conflicts
    - Tool failure indicators (process killed, OOM, etc.)

    Args:
        log_text: Full Verilator log output (stdout + stderr).
        candidate_id: The candidate_id for all produced diagnostics.
        invocation_id: The invocation_id that produced these diagnostics.
        repo_root: Repository root for source context extraction.

    Returns:
        List of DiagnosticRecord instances.
    """
    diagnostics: List["DiagnosticRecord"] = []
    seen: set = set()

    # Check for tool failure (process killed, OOM, missing executable, launch exception)
    # Only match tool-executable lookup failures, not module/file references
    lower_log = log_text.lower()
    if any(kw in lower_log for kw in ["killed", "out of memory", "oom", "permission denied"]) or "[exception]" in lower_log:
        # Single tool_failure diagnostic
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

    # Parse line-by-line for %Error and other Verilator error messages
    for line in log_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        explicit_severity = re.match(r"^%+(Error|Warning)(?:-[A-Za-z0-9_]+)?\s*:", stripped)
        severity = explicit_severity.group(1).lower() if explicit_severity else "unknown"

        # Match %Error lines (including %Error-CODE: variants)
        if explicit_severity:
            if "Location of original declaration" in stripped:
                continue  # Skip location reference lines

            category = _classify_verilator_category(stripped, repo_root)
            if severity == "warning" and category == "unknown" and "error" not in stripped.lower():
                continue
            # Skip boilerplate / summary lines, but retain unknown tool errors.
            if category == "unknown":
                if any(token in stripped.lower() for token in (
                    "exiting due to", "error count", "warning count",
                    "compile failed", "elaborate failed", "lint failed",
                )):
                    continue

            recovery = _classify_verilator_recovery(category)
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            source_ctx = _extract_source_context(log_text, file, line_num, repo_root)

            key = (file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category=category,
                    severity=severity,
                    raw_message=stripped,
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class=recovery,
                ))

            continue  # Prevent falling through to specific pattern blocks

        # Match "Cannot find file containing module" messages
        mod_match = re.search(
            r"(Cannot find file containing module|Can't resolve module reference):\s*['\"]([^'\"]+)['\"]",
            stripped,
        )
        if mod_match:
            module_name = mod_match.group(2)
            key = ("missing_module", module_name, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="missing_module",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="auto_add_file",
                ))
            continue

        # Match package/class not found
        pkg_match = re.search(
            r"(Package/class|Importing from missing package|Import package not found):\s*['\"]([^'\"]+)['\"]",
            stripped,
        )
        if pkg_match:
            pkg_name = pkg_match.group(2)
            key = ("missing_package", pkg_name, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="missing_package",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="auto_add_file",
                ))
            continue

        # Match include file not found
        inc_match = re.search(
            r"(Include file|Cannot open include file)\s*['\"]([^'\"]+)['\"]",
            stripped,
        )
        if inc_match:
            inc_name = inc_match.group(2)
            key = ("missing_include", inc_name, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="missing_include",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="auto_add_include_dir",
                ))
            continue

        # Match undefined macro/define
        define_match = re.search(
            r"Define or directive not defined:\s*['\`]`([^'\`]+)",
            stripped,
        )
        if define_match:
            def_name = define_match.group(1)
            key = ("undefined_macro", def_name, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="undefined_macro",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="auto_define",
                ))
            continue

        # Match syntax errors / keyword conflicts (non-%Error lines)
        if "syntax error" in stripped.lower() or ("unexpected" in stripped.lower() and "expecting" in stripped.lower()):
            cat = _classify_verilator_category(stripped, repo_root)
            if cat == "unknown":
                cat = "syntax_error"
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            source_ctx = _extract_source_context(log_text, file, line_num, repo_root)

            key = ("syntax_error", file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category=cat,
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class="manual_edit",
                ))
            continue

        # Match source ordering / forward-reference errors
        if ("reference to" in stripped.lower() and ("before" in stripped.lower() or "unresolved" in stripped.lower())):
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            source_ctx = _extract_source_context(log_text, file, line_num, repo_root)
            key = ("source_ordering", file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="source_ordering",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class="auto_add_file",
                ))
            continue

        # Match parameter / port mismatch errors
        if ("parameter" in stripped.lower() and ("mismatch" in stripped.lower() or "not found" in stripped.lower() or "can't resolve" in stripped.lower())) or \
           ("port" in stripped.lower() and ("mismatch" in stripped.lower() or "width" in stripped.lower() or "direction" in stripped.lower())):
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            source_ctx = _extract_source_context(log_text, file, line_num, repo_root)
            key = ("parameter_port_mismatch", file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="parameter_port_mismatch",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class="manual_edit",
                ))
            continue

        # Match unsupported language construct / future validation failures
        if ("future validation" in stripped.lower() or ("unhandled" in stripped.lower() and ("feature" in stripped.lower() or "construct" in stripped.lower() or "sv" in stripped.lower())) or ("sv_2012" in stripped.lower() or "sv_2017" in stripped.lower() or "sv_2005" in stripped.lower())):
            cat = _classify_verilator_category(stripped, repo_root)
            if cat == "unknown":
                cat = "unsupported_language_construct"
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            source_ctx = _extract_source_context(log_text, file, line_num, repo_root)
            key = ("unsupported_language_construct", file, line_num, col_num, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category=cat,
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    file=file,
                    line=line_num,
                    column=col_num,
                    source_context=source_ctx,
                    recovery_class="manual_edit",
                ))
            continue

        # Match vendor IP dependency errors — require specific vendor names
        vendor_m = re.search(
            r"(?:file|module|reference|instance)\s+(?:contains|for|in)?\s*['\"]?(\S*(?:intel|xilinx|altera|nvidia|quartus|vivado|ip_core)\S*)['\"]?",
            stripped.lower(),
        )
        if vendor_m and any(token in stripped.lower() for token in ("not found", "missing", "cannot find", "can't resolve", "no declaration", "undefined")):
            vendor_name = vendor_m.group(1)
            key = ("vendor_ip_dependency", vendor_name, None, None, stripped)
            if key not in seen:
                seen.add(key)
                diagnostics.append(DiagnosticRecord(
                    category="vendor_ip_dependency",
                    raw_message=stripped,
                    severity="unknown",
                    candidate_id=candidate_id,
                    invocation_id=invocation_id,
                    recovery_class="fallback",
                ))
            continue

        # Preserve unrecognised error lines even when another line in this
        # invocation was classified successfully.
        lower = stripped.lower()
        if "error" in lower and not any(token in lower for token in (
            "exiting due to", "error count", "compile failed",
            "elaborate failed", "lint failed", "lint errors found",
        )):
            file, line_num, col_num = _parse_verilator_error_location(stripped, repo_root)
            diagnostics.append(DiagnosticRecord(
                category="unknown", raw_message=stripped, severity="unknown",
                candidate_id=candidate_id, invocation_id=invocation_id,
                file=file, line=line_num, column=col_num,
                source_context=_extract_source_context(log_text, file, line_num, repo_root),
                recovery_class="none",
            ))

    return diagnostics


def _selected_sources_have_literal_delay(repo_root: str, files: Iterable[str]) -> bool:
    """Detect explicit HDL delays in selected files without reading outside root.

    Comments and quoted strings are masked; parameter overrides beginning
    with ``#(`` do not count as delay evidence.  Unreadable or large sources
    remain unknown and leave the caller's timing mode unchanged.
    """
    from processor_discover.sources.sv_parameters import _mask

    root = Path(repo_root).resolve()
    for name in files:
        source = root / name
        if (source.is_symlink() or not source.is_file()
                or not source.resolve().is_relative_to(root)
                or source.stat().st_size > 1024 * 1024):
            continue
        try:
            code = _mask(source.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        if re.search(r"#\s*(?:\d|\.\d)", code):
            return True
    return False


def compile_incremental(
    repo_root: str,
    top_module: str,
    top_module_file: str,
    module_graph: Dict[str, Dict],
    language_version: str = "1800-2023",
    extra_flags: List[str] = None,
    max_iterations: int = 20,
    timeout: int = 300,
    context: RunContext | None = None,
    invocations: Optional[List["CandidateInvocationRecord"]] = None,
) -> Tuple[int, str, List[str], List[str], List[str]]:
    """
    Incrementally build the file list by starting with the top module
    and adding dependencies as Verilator reports them.

    Args:
        repo_root: Repository root directory
        top_module: Name of the top module
        top_module_file: Relative path to the file containing the top module
        module_graph: Module dependency graph from config_generator_core
        language_version: Verilog/SystemVerilog version
        extra_flags: Additional Verilator flags
        max_iterations: Maximum number of iterations to try
        timeout: Timeout for each Verilator run

    Returns:
        (return_code, log, final_files, final_include_dirs, exact_command)
        The exact_command is the final Verilator command line that was
        executed (for recording in CandidateResult.compile_command).
    """
    if context is not None and context.cache.get("dependency_manifest"):
        max_iterations = context.maximize_attempts or max_iterations

    # Convert repo_root to absolute path for consistent path operations
    repo_root = os.path.abspath(repo_root)

    print_green(
        f"[INCREMENTAL] Starting incremental compilation for top module: {top_module}"
    )
    print_green(f"[INCREMENTAL] Top module file: {top_module_file}")
    print_yellow(f"[INCREMENTAL] Repo root (absolute): {repo_root}")

    # -----------------------------------------------------------------------
    # When a trustworthy manifest has been selected, start from the
    # authored source list instead of only the top module file.
    # -----------------------------------------------------------------------
    manifest_selection = context.cache.get("manifest_selection") if context else None
    source_plan = context.cache.get("source_plan") if context else None
    use_manifest_order = (
        context is not None
        and context.dependency_target is not None
        and manifest_selection is not None
        and manifest_selection.get("status") == "supported"
        and source_plan is not None
    )

    # current_includes tracks include directories.  When manifest order is
    # active we use an ordered list (preserving manifest order); otherwise
    # we use a plain set (existing heuristic behaviour).
    current_includes: List[str] = []
    _include_seen: Set[str] = set()

    def _add_include(d: str) -> None:
        if d and d not in _include_seen:
            _include_seen.add(d)
            current_includes.append(d)

    if use_manifest_order:
        effective_files = list(source_plan.get("effective_files", []))
        manifest_include_dirs = list(source_plan.get("ordered_include_dirs", []))
        # Start with the manifest-authored source list (deduplicated, first-occurrence)
        seen_files: set[str] = set()
        current_files: List[str] = []
        for f in effective_files:
            if f not in seen_files:
                seen_files.add(f)
                current_files.append(f)
        # Include dirs from manifest as ordered prefix
        for d in manifest_include_dirs:
            _add_include(d)
        print_green(
            f"[MANIFEST] Using manifest-ordered source list: {len(current_files)} files, "
            f"{len(manifest_include_dirs)} include dirs"
        )
    else:
        # Start with just the top module file
        current_files = [top_module_file]

        # Local includes must resolve inside the selected source variant first.
        # A repository may contain sibling implementations with identical
        # include names (for example, a pipeline and a single-cycle core).
        _add_include(os.path.dirname(top_module_file))

        if context is not None:
            for include_dir in context.include_dirs:
                include_path = str(include_dir)
                if not os.path.isabs(include_path):
                    include_path = os.path.join(repo_root, include_path)
                include_path = os.path.abspath(include_path)
                try:
                    relative_include = os.path.relpath(include_path, repo_root)
                except ValueError:
                    continue
                if not relative_include.startswith(".."):
                    _add_include(relative_include)

    # Add the directory containing the top module as an include directory
    top_dir = os.path.dirname(top_module_file)
    _add_include(top_dir)

    # Scan for .h files in the module graph and add their directories as includes
    # .h files are typically config headers that should be accessible via `include directives
    for file_path, info in module_graph.items():
        if file_path.endswith(".h"):
            h_dir = os.path.dirname(file_path)
            _add_include(h_dir)
            if h_dir:
                print_yellow(
                    f"[INCREMENTAL] Auto-adding .h file directory to includes: {h_dir}"
                )

    # Track what we've already tried to add to avoid infinite loops
    attempted_modules: Set[str] = set()
    attempted_packages: Set[str] = set()
    attempted_interfaces: Set[str] = set()
    attempted_includes: Set[str] = set()

    # Track error counts to detect progress even when no files are added
    prev_error_count = float("inf")

    last_log = ""
    diagnostic_language_override: str | None = None

    # The ordinary bound remains seven in the CLI. If the last allowed step
    # discovers another repository package, a deep import chain may still be
    # making deterministic progress. Allow that one candidate to continue up
    # to the existing twenty-step runner bound, under the same run deadline.
    iteration_limit = max_iterations
    package_chain_limit = max(max_iterations, 20)
    for iteration in range(package_chain_limit):
        if iteration >= iteration_limit:
            break
        print_yellow(
            f"[INCREMENTAL] Iteration {iteration + 1}/{iteration_limit} | files={len(current_files)} includes={len(current_includes)}"
        )

        # Order files before compilation to ensure packages come before importers,
        # unless a manifest has already authored the correct order.
        current_files = _order_sv_files(current_files, repo_root, preserve_order=use_manifest_order)

        # --no-timing suppresses literal # delays, including delayed flop
        # assignments.  Use --timing only when a selected source demonstrates
        # the construct; preserve an explicit caller timing choice.
        if ("--timing" not in (extra_flags or [])
                and "--no-timing" not in (extra_flags or [])
                and _selected_sources_have_literal_delay(repo_root, current_files)):
            if extra_flags is None:
                extra_flags = []
            extra_flags.append("--timing")
            print_yellow("[INCREMENTAL] Selected RTL has a literal delay; using --timing")

        # Build and run Verilator command
        cmd = _build_verilator_cmd(
            repo_root,
            current_files,
            current_includes,
            top_module,
            language_version,
            extra_flags,
            module_graph,
            preserve_order=use_manifest_order,
            legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
            language_override=diagnostic_language_override,
        )
        last_cmd = cmd

        print_blue(f"[INCREMENTAL] Files: {', '.join(current_files)}")

        effective_timeout = context.command_timeout(timeout) if context else timeout
        if effective_timeout <= 0:
            return 1, "[TIMEOUT] Run deadline exhausted", current_files, list(current_includes), invocations[-1].argv if invocations else []
        rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations, source_files=current_files)
        last_log = output
        if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
            return rc, output, current_files, list(current_includes), last_cmd

        # Check for SystemVerilog keyword conflicts on first iteration
        # If detected and we're using SystemVerilog mode, retry with plain Verilog
        if iteration == 0 and (rc != 0 or "%Error:" in output):
            if _detect_systemverilog_keyword_conflict(output):
                # Check if we're using SystemVerilog mode
                if "--sv" in cmd or "--language 1800" in " ".join(cmd):
                    print_yellow(
                        "[INCREMENTAL] SystemVerilog keyword conflict detected, retrying with Verilog mode"
                    )
                    # Override language to Verilog 2005
                    language_version = "1364-2005"
                    # Rebuild command with Verilog mode
                    cmd = _build_verilator_cmd(
                        repo_root,
                        current_files,
                        current_includes,
                        top_module,
                        language_version,
                        extra_flags,
                        module_graph,
                        preserve_order=use_manifest_order,
                        legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
                    )
                    last_cmd = cmd
                    print_blue(f"[INCREMENTAL] Retrying with Verilog mode")
                    effective_timeout = context.command_timeout(timeout) if context else timeout
                    if effective_timeout <= 0:
                        return 1, "[TIMEOUT] Run deadline exhausted", current_files, list(current_includes), invocations[-1].argv if invocations else []
                    rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations, source_files=current_files)
                    last_log = output
                    if context and invocations and context.note_invocation(invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                        return rc, output, current_files, list(current_includes), last_cmd

        # A Verilog-only CONTASSREG error explicitly says the selected source
        # construct is legal in SystemVerilog. Retry the same inputs in SV
        # mode only when these are the sole reported errors; this preserves
        # every other diagnostic and records the actual language in argv.
        error_lines = [line for line in output.splitlines() if line.startswith("%Error")]
        if (not use_manifest_order and diagnostic_language_override is None
                and "--language" in cmd
                and cmd[cmd.index("--language") + 1].startswith("1364-")
                and any(line.startswith("%Error-CONTASSREG:")
                        and "legal in SV" in line for line in error_lines)
                and all(line.startswith("%Error-CONTASSREG:")
                        or line.startswith("%Error: Exiting due to ")
                        for line in error_lines)):
            diagnostic_language_override = "1800-2023"
            language_version = diagnostic_language_override
            cmd = _build_verilator_cmd(
                repo_root, current_files, current_includes, top_module,
                language_version, extra_flags, module_graph,
                preserve_order=use_manifest_order,
                legacy_global_defines=not context or context.cache.get("define_mode") != "strict",
                language_override=diagnostic_language_override,
            )
            last_cmd = cmd
            effective_timeout = context.command_timeout(timeout) if context else timeout
            if effective_timeout <= 0:
                return 1, "[TIMEOUT] Run deadline exhausted", current_files, list(current_includes), last_cmd
            rc, output = _run(cmd, repo_root, effective_timeout, invocations=invocations, source_files=current_files)
            last_log = output
            if context and invocations and context.note_invocation(
                    invocations[-1], run_budget_limited=context.deadline is not None and effective_timeout < timeout):
                return rc, output, current_files, list(current_includes), last_cmd

        # Check if compilation is actually successful (rc==0 AND no errors in output)
        # Note: -Wno-fatal can make Verilator return 0 even with errors
        has_errors = "%Error:" in output or "error:" in output.lower()

        if rc == 0 and not has_errors:
            # Print the effective language version for config_generator to parse
            mode_name = "sv" if language_version.startswith("1800") else "verilog"
            print(f"[LANG-EFFECTIVE] {language_version} mode={mode_name}")
            print_green(
                f"[INCREMENTAL] ✓ Compilation successful after {iteration + 1} iterations!"
            )
            print_green(f"[INCREMENTAL] Final file count: {len(current_files)}")
            print_green(f"[INCREMENTAL] Final include dirs: {len(current_includes)}")
            # Order files topologically before returning (packages before importers),
            # unless a manifest has already authored the correct order.
            ordered_files = _order_sv_files(current_files, repo_root, preserve_order=use_manifest_order)
            return 0, output, ordered_files, list(current_includes), last_cmd

        # Verilator exposes ASSIGNIN as a suppressible lint diagnostic.  Some
        # otherwise compilable RTL assigns a port declared as input.  Retry
        # only when this is the *sole* remaining error, record the explicit
        # waiver in the final argv/config, and leave every other error fatal.
        error_lines = [line for line in output.splitlines() if line.startswith("%Error")]
        if (not use_manifest_order and error_lines
                and all(line.startswith("%Error-ASSIGNIN:")
                        or line.startswith("%Error: Exiting due to ")
                        for line in error_lines)
                and any(line.startswith("%Error-ASSIGNIN:") for line in error_lines)
                and "-Wno-ASSIGNIN" not in (extra_flags or [])):
            if extra_flags is None:
                extra_flags = []
            extra_flags.append("-Wno-ASSIGNIN")
            print_yellow("[INCREMENTAL] Retrying sole ASSIGNIN diagnostic with explicit -Wno-ASSIGNIN")
            continue

        # The explicit target's authored closure is complete. A failed lint is
        # evidence against that target; adding unrelated repository files would
        # silently change the requested build context.
        if use_manifest_order:
            return (1 if has_errors and rc == 0 else rc), output, current_files, list(current_includes), last_cmd

        # Parse errors to find missing dependencies
        missing_modules = _parse_missing_modules(output)
        missing_packages = _parse_missing_packages(output)
        missing_includes = _parse_missing_includes(output)
        missing_interfaces = _parse_missing_interfaces(output)
        forward_decl_files = _parse_forward_declaration_files(output, repo_root)
        missing_import_packages = _parse_missing_import_packages(output)
        missing_defines = _parse_missing_defines(output)
        included_files_with_errors = _parse_included_files_with_errors(
            output, repo_root
        )
        autoloaded_unit_imports = _autoloaded_unit_import_sources(
            output, repo_root, current_files
        )

        # Also detect packages referenced with :: syntax (e.g., pkg_name::constant)
        package_scope_refs = _parse_package_scope_references(output)
        for pkg_ref in package_scope_refs:
            if pkg_ref not in missing_import_packages:
                missing_import_packages.append(pkg_ref)

        print_yellow(
            f"[INCREMENTAL] Missing: modules={len(missing_modules)} packages={len(missing_packages)} includes={len(missing_includes)} interfaces={len(missing_interfaces)} forward_decls={len(forward_decl_files)} import_pkgs={len(missing_import_packages)} defines={len(missing_defines)} included_files={len(included_files_with_errors)} autoloaded_unit_imports={len(autoloaded_unit_imports)}"
        )

        # Track if we made any progress this iteration
        added_something = False

        for source in autoloaded_unit_imports:
            if source not in current_files:
                current_files.append(source)
                added_something = True
                print_green(f"[INCREMENTAL] + Adding autoloaded unit-import source: {source}")

        # IMPORTANT: Process dependencies in order of specificity:
        # 0. Forward declaration files (files with type definitions that must come first)
        # 1. Import packages (package files that are imported)
        # 2. Packages (define types and constants needed by everything else)
        # 3. Includes (header files)
        # 4. Interfaces (interface definitions)
        # 5. Modules last (can now pick correct version based on packages)

        # Add files that contain forward declarations (type definitions used before declaration)
        for fwd_file in forward_decl_files:
            # If it's a .svh include file, find the package that includes it
            if fwd_file.endswith(".svh") or fwd_file.endswith(".vh"):
                pkg_files = _find_package_including_file(
                    repo_root, fwd_file, module_graph
                )
                for pkg_file in pkg_files:
                    if pkg_file not in current_files:
                        print_green(
                            f"[INCREMENTAL] + Adding package file: {pkg_file} (includes '{os.path.basename(fwd_file)}' with type definitions)"
                        )
                        current_files.append(pkg_file)
                        added_something = True
                        pkg_dir = os.path.dirname(pkg_file)
                        if pkg_dir:
                            _add_include(pkg_dir)
                if not pkg_files:
                    print_yellow(
                        f"[INCREMENTAL] ! Could not find package including {fwd_file}"
                    )
            # If it's a .sv file, add it directly
            elif fwd_file.endswith(".sv") and fwd_file not in current_files:
                print_green(
                    f"[INCREMENTAL] + Adding forward declaration file: {fwd_file} (contains type definitions)"
                )
                current_files.append(fwd_file)
                added_something = True
                # Add its directory as include
                fwd_dir = os.path.dirname(fwd_file)
                if fwd_dir:
                    _add_include(fwd_dir)

        # Add files that have typedef/package errors when included (typically interfaces)
        # These need to be compiled as standalone files before the files that include them
        for inc_file in included_files_with_errors:
            if inc_file not in current_files:
                print_green(
                    f"[INCREMENTAL] + Adding included file as standalone: {inc_file} (has typedef/package errors when included)"
                )
                current_files.append(inc_file)
                added_something = True
                # Add its directory as include
                inc_dir = os.path.dirname(inc_file)
                if inc_dir:
                    _add_include(inc_dir)

        # Add files for missing import packages (explicit import statements)
        for pkg_name in missing_import_packages:
            if pkg_name in attempted_packages:
                continue

            attempted_packages.add(pkg_name)
            pkg_files = _find_file_declaring_package(repo_root, pkg_name, module_graph)

            if pkg_files:
                # Convert to list if single file
                if not isinstance(pkg_files, list):
                    pkg_files = [pkg_files]

                # If multiple candidates, test them to find the best one
                if len(pkg_files) > 1:
                    best_candidate = _try_package_candidates(
                        pkg_name,
                        pkg_files,
                        current_files,
                        set(current_includes),
                        repo_root,
                        top_module,
                        language_version,
                        extra_flags,
                        timeout,
                        context,
                        invocations,
                    )
                    if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
                        return 1, "[TIMEOUT] Run deadline exhausted" if context.stop_reason == "run_timeout" else invocations[-1].raw_log, current_files, list(current_includes), invocations[-1].argv
                    if best_candidate and best_candidate not in current_files:
                        print_green(
                            f"[INCREMENTAL] + Adding import package file: {best_candidate} (provides '{pkg_name}')"
                        )
                        current_files.append(best_candidate)
                        added_something = True
                        pkg_dir = os.path.dirname(best_candidate)
                        if pkg_dir:
                            _add_include(pkg_dir)
                else:
                    # Single candidate, add directly
                    pkg_file = pkg_files[0]
                    if pkg_file not in current_files:
                        print_green(
                            f"[INCREMENTAL] + Adding import package file: {pkg_file} (provides '{pkg_name}')"
                        )
                        current_files.append(pkg_file)
                        added_something = True
                        pkg_dir = os.path.dirname(pkg_file)
                        if pkg_dir:
                            _add_include(pkg_dir)
            else:
                print_red(
                    f"[INCREMENTAL] ✗ Cannot find file for import package: {pkg_name}"
                )

        # A unique macro-bearing header adjacent to the selected top is its
        # local configuration context.  Add it only after an actual undefined
        # macro is observed, before looking for more distant providers.
        if missing_defines:
            top_header_dir = Path(repo_root) / os.path.dirname(top_module_file)
            local_headers = []
            for candidate in sorted(top_header_dir.glob("*.h")):
                if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size > 1024 * 1024:
                    continue
                if re.search(r"^\s*`define\s+\w+", candidate.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE):
                    local_headers.append(candidate.relative_to(repo_root).as_posix())
            if len(local_headers) == 1 and local_headers[0] not in current_files:
                current_files.insert(0, local_headers[0])
                added_something = True

        # Add header files for missing defines
        for define_name in missing_defines:
            if (
                define_name in attempted_packages
            ):  # Reuse attempted set to avoid duplicates
                continue

            attempted_packages.add(define_name)
            header_files = _find_header_with_define(
                repo_root, define_name, module_graph, preferred_file=top_module_file
            )

            if header_files:
                for header_file in header_files:
                    if header_file not in current_files:
                        print_green(
                            f"[INCREMENTAL] + Adding header file: {header_file} (defines '`{define_name}')"
                        )
                        header_prefix = sum(
                            1 for path in current_files
                            if path.lower().endswith((".h", ".vh", ".svh"))
                        )
                        current_files.insert(header_prefix, header_file)
                        added_something = True
                        # Add the directory containing the header to includes
                        header_dir = os.path.dirname(header_file)

                        # If the file is in a subdirectory of 'include', 'inc', or 'includes', use the parent include dir
                        # Example: .bender/.../include/common_cells/file.svh -> use .bender/.../include/
                        parts = header_dir.split(os.sep)
                        if "include" in parts or "inc" in parts or "includes" in parts:
                            # Find the last occurrence of include/inc/includes
                            for i in range(len(parts) - 1, -1, -1):
                                if parts[i] in ["include", "inc", "includes"]:
                                    header_dir = os.sep.join(parts[: i + 1])
                                    break

                        if header_dir:
                            _add_include(header_dir)
                            print_green(
                                f"[INCREMENTAL] + Adding include dir: {header_dir} (for define '`{define_name}')"
                            )
            else:
                # A same-name, literal parameter default in this exact top
                # file can supply a missing preprocessor value.  The normal
                # strict define mode still requires explicit caller evidence.
                value = (None if context and context.cache.get("define_mode") == "strict"
                         else _source_parameter_macro_default(
                             repo_root, top_module_file, top_module, define_name))
                if value is not None:
                    if extra_flags is None:
                        extra_flags = []
                    token = f"-D{define_name}={value}"
                    if token not in extra_flags:
                        extra_flags.append(token)
                        added_something = True
                        print_green(f"[INCREMENTAL] + Source-backed macro default: {token}")
                else:
                    print_yellow(
                        f"[INCREMENTAL] ! Cannot find header or literal top parameter for: `{define_name}"
                    )

        # Add files for missing packages
        # Strategy: First add all unique packages (single file), then test duplicates with better context
        unique_packages = {}  # pkg_name -> file
        duplicate_packages = {}  # pkg_name -> [files]

        for pkg_name in missing_packages:
            if pkg_name in attempted_packages:
                continue

            attempted_packages.add(pkg_name)
            global_typedef = _find_global_typedef_source(
                repo_root, pkg_name, top_module_file
            )
            if global_typedef:
                if global_typedef not in current_files:
                    current_files.insert(0, global_typedef)
                    added_something = True
                continue
            pkg_files = _find_file_declaring_package(repo_root, pkg_name, module_graph)

            # If not found as a package declaration, it might be a typedef inside a package
            if not pkg_files:
                print_yellow(
                    f"[INCREMENTAL] '{pkg_name}' not found as package, searching for typedef..."
                )
                pkg_files = _find_package_with_typedef(
                    repo_root, pkg_name, module_graph
                )

            if not pkg_files:
                print_red(
                    f"[INCREMENTAL] ✗ Cannot find file for package/typedef: {pkg_name}"
                )
                continue

            if len(pkg_files) == 1:
                unique_packages[pkg_name] = pkg_files[0]
            else:
                duplicate_packages[pkg_name] = pkg_files

        # First pass: Add all unique packages (no ambiguity)
        for pkg_name, pkg_file in unique_packages.items():
            if pkg_file not in current_files:
                print_green(
                    f"[INCREMENTAL] + Adding package file: {pkg_file} (provides '{pkg_name}')"
                )
                current_files.append(pkg_file)
                pkg_dir = os.path.dirname(pkg_file)
                if pkg_dir:
                    _add_include(pkg_dir)
                added_something = True

        # Second pass: Test duplicate packages with all unique packages already in place
        for pkg_name, pkg_files in duplicate_packages.items():
            # Try candidates and get the best one
            best_candidate = _try_package_candidates(
                pkg_name,
                pkg_files,
                current_files,
                set(current_includes),
                repo_root,
                top_module,
                language_version,
                extra_flags,
                timeout,
                context,
                invocations,
            )
            if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
                return 1, "[TIMEOUT] Run deadline exhausted" if context.stop_reason == "run_timeout" else invocations[-1].raw_log, current_files, list(current_includes), invocations[-1].argv

            # Use the best candidate
            if best_candidate and best_candidate not in current_files:
                current_files.append(best_candidate)
                pkg_dir = os.path.dirname(best_candidate)
                if pkg_dir:
                    _add_include(pkg_dir)
                print_green(
                    f"[INCREMENTAL] + Adding package file: {best_candidate} (provides '{pkg_name}')"
                )
                added_something = True
            elif not best_candidate and pkg_files:
                # No candidate worked, just add the first one as fallback
                fallback = pkg_files[0]
                if fallback not in current_files:
                    print_yellow(
                        f"[INCREMENTAL] + Adding package file (fallback): {fallback} (provides '{pkg_name}')"
                    )
                    current_files.append(fallback)
                    pkg_dir = os.path.dirname(fallback)
                    if pkg_dir:
                        _add_include(pkg_dir)
                    added_something = True

        # Add files for missing interfaces
        for if_name in missing_interfaces:
            if if_name in attempted_interfaces:
                continue

            attempted_interfaces.add(if_name)
            if_files = _find_file_declaring_interface(repo_root, if_name, module_graph)

            # Handle both single file and list of files
            if isinstance(if_files, str):
                if_files = [if_files] if if_files else []

            if if_files:
                # Try all candidate files for this interface
                added_for_this_interface = False
                for if_file in if_files:
                    if if_file not in current_files:
                        if not added_for_this_interface:
                            if len(if_files) > 1:
                                print_green(
                                    f"[INCREMENTAL] + Adding {len(if_files)} candidate files for interface '{if_name}': {', '.join(if_files)}"
                                )
                            else:
                                print_green(
                                    f"[INCREMENTAL] + Adding interface file: {if_file} (provides '{if_name}')"
                                )
                            added_for_this_interface = True

                        current_files.append(if_file)
                        added_something = True

                        # Also add its directory as an include dir
                        if_dir = os.path.dirname(if_file)
                        if if_dir:
                            _add_include(if_dir)
            else:
                print_red(f"[INCREMENTAL] ✗ Cannot find file for interface: {if_name}")

        # Add include directories for missing includes
        for inc_name in missing_includes:
            if inc_name in attempted_includes:
                continue

            attempted_includes.add(inc_name)
            inc_dir = _find_include_file(repo_root, inc_name, set(current_includes))

            if inc_dir and inc_dir not in _include_seen:
                print_green(
                    f"[INCREMENTAL] + Adding include dir: {inc_dir} (provides '{inc_name}')"
                )
                _add_include(inc_dir)
                added_something = True
            else:
                if not inc_dir:
                    print_red(f"[INCREMENTAL] ✗ Cannot find include file: {inc_name}")

        # Process modules with dependency resolution (LAST - after packages are resolved)
        for mod_name in missing_modules:
            if mod_name in attempted_modules:
                continue

            attempted_modules.add(mod_name)
            mod_files = _find_file_declaring_module(repo_root, mod_name, module_graph)

            if not mod_files:
                print_red(f"[INCREMENTAL] ✗ Cannot find file for module: {mod_name}")
                continue

            # When repositories contain parallel ModelSim/Vivado/generated
            # trees, prefer the declaration beside the selected top. Mixing
            # duplicate module variants commonly produces positional-port
            # mismatches even though either tree compiles on its own.
            if isinstance(mod_files, list) and current_files:
                top_parts = current_files[0].replace("\\", "/").split("/")
                mod_files.sort(
                    key=lambda path: -sum(
                        1
                        for left, right in zip(
                            top_parts, path.replace("\\", "/").split("/")
                        )
                        if left == right
                    )
                )

            # Try candidates and get the best one with its dependencies
            best_candidate, candidate_deps = _try_module_candidates(
                mod_name,
                mod_files,
                current_files,
                set(current_includes),
                repo_root,
                top_module,
                language_version,
                extra_flags,
                timeout,
                module_graph,
                context,
                invocations,
            )
            if context and context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}:
                return 1, "[TIMEOUT] Run deadline exhausted" if context.stop_reason == "run_timeout" else invocations[-1].raw_log, current_files, list(current_includes), invocations[-1].argv

            # Use the best candidate and its dependencies
            if best_candidate and best_candidate not in current_files:
                current_files.append(best_candidate)
                mod_dir = os.path.dirname(best_candidate)
                if mod_dir:
                    _add_include(mod_dir)
                print_green(
                    f"[INCREMENTAL] + Adding module file: {best_candidate} (provides '{mod_name}')"
                )

                # Add any dependencies we resolved for this candidate
                for dep_file in candidate_deps:
                    if dep_file not in current_files:
                        current_files.append(dep_file)
                        print_green(f"[INCREMENTAL] + Adding dependency: {dep_file}")

                added_something = True
            elif not best_candidate and mod_files:
                # None worked, use the first one as fallback
                fallback = mod_files[0]
                if fallback not in current_files:
                    current_files.append(fallback)
                    mod_dir = os.path.dirname(fallback)
                    if mod_dir:
                        _add_include(mod_dir)
                    print_yellow(
                        f"[INCREMENTAL] + Adding module file (fallback): {fallback} (provides '{mod_name}')"
                    )
                    added_something = True

        # Calculate current error count (total missing dependencies)
        current_error_count = (
            len(missing_modules)
            + len(missing_packages)
            + len(missing_includes)
            + len(missing_interfaces)
            + len(forward_decl_files)
            + len(missing_import_packages)
            + len(missing_defines)
            + len(included_files_with_errors)
            + len(autoloaded_unit_imports)
        )

        # Check if we're stuck (no files added AND error count didn't decrease)
        made_progress = added_something or (current_error_count < prev_error_count)

        if not made_progress:
            print_red(f"[INCREMENTAL] ✗ No progress made in iteration {iteration + 1}")
            print_red(f"[INCREMENTAL] Still have unresolved dependencies:")
            if missing_modules:
                print_red(f"  - Modules: {', '.join(missing_modules)}")
            if missing_packages:
                print_red(f"  - Packages: {', '.join(missing_packages)}")
            if missing_includes:
                print_red(f"  - Includes: {', '.join(missing_includes)}")
            if missing_interfaces:
                print_red(f"  - Interfaces: {', '.join(missing_interfaces)}")

            # If rc==0 but has errors, it means we can't auto-resolve (e.g., typos in code)
            if rc == 0 and has_errors:
                print_red(
                    f"[INCREMENTAL] ✗ Compilation has errors but dependencies seem resolved"
                )
                print_red(
                    f"[INCREMENTAL] This may indicate typos or other issues in the source code"
                )
                rc = 1  # Force failure
            break

        if (iteration + 1 == max_iterations and iteration_limit == max_iterations
                and context is not None and context.deadline is not None
                and max_iterations >= 7 and added_something
                and (missing_import_packages or missing_packages)
                and not use_manifest_order):
            iteration_limit = package_chain_limit
            print_blue(f"[INCREMENTAL] Continuing source-backed package recovery up to {iteration_limit} steps")

        # Update prev_error_count for next iteration
        prev_error_count = current_error_count

    print_red(
        f"[INCREMENTAL] ✗ Failed to achieve clean compilation after {iteration_limit} iterations"
    )
    # Order files topologically before returning (packages before importers),
    # unless a manifest has already authored the correct order.
    ordered_files = _order_sv_files(current_files, repo_root, preserve_order=use_manifest_order)
    return rc, last_log, ordered_files, list(current_includes), last_cmd
