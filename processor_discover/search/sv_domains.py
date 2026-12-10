"""SystemVerilog/Verilog domain adapter.

Takes Phase 7 SV parameter declarations for a selected top module and
produces ordered ``DomainEvidence`` records.  Reuses
``sv_parameters.extract_sv_parameters`` and
``domain.DomainEvidence`` without editing either module.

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

from processor_discover.sources.sv_parameters import (
    ParameterDeclaration,
    ParameterLedger,
    extract_sv_parameters,
)
from processor_discover.search.domain import DomainEvidence

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LITERAL_RE = re.compile(
    r"(?:-?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
    r"\d+'[sS]?[bBoOdDhH][0-9a-fA-F_]+|\d+(?:\.\d+(?:[eE][+-]?\d+)?)?)|"
    r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\Z"
)
_SIZED_INTEGER_RE = re.compile(
    r"(?P<width>\d+)'(?P<signed>[sS]?)(?P<base>[bBoOdDhH])(?P<digits>[0-9a-fA-F_]+)\Z"
)


def _parse_integer_literal(value: str) -> int | None:
    """Decode an exact, known Verilog integer literal into its effective value.

    Sized literals are truncated to their declared width; signed literals are
    then sign extended. Unknown-bit literals and expressions stay unknown.
    """
    cleaned = value.replace("_", "")
    sized = _SIZED_INTEGER_RE.fullmatch(cleaned)
    if sized:
        width = int(sized.group("width"))
        if not 1 <= width <= 4096:
            return None
        base = {"b": 2, "o": 8, "d": 10, "h": 16}[sized.group("base").lower()]
        try:
            number = int(sized.group("digits"), base) & ((1 << width) - 1)
        except ValueError:
            return None
        if sized.group("signed") and number & (1 << (width - 1)):
            number -= 1 << width
        return number
    if re.fullmatch(r"-?\d+", cleaned):
        return int(cleaned, 10)
    if re.fullmatch(r"-?0[xX][0-9a-fA-F]+|-?0[bB][01]+|-?0[oO][0-7]+", cleaned):
        return int(cleaned, 0)
    return None


def _is_single_bit_literal(value: str) -> bool:
    """Return True when *value* is a single-bit literal (0 or 1)."""
    cleaned = value.replace("_", "")
    if cleaned in ("0", "1"):
        return True
    if re.fullmatch(r"'[bB]0", cleaned):
        return True
    if re.fullmatch(r"'[bB]1", cleaned):
        return True
    if re.fullmatch(r"1'[bB][01]", cleaned):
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


def _source_sha256(repo_root: str | None, file_path: str) -> str | None:
    """Return hex SHA-256 of the exact whole-file source bytes.

    The digest must equal ``hashlib.sha256(path.read_bytes()).hexdigest()``
    for the selected file.  An unreadable or missing source cannot become a
    searchable record (returns ``None``).
    """
    try:
        root = Path(repo_root).resolve() if repo_root else None
        path = (root / file_path).resolve() if root else Path(file_path).resolve()
        if root is not None and not path.is_relative_to(root):
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, UnicodeError):
        pass
    return None


def _adjacent_window(value: int, window_size: int = 3) -> tuple[int, ...]:
    """Return the source seed first, then nearby trial values."""
    values = [value]
    distance = 1
    while len(values) < window_size:
        for neighbor in (value - distance, value + distance):
            if len(values) < window_size:
                values.append(neighbor)
        distance += 1
    return tuple(values)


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
        if d.module_name == top_name or d.disposition == "unavailable"
    ]


def _check_duplicate_top(
    ledger: ParameterLedger,
    top_name: str,
) -> None:
    """Fail closed when *top_name* matches declarations in multiple files
    unless a safe selected-file disambiguator is provided."""
    files: set[str] = set()
    for d in ledger.declarations:
        if d.module_name == top_name:
            files.add(d.file_path)
    if len(files) > 1:
        raise ValueError(
            f"duplicate top '{top_name}' declared across files: "
            f"{sorted(files)}"
        )


def _infer_value_type(decl: ParameterDeclaration) -> tuple[str, str | None]:
    """Infer value_type and a short reason (or None).

    Returns ``(value_type, reason)`` where *reason* is set when the
    inference is uncertain or unsupported.
    """
    default = decl.default
    type_text = decl.type_text

    if decl.disposition != "known":
        return "unknown", f"source declaration {decl.disposition}: {default or 'no supported default'}"

    # --- bool inference ---
    if _is_bool_type(type_text) and default is not None and _is_single_bit_literal(default):
        return "bool", None

    # --- integer inference ---
    if default is not None and _LITERAL_RE.fullmatch(default):
        # Packed vectors retain the older fail-closed treatment for sized
        # literals: a numeric default does not establish scalar semantics.
        if _parse_integer_literal(default) is not None and not (
                _is_range_type(type_text) and "'" in default):
            return "int", None

    # A packed width limits representation, not legal parameter values.
    if _is_range_type(type_text):
        return "unknown", "packed width does not establish a value domain"

    # --- unsupported / unknown ---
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
        # A proven 1-bit Boolean parameter offers both (False, True)
        # in stable order; the source literal is retained as seed.
        return (False, True)
    if value_type == "int" and default is not None:
        int_val = _parse_integer_literal(default)
        if int_val is not None:
            # Sized and prefixed numeric literals establish the default,
            # but do not justify adjacent address or bit-mask proposals.
            if "'" in default or re.match(r"-?0[xXbBoO]", default):
                return (int_val,)
            # A source default of 0 or 1 supports those two trial choices,
            # but no arbitrary negative or greater-than-one neighbor.
            # This is a proposal limit, not a claimed legal-value interval.
            if int_val in (0, 1):
                return (0, 1)
            return _adjacent_window(int_val)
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
    """Extract range bounds from a type specifier like [7:0].

    HDL packed width describes representation width, not a legal
    parameter-value interval.  Return unknown bounds unless we can
    safely infer the selected parameter's scalar type from evidence
    other than the packed width itself.
    """
    if value_type == "range":
        return None, None, None
    if value_type != "int":
        return None, None, None
    # For plain int type without a packed-width specifier, leave
    # bounds unknown so we do not invent an interval.
    return None, None, None


def infer_sv_domain_evidence(
    source_files: Iterable[str],
    *,
    repo_root: str | None = None,
    top_name: str | None = None,
    family: str = "sv",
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
    family:
        The actual catalog/core family name.  Must be a non-empty string.

    Returns
    -------
    SvDomainResult
        Ordered evidence list and the effective source order.
    """
    if not family:
        raise ValueError("family must be a non-empty string")

    selected_files = tuple(source_files)
    ledger = extract_sv_parameters(selected_files, repo_root=repo_root)

    # Fail closed on duplicate top declarations across files.
    if top_name is not None:
        _check_duplicate_top(ledger, top_name)

    # Honor selected-source order: preserve unique files in order.
    seen: set[str] = set()
    effective_order: list[str] = []
    root = Path(repo_root).resolve() if repo_root is not None else None
    for file_path in selected_files:
        path = Path(file_path)
        path = (root / path).resolve() if root is not None else path.resolve()
        path_text = str(path)
        if path_text not in seen:
            seen.add(path_text)
            effective_order.append(path_text)
    effective_order = tuple(effective_order)

    declarations: list[ParameterDeclaration]
    if top_name is not None:
        declarations = _filter_for_top(ledger, top_name)
    else:
        declarations = list(ledger.declarations)

    evidence_list: list[DomainEvidence] = []

    for decl in declarations:
        value_type, reason = _infer_value_type(decl)
        unavailable = decl.disposition == "unavailable"

        # Build evidence_ref from source location
        evidence_ref = f"{decl.file_path}:{decl.line_no}"

        # Build candidates
        candidates = () if unavailable else _build_candidates(value_type, decl.default, decl.type_text)

        # Build range bounds
        range_min, range_max, range_step = _build_range_bounds(value_type, decl.type_text)

        # The selected top scopes extraction; the binding must match the
        # accepted neutral selected-value projection exactly.
        binding: Mapping[str, object] | None = None
        if top_name is not None and decl.module_name == top_name and not unavailable:
            binding = {"kind": "verilog_top_param", "target": decl.name}

        # Determine disposition
        if value_type in ("bool", "int", "range") and binding is not None:
            disposition = "searchable"
        else:
            disposition = "unknown"
            if reason is None:
                reason = "selected top and binding required for search"

        # Determine domain_kind
        if decl.disposition == "known" and value_type == "int" and candidates:
            domain_kind = "trial_window"
        elif decl.disposition == "known" and value_type == "bool":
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
        if decl.default is not None and decl.disposition == "known" and value_type != "unknown":
            seed_evidence_ref = evidence_ref
            if value_type == "bool":
                seed = decl.default.replace("_", "") in ("1", "'b1", "'B1", "1'b1", "1'B1")
            else:
                seed = _parse_integer_literal(decl.default)

        source_sha = _source_sha256(repo_root, decl.file_path)
        if source_sha is None:
            disposition = "unknown"
            binding = None
            candidates = ()
            seed = None
            seed_evidence_ref = None
            reason = "source unavailable for whole-file digest"

        evidence = DomainEvidence(
            family=family,
            name=decl.name or f"<unavailable:{Path(decl.file_path).name}>",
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
