"""Phase 8 SystemVerilog/Verilog domain adapter.

Takes Phase 7 SV parameter declarations for a selected top module and
produces ordered ``DomainEvidence`` records.  Reuses
``phase7_sv_parameters.extract_sv_parameters`` and
``phase8_domain.DomainEvidence`` without editing either module.

Rules
-----
* Infer ``bool`` when type/default clearly proves it (``logic``,
  ``bit``, ``reg`` with a single-bit literal ``0``/``1``/``'b0``/``'b1``).
* For integer literals with no reviewed bound, retain the source-backed
  literal as a trial seed and attach a small adjacent candidate window.
* Preserve documented ranges only when the declaration itself contains
  a range type (e.g. ``[7:0]``) or a range literal.
* Unknown expressions / unsupported types stay
  ``value_type=unknown`` or ``disposition=unknown`` with a reason.
* For selected top parameters use binding kind ``verilog_top_param``
  and exact target name.
* Do not infer enum members from arbitrary identifiers, merge
  parameters from different modules, execute HDL, or claim candidate
  values validated.  Source-derived defaults are trial seeds only.
* Honor path containment and selected-source order using accepted
  Phase 7 readers.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from .phase7_sv_parameters import (
    ParameterDeclaration,
    ParameterLedger,
    extract_sv_parameters,
)
from .phase8_domain import DomainEvidence

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LITERAL_RE = re.compile(
    r"(?:-?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
    r"\d+'[sS]?[bBoOdDhH][0-9a-fA-F_]+|\d+(?:\.\d+(?:[eE][+-]?\d+)?)?)|"
    r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\Z"
)


def _is_single_bit_literal(value: str) -> bool:
    """Return True when *value* is a single-bit literal (0 or 1)."""
    cleaned = value.replace("_", "")
    if cleaned in ("0", "1"):
        return True
    if re.fullmatch(r"'[bB]0", cleaned):
        return True
    if re.fullmatch(r"'[bB]1", cleaned):
        return True
    return False


def _is_bool_type(type_text: str) -> bool:
    """Heuristic: a single-bit type keyword (no width specifier)."""
    t = type_text.strip().lower()
    return t in ("bit", "logic", "reg", "1bit")


def _is_int_type(type_text: str) -> bool:
    """Heuristic: an integer type keyword (signed/unsigned/int/integer/byte)."""
    t = type_text.strip().lower()
    return t in ("int", "integer", "signed", "unsigned", "byte", "shortint", "longint")


def _is_range_type(type_text: str) -> bool:
    """Heuristic: a type with a width specifier like [7:0]."""
    return bool(re.search(r"\[\s*\d+\s*:\s*\d+\s*\]", type_text))


def _source_sha256(repo_root: str | None, file_path: str, line_no: int) -> str | None:
    """Return hex SHA-256 of the exact source bytes on *line_no*."""
    try:
        root = Path(repo_root).resolve() if repo_root else None
        path = (root / file_path).resolve() if root else Path(file_path).resolve()
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        if 1 <= line_no <= len(lines):
            return hashlib.sha256(lines[line_no - 1].encode("utf-8")).hexdigest()
    except (OSError, UnicodeError):
        pass
    return None


def _adjacent_window(value: int, window_size: int = 3) -> tuple[int, ...]:
    """Return a small window centred on *value*."""
    half = window_size // 2
    return tuple(sorted(set(
        v for v in range(value - half, value + half + 1) if v >= 0
    )))


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SvDomainResult:
    """Ordered domain evidence for a single selected top module."""
    evidence: tuple[DomainEvidence, ...]
    source_order: tuple[str, ...]


def _filter_for_top(
    ledger: ParameterLedger,
    top_name: str,
) -> list[ParameterDeclaration]:
    """Return declarations whose ``module_name`` matches *top_name*,
    preserving Phase 7 source order."""
    return [
        d for d in ledger.declarations
        if d.module_name == top_name
    ]


def _infer_value_type(decl: ParameterDeclaration) -> tuple[str, str | None]:
    """Infer value_type and a short reason (or None).

    Returns ``(value_type, reason)`` where *reason* is set when the
    inference is uncertain or unsupported.
    """
    default = decl.default
    type_text = decl.type_text

    # --- bool inference ---
    if _is_bool_type(type_text) and default is not None and _is_single_bit_literal(default):
        bool_val = default == "1" or default == "'b1" or default == "1"
        return "bool", None

    # --- integer inference ---
    if default is not None and _LITERAL_RE.fullmatch(default):
        # Check if it's a plain integer literal (not a hex/binary with width)
        cleaned = default.replace("_", "")
        # Skip hex/binary literals that are clearly not simple ints
        if re.fullmatch(r"-?\d+", cleaned):
            try:
                int_val = int(cleaned)
                return "int", None
            except ValueError:
                pass

    # --- range type ---
    if _is_range_type(type_text):
        return "range", None

    # --- unsupported / unknown ---
    if default is not None and decl.disposition == "unsupported":
        return "unknown", f"unsupported expression: {default}"
    if default is not None and decl.disposition == "ambiguous":
        return "unknown", f"ambiguous identifier: {default}"
    if default is None and decl.disposition == "unknown":
        return "unknown", "no default value provided"
    if default is not None:
        return "unknown", f"unrecognised default: {default}"
    return "unknown", "unrecognised type"


def _build_candidates(
    value_type: str,
    default: str | None,
    type_text: str,
) -> tuple:
    """Build candidates tuple based on inferred type and default."""
    if value_type == "bool" and default is not None:
        bool_val = default == "1" or default == "'b1"
        return (bool_val,)
    if value_type == "int" and default is not None:
        cleaned = default.replace("_", "")
        try:
            int_val = int(cleaned)
            # Include the value itself plus a small adjacent window
            window = _adjacent_window(int_val)
            return window
        except ValueError:
            pass
    if value_type == "range" and default is not None:
        cleaned = default.replace("_", "")
        try:
            int_val = int(cleaned)
            return (int_val,)
        except ValueError:
            pass
    return ()


def _build_range_bounds(
    value_type: str,
    type_text: str,
) -> tuple[int | None, int | None, int | None]:
    """Extract range bounds from a type specifier like [7:0]."""
    if value_type not in ("int", "range"):
        return None, None, None
    match = re.search(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", type_text)
    if match:
        high = int(match.group(1))
        low = int(match.group(2))
        return low, high, 1
    return None, None, None


def infer_sv_domain_evidence(
    source_files: Iterable[str],
    *,
    repo_root: str | None = None,
    top_name: str | None = None,
) -> SvDomainResult:
    """Produce ordered ``DomainEvidence`` for SV/Verilog parameters.

    Parameters
    ----------
    source_files:
        Repository-relative source file paths (same contract as Phase 7).
    repo_root:
        Repository root for path containment and SHA-256 computation.
    top_name:
        When provided, filter to declarations belonging to the selected
        top module only.

    Returns
    -------
    SvDomainResult
        Ordered evidence list and the effective source order.
    """
    ledger = extract_sv_parameters(source_files, repo_root=repo_root)

    # Honor selected-source order: Phase 7 already preserves order.
    effective_order = tuple(d.file_path for d in ledger.declarations)

    declarations: list[ParameterDeclaration]
    if top_name is not None:
        declarations = _filter_for_top(ledger, top_name)
    else:
        declarations = list(ledger.declarations)

    evidence_list: list[DomainEvidence] = []

    for decl in declarations:
        value_type, reason = _infer_value_type(decl)

        # Build evidence_ref from source location
        evidence_ref = f"{decl.file_path}:{decl.line_no}"

        # Build candidates
        candidates = _build_candidates(value_type, decl.default, decl.type_text)

        # Build range bounds
        range_min, range_max, range_step = _build_range_bounds(value_type, decl.type_text)

        # Build binding
        binding: Mapping[str, object] | None = None
        if top_name is not None:
            binding = {"kind": "verilog_top_param", "target": decl.name}

        # Determine disposition
        if value_type in ("bool", "int", "range"):
            disposition = "searchable"
        else:
            disposition = "unknown"
            if reason is None:
                reason = "unrecognised type"

        # Determine domain_kind
        if decl.disposition == "known":
            domain_kind = "declared"
        elif decl.disposition == "unsupported":
            domain_kind = "unknown"
        elif decl.disposition == "ambiguous":
            domain_kind = "unknown"
        else:
            domain_kind = "unknown"

        # Seed: source-derived default is a trial seed only
        seed: object | None = None
        seed_evidence_ref: str | None = None
        if decl.default is not None and decl.disposition == "known":
            seed_evidence_ref = evidence_ref
            if value_type == "bool":
                seed = decl.default == "1" or decl.default == "'b1"
            else:
                try:
                    cleaned = decl.default.replace("_", "")
                    seed = int(cleaned)
                except ValueError:
                    seed = decl.default

        source_sha = _source_sha256(repo_root, decl.file_path, decl.line_no)

        evidence = DomainEvidence(
            family="sv",
            name=decl.name,
            value_type=value_type,
            domain_kind=domain_kind,
            disposition=disposition,
            evidence_refs=(evidence_ref,),
            candidates=candidates,
            source_sha256=source_sha,
            binding=binding,
            seed=seed,
            seed_evidence_ref=seed_evidence_ref,
            range_min=range_min,
            range_max=range_max,
            range_step=range_step,
            reason=reason,
        )
        evidence_list.append(evidence)

    return SvDomainResult(
        evidence=tuple(evidence_list),
        source_order=effective_order,
    )
