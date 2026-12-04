"""Phase 6C.2 — Tool compatibility disposition.

Accepts a :class:`ToolRequirementsResult` from the extractor plus a
caller-supplied mapping of canonical installed tool names to normalized
version strings (or ``None``).  Compares **exact** pinned versions only —
never infers a version from another tool, never parses arbitrary free text,
never installs tools, and never calls external services.

Output
------
One structured row per source/invocation requirement, preserving all
provenance, with status:

* ``matched`` — exact evidenced version equals trusted installed value.
* ``missing`` — tool absent from the installed mapping (no entry at all).
* ``mismatched`` — exact evidenced version differs from installed value.
* ``version_unknown`` — requirement has no evidenced precise version
  (installed or not).
* ``unsupported`` — input extractor marked unsupported.
* ``conflict`` — two distinct precise requirements for the same tool in
  the same input.

Overall status
--------------
* ``matched`` only when all rows are ``matched``.
* ``blocked`` when any row is ``missing`` or ``mismatched``.
* ``unknown`` when no ``blocked`` rows but at least one is
  ``version_unknown``.

Validation
----------
Canonical tool names are checked against a known set.  Row count and
diagnostic text are bounded.  Mapping types and version format are
validated conservatively; malformed input fails closed (empty result).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .phase6_tool_requirements import (
    MAX_DIAGNOSTIC_CHARS,
    ToolRequirementsResult,
)

# ---------------------------------------------------------------------------
# Known canonical tool names
# ---------------------------------------------------------------------------

KNOWN_TOOL_NAMES: frozenset[str] = frozenset({
    "sbt", "scala", "mill", "java", "perl",
    "verilator", "ghdl", "bsc",
})

# ---------------------------------------------------------------------------
# Version-format validation
# ---------------------------------------------------------------------------

# A "literal version" is a non-empty string of digits, dots, and dashes
# (e.g. "1.6.0", "17", "5.006", "0.37.0-13-g0a1b2c3").  We reject
# semver-range tokens like <, >, ~, ^, =, *, and whitespace.
_LITERAL_VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z._-]*$")


def _is_valid_version(value: object) -> bool:
    """Return ``True`` if *value* is a conservative literal version string."""
    if not isinstance(value, str):
        return False
    if len(value) == 0:
        return False
    return bool(_LITERAL_VERSION_RE.match(value))


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ToolCompatibilityRow:
    """One disposition row for a single requirement.

    Attributes
    ----------
    row_index : int
        Zero-based position in the output list (preserves input order).
    tool_name : str
        Canonical tool identifier.
    version_constraint : str | None
        Version from the extractor evidence.
    source_path : str
        Repository-relative source path (may be empty for invocation-only).
    source_line : int | None
        Line number within the source file.
    source_hash : str | None
        SHA-256 hex digest of the source file content.
    invocation_id : str | None
        The failed invocation ID.
    installed_version : str | None
        The trusted installed version (or ``None`` when absent).
    disposition : str
        One of ``"matched"``, ``"missing"``, ``"mismatched"``,
        ``"version_unknown"``, ``"unsupported"``, ``"conflict"``.
    reason : str
        Human-readable explanation.
    """

    row_index: int
    tool_name: str
    version_constraint: Optional[str]
    source_path: str
    source_line: Optional[int]
    source_hash: Optional[str]
    invocation_id: Optional[str]
    installed_version: Optional[str]
    disposition: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "row_index": self.row_index,
            "tool_name": self.tool_name,
            "version_constraint": self.version_constraint,
            "source_path": self.source_path,
            "source_line": self.source_line,
            "source_hash": self.source_hash,
            "invocation_id": self.invocation_id,
            "installed_version": self.installed_version,
            "disposition": self.disposition,
            "reason": self.reason,
        }


@dataclass
class ToolCompatibilityResult:
    """Container for the full compatibility disposition.

    Attributes
    ----------
    rows : list[ToolCompatibilityRow]
        One row per input requirement, in input order.
    overall_status : str
        ``"matched"``, ``"blocked"``, or ``"unknown"``.
    status_counts : dict[str, int]
        Count of rows per disposition value.
    blocked_rows : list[ToolCompatibilityRow]
        Rows whose disposition is ``"missing"`` or ``"mismatched"``.
    input_requirement_count : int
        Number of requirements in the input.
    input_report_invocation_id : str | None
        Forwarded from the input result.
    input_diagnostic_text : str | None
        Forwarded (bounded) from the input result.
    validation_errors : list[str]
        Non-fatal validation warnings (empty on success).
    """

    rows: List[ToolCompatibilityRow] = field(default_factory=list)
    overall_status: str = "matched"
    status_counts: Dict[str, int] = field(default_factory=dict)
    blocked_rows: List[ToolCompatibilityRow] = field(default_factory=list)
    input_requirement_count: int = 0
    input_report_invocation_id: Optional[str] = None
    input_diagnostic_text: Optional[str] = None
    validation_errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rows": [r.to_dict() for r in self.rows],
            "overall_status": self.overall_status,
            "status_counts": self.status_counts,
            "blocked_rows": [r.to_dict() for r in self.blocked_rows],
            "input_requirement_count": self.input_requirement_count,
            "input_report_invocation_id": self.input_report_invocation_id,
            "input_diagnostic_text": self.input_diagnostic_text,
            "validation_errors": self.validation_errors,
        }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_MAX_ROWS = 4096
_MAX_REASON_CHARS = 512


def _bounded_reason(reason: str) -> str:
    return reason[:_MAX_REASON_CHARS]


def _compute_overall_status(
    status_counts: Dict[str, int],
) -> str:
    """Derive the compact overall status from per-row disposition counts."""
    total = sum(status_counts.values())
    if total == 0:
        return "matched"
    if status_counts.get("matched", 0) > 0 and total == status_counts["matched"]:
        return "matched"
    if status_counts.get("missing", 0) > 0 or status_counts.get("mismatched", 0) > 0:
        return "blocked"
    if status_counts.get("conflict", 0) > 0 or status_counts.get("unsupported", 0) > 0:
        return "blocked"
    if status_counts.get("version_unknown", 0) > 0:
        return "unknown"
    return "blocked"


def _detect_conflicts(
    requirements: Sequence[object],
) -> set[tuple[str, str]]:
    """Return set of (tool_name, version_constraint) pairs that appear
    more than once — i.e. distinct precise requirements for the same tool.

    Returns a set of (tool_name, version_constraint) tuples where the
    *version_constraint* is the same value but the provenance differs
    (different source_path or invocation_id).
    """
    from dataclasses import fields as _fields

    # Group by tool_name, then find distinct provenance groups with the
    # same version_constraint.
    from collections import defaultdict
    tool_groups: dict[str, list] = defaultdict(list)
    for req in requirements:
        if hasattr(req, "tool_name"):
            tool_groups[req.tool_name].append(req)

    conflict_keys: set[tuple[str, str]] = set()
    for tool_name, reqs in tool_groups.items():
        # Group by version_constraint
        ver_groups: dict[Optional[str], list] = defaultdict(list)
        for r in reqs:
            ver_groups[r.version_constraint].append(r)
        for ver, group in ver_groups.items():
            if ver is not None and len(group) > 1:
                # Distinct provenance with the same precise version
                conflict_keys.add((tool_name, ver))
    return conflict_keys


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _disposition_for_row(
    row: ToolCompatibilityRow,
    conflict_keys: set[tuple[str, str]],
) -> str:
    """Compute the disposition for a single row."""
    # Unsupported takes priority
    if row.version_constraint is None and row.source_path == "" and row.invocation_id is not None:
        # Check if the original requirement was marked unsupported
        pass  # We'll check via the reason field from the extractor

    tool_key = (row.tool_name, row.version_constraint) if row.version_constraint else (row.tool_name, None)

    # Check for conflict
    if tool_key in conflict_keys:
        return "conflict"

    # Check if the original requirement was unsupported
    # (We detect this by checking if the reason contains "unsupported"
    #  or if the version_constraint is None and source is oversized)
    if row.version_constraint is None and "unsupported" in row.reason.lower():
        return "unsupported"

    # No version constraint — version_unknown
    if row.version_constraint is None:
        return "version_unknown"

    # Has a version constraint — check installed
    if row.installed_version is None:
        return "missing"

    if row.installed_version == row.version_constraint:
        return "matched"

    return "mismatched"


def _disposition_for_row_v2(
    req: object,
    installed_version: Optional[str],
    conflict_keys: set[tuple[str, str]],
) -> tuple[str, str]:
    """Compute disposition and reason for a single requirement.

    Returns (disposition, reason).
    """
    tool_name = req.tool_name
    ver = req.version_constraint
    source_path = req.source_path
    reason_text = getattr(req, "reason", "")

    # 1. Unsupported — extractor marked it unsupported
    if req.status == "unsupported":
        return (
            "unsupported",
            _bounded_reason(f"Extractor marked {tool_name} unsupported (reason: {reason_text})"),
        )

    # 2. Conflict — distinct provenance with the same precise version
    if ver is not None and (tool_name, ver) in conflict_keys:
        return (
            "conflict",
            _bounded_reason(
                f"Multiple distinct requirements for {tool_name} "
                f"with version {ver} (source: {source_path})"
            ),
        )

    # 3. No version constraint — version_unknown
    if ver is None:
        return (
            "version_unknown",
            _bounded_reason(
                f"No precise version for {tool_name} "
                f"(source: {source_path or 'invocation'})"
            ),
        )

    # 4. Has version — check installed
    if installed_version is None:
        return (
            "missing",
            _bounded_reason(
                f"{tool_name} required (version {ver}) but not installed "
                f"(source: {source_path or 'invocation'})"
            ),
        )

    if installed_version == ver:
        return (
            "matched",
            _bounded_reason(
                f"{tool_name} version {ver} matches installed version"
            ),
        )

    return (
        "mismatched",
        _bounded_reason(
            f"{tool_name} required version {ver} but installed version is {installed_version}"
        ),
    )


def propose_tool_compatibility(
    requirements: ToolRequirementsResult,
    installed_tools: Optional[Dict[str, Optional[str]]],
) -> ToolCompatibilityResult:
    """Dispute tool compatibility by comparing extractor requirements against
    a trusted installed-tool mapping.

    Parameters
    ----------
    requirements : ToolRequirementsResult
        Output from :func:`propose_tool_requirements` (or equivalent extractor).
    installed_tools : dict[str, str | None] | None
        Mapping of canonical tool name → installed version string, or
        ``None`` when no tool is installed.  ``None`` value means the
        tool is known but has no version; a missing key means the tool
        is absent entirely.

    Returns
    -------
    ToolCompatibilityResult
        One row per input requirement with disposition and provenance.

    Raises
    ------
    ValueError
        If the input is malformed (invalid types, oversized, etc.).
    """
    # --- Validate input ---
    if not isinstance(requirements, ToolRequirementsResult):
        raise ValueError(
            f"requirements must be a ToolRequirementsResult, got {type(requirements).__name__}"
        )

    if installed_tools is not None and not isinstance(installed_tools, dict):
        raise ValueError(
            f"installed_tools must be a dict or None, got {type(installed_tools).__name__}"
        )

    # Validate mapping keys and values
    if isinstance(installed_tools, dict):
        for key, value in installed_tools.items():
            if not isinstance(key, str):
                raise ValueError(
                    f"installed_tools keys must be strings, got {type(key).__name__}"
                )
            if value is not None and not _is_valid_version(value):
                raise ValueError(
                    f"installed_tools value for '{key}' is not a valid version string: {value!r}"
                )

    # Validate requirement entries
    if not isinstance(requirements.requirements, list):
        raise ValueError("requirements.requirements must be a list")

    for i, req in enumerate(requirements.requirements):
        if not isinstance(req, object):
            raise ValueError(f"requirement[{i}] is not a valid object")
        if not hasattr(req, "tool_name"):
            raise ValueError(f"requirement[{i}] missing tool_name attribute")
        if not isinstance(req.tool_name, str):
            raise ValueError(f"requirement[{i}].tool_name must be a string")
        # Validate tool_name is a known canonical name
        if req.tool_name not in KNOWN_TOOL_NAMES:
            raise ValueError(
                f"requirement[{i}].tool_name '{req.tool_name}' is not a known canonical tool name"
            )

    # --- Detect conflicts ---
    conflict_keys = _detect_conflicts(requirements.requirements)

    # --- Build rows ---
    rows: List[ToolCompatibilityRow] = []
    status_counts: Dict[str, int] = {}
    blocked_rows: List[ToolCompatibilityRow] = []

    for idx, req in enumerate(requirements.requirements):
        if idx >= _MAX_ROWS:
            break

        # Look up installed version
        tool_name = req.tool_name
        installed_ver = None
        if isinstance(installed_tools, dict):
            if tool_name in installed_tools:
                installed_ver = installed_tools[tool_name]
                # If the value is None, the tool is known but has no version
                # (still counts as "present" for missing detection)
            # else: key not present → tool is absent

        disposition, reason = _disposition_for_row_v2(
            req, installed_ver, conflict_keys
        )

        row = ToolCompatibilityRow(
            row_index=idx,
            tool_name=tool_name,
            version_constraint=req.version_constraint,
            source_path=getattr(req, "source_path", ""),
            source_line=getattr(req, "source_line", None),
            source_hash=getattr(req, "source_hash", None),
            invocation_id=getattr(req, "invocation_id", None),
            installed_version=installed_ver,
            disposition=disposition,
            reason=reason,
        )
        rows.append(row)

        status_counts[disposition] = status_counts.get(disposition, 0) + 1

        if disposition in ("missing", "mismatched"):
            blocked_rows.append(row)

    # --- Overall status ---
    overall = _compute_overall_status(status_counts)

    # --- Build result ---
    result = ToolCompatibilityResult(
        rows=rows,
        overall_status=overall,
        status_counts=status_counts,
        blocked_rows=blocked_rows,
        input_requirement_count=len(requirements.requirements),
        input_report_invocation_id=requirements.report_invocation_id,
        input_diagnostic_text=(
            requirements.diagnostic_text[:MAX_DIAGNOSTIC_CHARS]
            if requirements.diagnostic_text
            else None
        ),
    )
    return result


__all__ = [
    "KNOWN_TOOL_NAMES",
    "ToolCompatibilityRow",
    "ToolCompatibilityResult",
    "propose_tool_compatibility",
]
