"""Phase 6E — Conservative runner-side risk classifier for PATCH proposals.

This module implements a pure, deterministic risk classifier that receives:
  * an already schema-validated unified diff (``proposal_diff``)
  * the allowed paths set (``allowed_paths``)
  * a trusted revalidation report (``trusted_report``)

It never reads repository files, runs tools, or invent source semantics.
It only inspects the diff text and the trusted report metadata.

Classification rules
--------------------
1. **build-only** — every actual changed path is a recognised non-HDL build
   metadata path (Makefile, GNUmakefile, ``*.mk``, ``*.f``, ``*.flist``,
   ``*.core``, ``*.yml`` / ``*.yaml`` under a ``build/`` or ``tool/``
   directory) and no HDL / source / script path changed.  Documentation-only
   changes are *not* build-only.
2. **interface** — HDL declaration changes involving module / entity /
   interface / port / generic / parameter headers or directions.
3. **behavior** — HDL changed lines with assignments, procedural blocks,
   reset, tie-off, generate logic, or logic operators.
4. **unknown** — patch mixes interface and behavior, syntax / intent cannot
   be determined from bounded changed hunks, source include directive / path
   correction, scripts, symlinks, binary, unsupported extensions, or path
   ambiguities.

No regex-based positive ``build-only`` claim for RTL source files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Set

# ---------------------------------------------------------------------------
# Constants — Phase 6 patch limits (mirrors patch_workspace defaults)
# ---------------------------------------------------------------------------

_MAX_CHANGED_FILES = 32
_MAX_DIFF_BYTES = 262144  # 256 KiB

# ---------------------------------------------------------------------------
# Regex patterns for HDL keyword detection
# ---------------------------------------------------------------------------

# HDL source extensions (SystemVerilog, Verilog, VHDL)
_HDL_EXTENSIONS = frozenset({".sv", ".v", ".vh", ".svh", ".vhd", ".vhdl"})

# Script / binary / unsupported extensions
_SCRIPT_EXTENSIONS = frozenset({".py", ".sh", ".bash", ".tcl", ".csh", ".pl", ".rb", ".lua"})
_UNSUPPORTED_EXTENSIONS = frozenset({".bin", ".so", ".o", ".a", ".lib", ".elf", ".hex", ".mif", ".coe"})

# Build metadata file patterns
_BUILD_BASENAMES = frozenset({"Makefile", "GNUmakefile"})
_BUILD_EXTENSIONS = frozenset({".mk", ".f", ".flist", ".core"})
_BUILD_DIR_EXTENSIONS = frozenset({".yml", ".yaml"})

# HDL declaration keywords (module/entity/interface/port/generic/parameter)
_HDL_DECL_PATTERN = re.compile(
    r"\b(module|entity|interface|port|generic|parameter)\b", re.IGNORECASE
)

# HDL direction keywords (input/output/inout)
_HDL_DIRECTION_PATTERN = re.compile(
    r"\b(input|output|inout)\b", re.IGNORECASE
)

# HDL behavior keywords (assignments, procedural blocks, reset, tie-off,
# generate logic, logic operators)
_HDL_ASSIGN_PATTERN = re.compile(
    r"(?:"
    r"(?<=\s)=\s[a-zA-Z_]"  # blocking assignment (e.g. q = d), excludes numeric defaults
    r"|(?<=\s)\+=\s"        # blocking add-assign
    r"|(?<=\s)<=\s"         # non-blocking assignment
    r"|(?<=\s)\*=\s"        # multiply-assign
    r"|(?<=\s)/=\s"         # divide-assign
    r"|(?<=\s)%=\s"         # mod-assign
    r"|(?<=\s)&=\s"         # and-assign
    r"|(?<=\s)\|=\s"        # or-assign
    r"|(?<=\s)\^=\s"        # xor-assign
    r"|(?<=\s)-=\s"         # subtract-assign
    r"|(?<=\s)\.\w+\s*="    # struct/enum member assignment (e.g., .field =)
    r")"
)

_HDL_PROCEDURAL_PATTERN = re.compile(
    r"\b(initial|always|always_comb|always_ff|always_latch|task|function|begin|end)\b",
    re.IGNORECASE,
)

_HDL_RESET_PATTERN = re.compile(
    r"\b(reset|rst|rst_n|clr|clear|sreset|areset)\b", re.IGNORECASE
)

_HDL_TIEOFF_PATTERN = re.compile(
    r"\b(tie[ _-]?off|tie[ _-]?high|tie[ _-]?low|1'b[01])\b", re.IGNORECASE
)

_HDL_GENERATE_PATTERN = re.compile(
    r"\b(generate|genvar|for\s*\(|generate|endgenerate)\b", re.IGNORECASE
)

_HDL_LOGIC_PATTERN = re.compile(
    r"(?:"
    r"[+*/%&|~^]=\s"       # compound assignment (+=, &=, etc.)
    r"|<<|>>|>>>"           # shift operators
    r"|&&|\|\|"             # logical and/or
    r"|~&|~\||~\^"          # reduction/negation operators
    r"|(?<=[\w'\]])[+*/%&|~^]\s"  # operator after identifier/paren/constant (e.g. a & b, ~clk)
    r")",
    re.IGNORECASE,
)

# Include directive pattern
_INCLUDE_DIRECTIVE_PATTERN = re.compile(
    r"`(?:include|define|ifdef|ifndef|endif|timescale|resetall|nounconnected_drive)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Path and evidence validation helpers
# ---------------------------------------------------------------------------

def _validate_path(path: str) -> None:
    """Raise ``ValueError`` if *path* is not a clean, repository-relative POSIX path."""
    if not path:
        raise ValueError("path must not be empty")
    if "\x00" in path or "\\" in path:
        raise ValueError("path contains null bytes or backslashes")
    if path.startswith("/"):
        raise ValueError("path must be repository-relative, not absolute")
    parts = path.split("/")
    for part in parts:
        if part == "..":
            raise ValueError("path contains dotdot component")
        if part == ".":
            raise ValueError("path contains dot component")
    for part in parts:
        if part == ".git":
            raise ValueError("path contains .git metadata")


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_sha256_map(
    path_map: dict[str, str],
    expected_keys: frozenset[str],
    label: str,
) -> None:
    """Validate that a SHA-256 map is well-formed.

    Raises ``ValueError`` on missing keys, extra keys, non-string values,
    non-lowercase-hex values, or wrong length.
    """
    if set(path_map.keys()) != expected_keys:
        missing = expected_keys - set(path_map.keys())
        extra = set(path_map.keys()) - expected_keys
        parts: list[str] = []
        if missing:
            parts.append(f"missing: {sorted(missing)}")
        if extra:
            parts.append(f"extra: {sorted(extra)}")
        raise ValueError(f"{label} key mismatch: {'; '.join(parts)}")
    for k, v in path_map.items():
        if not isinstance(v, str):
            raise ValueError(f"{label}[{k}] value is not a string")
        if not _SHA256_HEX_RE.match(v):
            raise ValueError(
                f"{label}[{k}] is not a lowercase 64-hex SHA-256 digest"
            )

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


class PatchRiskError(ValueError):
    """Raised on malformed input, forged evidence, or mismatched paths."""


@dataclass(frozen=True, slots=True)
class PatchRiskResult:
    """Immutable patch risk classification result.

    Attributes
    ----------
    risk_class : str
        One of ``build-only``, ``interface``, ``behavior``, ``unknown``.
    reason : str
        Human-readable explanation for the classification.
    touched_paths : tuple[str, ...]
        Exact set of changed file paths from the diff.
    """

    risk_class: str
    reason: str
    touched_paths: tuple[str, ...]


# ---------------------------------------------------------------------------
# Internal helpers — diff parsing (no file I/O, no tool execution)
# ---------------------------------------------------------------------------


def _validate_inputs(
    proposal_diff: str,
    allowed_paths: Set[str],
    trusted_report: Mapping[str, Any],
) -> None:
    """Raise ``ValueError`` on malformed input; otherwise return None."""
    if not isinstance(proposal_diff, str):
        raise ValueError("proposal_diff must be a string")
    if "\x00" in proposal_diff:
        raise ValueError("proposal_diff contains null bytes")
    if len(proposal_diff.encode("utf-8")) > _MAX_DIFF_BYTES:
        raise ValueError("proposal diff exceeds maximum size")
    if not isinstance(allowed_paths, set):
        raise ValueError("allowed_paths must be a set")
    if not allowed_paths:
        raise ValueError("allowed_paths must be non-empty")
    if not isinstance(trusted_report, Mapping):
        raise ValueError("trusted_report must be a mapping")


def _extract_diff_paths(diff: str) -> tuple[str, ...]:
    """Return sorted unique file paths from a unified diff header.

    Raises ``ValueError`` on malformed diff structure.
    """
    lines = diff.splitlines(keepends=True)
    paths: list[str] = []
    stage: str = "start"

    for line in lines:
        content = line.rstrip("\r\n")

        if content.startswith("diff --git "):
            fields = content.split(" ")
            if len(fields) != 4 or not fields[2].startswith("a/") or not fields[3].startswith("b/"):
                raise ValueError("unsupported diff header")
            a_path = fields[2][2:]
            b_path = fields[3][2:]
            if a_path != b_path:
                raise ValueError("rename detected in diff")
            if a_path in paths:
                raise ValueError("duplicate path in diff")
            paths.append(a_path)
            if len(paths) > _MAX_CHANGED_FILES:
                raise ValueError("patch file-count cap exceeded")
            stage = "metadata"
            continue

        if stage == "metadata":
            if content.startswith("index "):
                continue
            if content in ("new file mode 100644", "deleted file mode 100644"):
                continue
            if content.startswith("--- "):
                stage = "hunk"
                continue
            if content.startswith("+++ "):
                stage = "hunk"
                continue
            if content.startswith("@@ "):
                stage = "hunk"
                continue
            raise ValueError("malformed diff header")

        if stage == "hunk":
            if content.startswith("@@ "):
                continue
            if content.startswith((" ", "+", "-")):
                continue
            if content == "\\ No newline at end of file":
                continue
            if content.startswith("diff --git "):
                stage = "metadata"
                continue
            if content == "":
                continue
            raise ValueError("malformed diff hunk")

    if not paths:
        raise ValueError("diff has no file paths")
    return tuple(paths)


def _extract_changed_lines_by_path(diff: str) -> dict[str, list[str]]:
    """Return a dict mapping path → list of changed lines (+ and - lines).

    Only inspect lines that actually changed (prefixed with + or -).
    """
    lines = diff.splitlines(keepends=True)
    result: dict[str, list[str]] = {}
    current_path: str | None = None
    stage: str = "start"
    hunk_header = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@(?: .*)?$")

    for line in lines:
        content = line.rstrip("\r\n")

        if content.startswith("diff --git "):
            fields = content.split(" ")
            if len(fields) == 4 and fields[2].startswith("a/") and fields[3].startswith("b/"):
                current_path = fields[3][2:]
                if current_path not in result:
                    result[current_path] = []
                stage = "metadata"
                continue

        if stage == "metadata":
            if content.startswith("index "):
                continue
            if content in ("new file mode 100644", "deleted file mode 100644"):
                continue
            if content.startswith("--- ") or content.startswith("+++ "):
                continue
            if content.startswith("@@ "):
                if not hunk_header.fullmatch(content):
                    raise ValueError("malformed diff hunk header")
                stage = "hunk"
                continue
            raise ValueError("malformed diff metadata")

        if stage == "hunk":
            if content.startswith("@@ "):
                if not hunk_header.fullmatch(content):
                    raise ValueError("malformed diff hunk header")
                continue
            if content.startswith((" ", "+", "-")):
                if content.startswith("+"):
                    result.setdefault(current_path, []).append(content[1:])
                elif content.startswith("-"):
                    result.setdefault(current_path, []).append(content[1:])
                continue
            if content == "\\ No newline at end of file":
                continue
            if content.startswith("diff --git "):
                stage = "metadata"
                continue
            if content == "":
                continue
            raise ValueError("malformed diff hunk")

    return result


def _is_build_metadata_path(path: str) -> bool:
    """Return True if *path* is a recognised non-HDL build metadata file.

    Recognised patterns:
    - Makefile, GNUmakefile (basename match)
    - *.mk, *.f, *.flist, *.core (extension match)
    - *.yml / *.yaml under a build/ or tool/ directory
    """
    parts = path.split("/")
    basename = parts[-1]

    # Basename matches
    if basename in _BUILD_BASENAMES:
        return True

    # Extension matches (any directory)
    for ext in _BUILD_EXTENSIONS:
        if basename.endswith(ext):
            return True

    # YAML files must be under build/ or tool/ directory
    if basename.endswith((".yml", ".yaml")):
        for part in parts[:-1]:  # exclude basename
            if part in ("build", "tool"):
                return True
        return False

    return False


def _is_hdl_path(path: str) -> bool:
    """Return True if *path* looks like an HDL source file."""
    for ext in _HDL_EXTENSIONS:
        if path.endswith(ext):
            return True
    return False


def _is_script_path(path: str) -> bool:
    """Return True if *path* looks like a script file."""
    for ext in _SCRIPT_EXTENSIONS:
        if path.endswith(ext):
            return True
    return False


def _is_unsupported_path(path: str) -> bool:
    """Return True if *path* has an unsupported extension."""
    for ext in _UNSUPPORTED_EXTENSIONS:
        if path.endswith(ext):
            return True
    return False


def _has_hdl_declaration_changes(changed_lines: list[str]) -> bool:
    """Return True if changed lines contain HDL declaration keywords."""
    for line in changed_lines:
        if _HDL_DECL_PATTERN.search(line):
            return True
    return False


def _has_hdl_direction_changes(changed_lines: list[str]) -> bool:
    """Return True if changed lines contain HDL direction keywords."""
    for line in changed_lines:
        if _HDL_DIRECTION_PATTERN.search(line):
            return True
    return False


def _has_hdl_behavior_changes(changed_lines: list[str]) -> bool:
    """Return True if changed lines contain HDL behavior keywords."""
    for line in changed_lines:
        if (
            _HDL_ASSIGN_PATTERN.search(line)
            or _HDL_PROCEDURAL_PATTERN.search(line)
            or _HDL_RESET_PATTERN.search(line)
            or _HDL_TIEOFF_PATTERN.search(line)
            or _HDL_GENERATE_PATTERN.search(line)
            or _HDL_LOGIC_PATTERN.search(line)
        ):
            return True
    return False


def _has_include_directive_changes(changed_lines: list[str]) -> bool:
    """Return True if changed lines contain include directive changes."""
    for line in changed_lines:
        if _INCLUDE_DIRECTIVE_PATTERN.search(line):
            return True
    return False


def _has_documentation_changes(changed_lines: list[str]) -> bool:
    """Return True if changed lines look like documentation only.

    Documentation lines typically start with //, /*, *, --, or are blank/comment.
    """
    doc_pattern = re.compile(
        r"^\s*(//|/\*|\*|--|---)", re.IGNORECASE
    )
    all_doc = True
    for line in changed_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not doc_pattern.match(line):
            all_doc = False
            break
    return all_doc and bool(changed_lines)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def classify_patch_risk(
    proposal_diff: str,
    allowed_paths: Set[str],
    trusted_report: Mapping[str, Any],
) -> PatchRiskResult:
    """Classify the risk level of a PATCH proposal using diff + trusted report.

    Parameters
    ----------
    proposal_diff : str
        Unified diff text for the patch proposal.  Must be valid unified diff
        format with ``diff --git`` headers.
    allowed_paths : set[str]
        Set of paths the patch is allowed to touch.
    trusted_report : dict
        Trusted revalidation report containing:
        - ``touched_paths`` (list[str]): paths the revalidation confirmed.
        - ``before_sha256`` (dict[str, str]): SHA-256 map before patch.
        - ``after_sha256`` (dict[str, str]): SHA-256 map after patch.

    Returns
    -------
    PatchRiskResult
        Immutable classification with ``risk_class``, ``reason``, and
        ``touched_paths``.

    Raises
    ------
    ValueError
        On malformed input, forged evidence, or mismatched paths.
    """
    _validate_inputs(proposal_diff, allowed_paths, trusted_report)

    # --- Parse diff paths ---
    diff_paths = _extract_diff_paths(proposal_diff)

    # --- Validate every diff path is clean ---
    for p in diff_paths:
        _validate_path(p)

    # --- Verify trusted report structure ---
    report_touched = trusted_report.get("touched_paths")
    report_before = trusted_report.get("before_sha256")
    report_after = trusted_report.get("after_sha256")

    if not isinstance(report_touched, (list, tuple)):
        raise ValueError("trusted_report missing valid touched_paths")
    if not isinstance(report_before, dict):
        raise ValueError("trusted_report missing valid before_sha256")
    if not isinstance(report_after, dict):
        raise ValueError("trusted_report missing valid after_sha256")

    # --- Reject duplicate touched paths ---
    if len(report_touched) != len(set(report_touched)):
        raise ValueError("trusted_report contains duplicate touched paths")

    # --- Verify exact path match between diff and trusted report ---
    diff_path_set = set(diff_paths)
    report_path_set = set(report_touched)

    if diff_path_set != report_path_set:
        extra_in_diff = diff_path_set - report_path_set
        extra_in_report = report_path_set - diff_path_set
        parts: list[str] = []
        if extra_in_diff:
            parts.append(f"diff has extra paths: {sorted(extra_in_diff)}")
        if extra_in_report:
            parts.append(f"report has extra paths: {sorted(extra_in_report)}")
        raise ValueError(f"touched-path mismatch: {'; '.join(parts)}")

    # --- Validate SHA-256 maps: exact keys, lowercase 64-hex ---
    expected_keys = frozenset(diff_paths)
    _validate_sha256_map(report_before, expected_keys, "before_sha256")
    _validate_sha256_map(report_after, expected_keys, "after_sha256")

    # --- Require differing digests per path ---
    for path in diff_paths:
        if report_before[path] == report_after[path]:
            raise ValueError(
                f"path {path} has identical before/after SHA-256 digests"
            )

    # --- Require well-formed hunk and at least one changed line per path ---
    all_changed_lines = _extract_changed_lines_by_path(proposal_diff)
    for path in diff_paths:
        if path not in all_changed_lines or not all_changed_lines[path]:
            raise ValueError(
                f"path {path} has no @@ hunk or changed lines"
            )

    # --- Verify all diff paths are within allowed scope ---
    out_of_scope = diff_path_set - allowed_paths
    if out_of_scope:
        raise ValueError(
            f"out-of-scope path(s) in diff: {sorted(out_of_scope)}"
        )

    # Cap path count
    if len(diff_paths) > _MAX_CHANGED_FILES:
        raise ValueError("patch file-count cap exceeded")

    # --- Classify by path type ---
    all_paths = diff_paths
    build_paths: list[str] = []
    hdl_paths: list[str] = []
    script_paths: list[str] = []
    unsupported_paths: list[str] = []
    doc_paths: list[str] = []

    for path in all_paths:
        if _is_build_metadata_path(path):
            build_paths.append(path)
        elif _is_hdl_path(path):
            hdl_paths.append(path)
        elif _is_script_path(path):
            script_paths.append(path)
        elif _is_unsupported_path(path):
            unsupported_paths.append(path)
        elif _has_documentation_changes(_extract_changed_lines_by_path(proposal_diff).get(path, [])):
            doc_paths.append(path)

    # Check for include directive changes in any path
    all_changed_lines = _extract_changed_lines_by_path(proposal_diff)
    has_include_changes = _has_include_directive_changes(
        [line for lines in all_changed_lines.values() for line in lines]
    )

    # --- Decision logic ---

    # Rule: scripts, unsupported, or ambiguous paths → unknown
    if script_paths or unsupported_paths:
        extra = []
        if script_paths:
            extra.append(f"scripts: {sorted(script_paths)}")
        if unsupported_paths:
            extra.append(f"unsupported: {sorted(unsupported_paths)}")
        return PatchRiskResult(
            risk_class="unknown",
            reason=f"patch contains non-build, non-HDL paths ({', '.join(extra)}); cannot classify risk",
            touched_paths=all_paths,
        )

    # Rule: include directive changes in HDL → unknown
    if has_include_changes and hdl_paths:
        return PatchRiskResult(
            risk_class="unknown",
            reason="include directive changes in HDL source; cannot determine scope",
            touched_paths=all_paths,
        )

    # Rule: documentation-only changes → unknown (not build-only)
    if doc_paths and not hdl_paths and not build_paths:
        return PatchRiskResult(
            risk_class="unknown",
            reason="patch contains only documentation changes; not classified as build-only",
            touched_paths=all_paths,
        )

    # Rule: mix of HDL and non-HDL → unknown
    if hdl_paths and build_paths:
        return PatchRiskResult(
            risk_class="unknown",
            reason="patch mixes HDL and build metadata paths; cannot determine scope",
            touched_paths=all_paths,
        )

    # --- Pure build-only path classification ---
    if hdl_paths == [] and script_paths == [] and unsupported_paths == [] and doc_paths == []:
        if all(_is_build_metadata_path(p) for p in all_paths):
            return PatchRiskResult(
                risk_class="build-only",
                reason="all changed paths are build metadata files",
                touched_paths=all_paths,
            )
        # Paths that are neither build nor HDL nor script → unknown
        non_classified = [p for p in all_paths if not _is_build_metadata_path(p)]
        if non_classified:
            return PatchRiskResult(
                risk_class="unknown",
                reason=f"unrecognised path type: {sorted(non_classified)}",
                touched_paths=all_paths,
            )

    # --- HDL classification ---
    hdl_interface = False
    hdl_behavior = False

    for path in hdl_paths:
        changed = all_changed_lines.get(path, [])
        if _has_hdl_declaration_changes(changed) or _has_hdl_direction_changes(changed):
            hdl_interface = True
        # Only classify behavior on HDL files — the logic pattern
        # (e.g. '+') can falsely match non-HDL content like Makefile rules.
        if _is_hdl_path(path) and _has_hdl_behavior_changes(changed):
            hdl_behavior = True

    # Rule: mixed interface and behavior → unknown
    if hdl_interface and hdl_behavior:
        return PatchRiskResult(
            risk_class="unknown",
            reason="HDL patch mixes interface and behavior changes",
            touched_paths=all_paths,
        )

    # Rule: interface detected
    if hdl_interface:
        return PatchRiskResult(
            risk_class="interface",
            reason="HDL declaration or direction (interface) changes detected",
            touched_paths=all_paths,
        )

    # Rule: behavior detected
    if hdl_behavior:
        return PatchRiskResult(
            risk_class="behavior",
            reason="HDL behavior changes detected (assignments, procedural blocks, or logic)",
            touched_paths=all_paths,
        )

    # Rule: HDL files with no detectable interface or behavior → unknown
    if hdl_paths:
        return PatchRiskResult(
            risk_class="unknown",
            reason="HDL paths present but intent cannot be determined from bounded changed hunks",
            touched_paths=all_paths,
        )

    # Fail-closed: no classification matched
    return PatchRiskResult(
        risk_class="unknown",
        reason="unable to classify patch risk from available evidence",
        touched_paths=all_paths,
    )


# Alias for callers that prefer a dedicated exception type.
PatchRiskError = ValueError


__all__ = [
    "PatchRiskError",
    "PatchRiskResult",
    "classify_patch_risk",
]
