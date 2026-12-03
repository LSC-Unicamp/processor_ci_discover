"""VHDL generic domain-proposal adapter for Phase 8.

Adapts Phase 7 static generic extraction into Phase 8
:class:`~processor_discover.core.phase8_domain.DomainEvidence` records.

Only the selected entity's generics are emitted.  Each evidence record
carries exact source location (file path + line number) and the source
file's SHA-256 digest so that downstream consumers can verify provenance.

Supported behaviours::

    * Boolean generics propose ``false`` / ``true`` candidates.
    * Integer / natural generics with a compatible literal default use
      that default as a source-backed seed and a small trial window
      centred on the default value.
    * Explicit numeric range bounds are retained only when present in
      the generic's subtype declaration.
    * Unsupported expressions, unresolved types and conflicting
      declarations stay ``unknown`` with a reason.
    * Clearly bound entity generics use binding kind ``vhdl_generic``
      and the actual target name.

Phase 7 defaults are *proposals* only; they are never auto-selected
config facts.  Component generics appearing after an entity declaration
are not attributed to the selected entity.  No enum inference, no GHDL
invocation, no claim of compilation.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from processor_discover.core.phase7_vhdl_parameters import (
    DISPOSITION_KNOWN,
    DISPOSITION_UNKNOWN,
    DISPOSITION_UNSUPPORTED,
    EntityGenerics,
    GenericDeclaration,
    VhdlGenericExtraction,
    extract_vhdl_generics,
    get_generics_for_entity,
)
from processor_discover.core.phase8_domain import DomainEvidence

# ── trial-window helpers ─────────────────────────────────────────────

def _trial_window(value: int, window: int = 1) -> tuple[int, ...]:
    """Return a small ordered trial window centred on *value*.

    The window size is ``2 * window + 1`` elements.  Values are clipped
    to the valid range for ``integer`` / ``natural`` (i.e. 0 minimum)
    so that every element is a valid candidate for unsigned types.
    """
    lo = max(0, value - window)
    hi = value + window
    return tuple(range(lo, hi + 1))


def _trial_window_clamped(value: int, window: int = 1,
                          lo_bound: int | None = None,
                          hi_bound: int | None = None) -> tuple[int, ...]:
    """Return a trial window centred on *value*, clamped to subtype bounds.

    When *lo_bound* is ``None`` (no explicit bound), the default lower
    bound is 0 (natural / positive semantics).  When *hi_bound* is
    ``None`` the upper bound is unbounded.
    """
    effective_lo = lo_bound if lo_bound is not None else 0
    lo = max(effective_lo, value - window)
    hi = value + window
    if hi_bound is not None:
        hi = min(hi_bound, hi)
    return tuple(range(lo, hi + 1))


# ── source SHA-256 ───────────────────────────────────────────────────

def _compute_sha256(path: str) -> str:
    """Return the lowercase hex SHA-256 of a file's contents."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ── subtype-range extraction ────────────────────────────────────────

# Regex that captures an explicit subtype range from a generic type
# declaration, e.g. ``natural range 0 to 255`` or ``integer range -128 to 127``.
_RE_SUBTYPE_RANGE = re.compile(
    r"\brange\s+(-?\d+)\s+to\s+(-?\d+)", re.IGNORECASE
)


def _extract_subtype_range(text: str) -> tuple[int, int] | None:
    """Extract explicit numeric bounds from a subtype declaration.

    Searches *text* for a ``range <lo> to <hi>`` pattern.  Because the
    Phase 7 parser may place the full declaration text (including the
    range) into ``default_text`` when the type regex is too narrow, we
    search both ``written_type`` and ``default_text``.

    Returns ``(min, max)`` or ``None`` when no explicit range is present.
    """
    m = _RE_SUBTYPE_RANGE.search(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


# ── evidence-building helpers ────────────────────────────────────────

def _make_boolean_evidence(
    decl: GenericDeclaration, source_sha: str,
) -> DomainEvidence:
    """Build a DomainEvidence for a Boolean generic."""
    evidence_ref = f"{decl.source_file}:{decl.line_number}"
    candidates: tuple[bool, ...] = (False, True)
    seed: bool | None = None
    if decl.default_text is not None:
        seed = decl.default_text.lower() == "true"
    return DomainEvidence(
        family="vhdl_generic",
        name=decl.generic_name,
        value_type="bool",
        domain_kind="declared",
        disposition="searchable",
        evidence_refs=(evidence_ref,),
        candidates=candidates,
        source_sha256=source_sha,
        binding={"kind": "vhdl_generic", "target": decl.generic_name},
        seed=seed,
        seed_evidence_ref=evidence_ref,
    )


def _extract_default_from_full_text(default_text: str) -> int | None:
    """Extract a literal integer default from a full declaration text.

    When the Phase 7 parser cannot match a subtype range, the full
    declaration (e.g. ``"natural range 0 to 255 := 128"``) ends up in
    ``default_text``.  This function looks for ``:= <literal>`` to
    recover the default value.
    """
    m = re.search(r":=\s*(.+?)\s*$", default_text)
    if m:
        raw = m.group(1).strip()
        try:
            return int(raw)
        except (ValueError, TypeError):
            pass
    return None


def _make_integer_evidence(
    decl: GenericDeclaration, source_sha: str,
) -> DomainEvidence:
    """Build a DomainEvidence for an integer/natural/positive generic."""
    evidence_ref = f"{decl.source_file}:{decl.line_number}"

    # When the Phase 7 disposition is unknown (identifier reference), the
    # parser could not interpret the default — treat as unknown.
    # When disposition is unsupported, the parser may have encountered a
    # subtype range (e.g. "natural range 0 to 255") which it marks as
    # unsupported, but the default value may still be extractable.
    if decl.disposition == DISPOSITION_UNKNOWN:
        return _make_unknown_evidence(decl, source_sha)

    # Try to extract an integer default.  When disposition is unsupported
    # due to a subtype range, the default_text may contain the full
    # declaration (e.g. "natural range 0 to 255 := 128").
    default_val: int | None = None
    seed: int | None = None

    if decl.default_text is not None:
        try:
            default_val = int(decl.default_text)
        except (ValueError, TypeError):
            # Parser may have placed the full declaration in default_text.
            # Try to extract the literal after " := ".
            default_val = _extract_default_from_full_text(decl.default_text)
            # If still None, the default value is an unsupported expression
            # (e.g. "(others => '0')") — treat as unknown.
            if default_val is None:
                return _make_unknown_evidence(decl, source_sha)
        seed = default_val

    # Check subtype range bounds — search both written_type and
    # default_text because the Phase 7 parser may place the full
    # declaration (e.g. "natural range 0 to 255 := 128") into
    # default_text when the type regex is too narrow.
    subtype_range: tuple[int, int] | None = _extract_subtype_range(
        decl.written_type
    )
    if subtype_range is None and decl.default_text is not None:
        subtype_range = _extract_subtype_range(decl.default_text)

    if seed is not None and subtype_range is not None:
        range_min, range_max = subtype_range
        candidates = _trial_window_clamped(
            seed, window=1, lo_bound=range_min, hi_bound=range_max,
        )
        return DomainEvidence(
            family="vhdl_generic",
            name=decl.generic_name,
            value_type="range",
            domain_kind="declared",
            disposition="searchable",
            evidence_refs=(evidence_ref,),
            candidates=candidates,
            source_sha256=source_sha,
            binding={"kind": "vhdl_generic", "target": decl.generic_name},
            seed=seed,
            seed_evidence_ref=evidence_ref,
            range_min=range_min,
            range_max=range_max,
        )

    if seed is not None:
        candidates = _trial_window(seed)
        return DomainEvidence(
            family="vhdl_generic",
            name=decl.generic_name,
            value_type="int",
            domain_kind="declared",
            disposition="searchable",
            evidence_refs=(evidence_ref,),
            candidates=candidates,
            source_sha256=source_sha,
            binding={"kind": "vhdl_generic", "target": decl.generic_name},
            seed=seed,
            seed_evidence_ref=evidence_ref,
        )

    # No default → known declaration, no seed.
    return DomainEvidence(
        family="vhdl_generic",
        name=decl.generic_name,
        value_type="int",
        domain_kind="declared",
        disposition="searchable",
        evidence_refs=(evidence_ref,),
        source_sha256=source_sha,
        binding={"kind": "vhdl_generic", "target": decl.generic_name},
        reason="no default value; declaration present but seed unavailable",
    )


def _make_unknown_evidence(
    decl: GenericDeclaration, source_sha: str,
) -> DomainEvidence:
    """Build a DomainEvidence for an unsupported / unknown generic."""
    evidence_ref = f"{decl.source_file}:{decl.line_number}"
    reason_parts: list[str] = []

    if decl.disposition == DISPOSITION_UNSUPPORTED:
        reason_parts.append("unsupported syntax")
    elif decl.disposition == DISPOSITION_UNKNOWN:
        reason_parts.append("unresolved default")
    else:
        reason_parts.append("cannot interpret")

    if decl.written_type and decl.written_type != "unknown":
        reason_parts.append(f"type '{decl.written_type}'")

    return DomainEvidence(
        family="vhdl_generic",
        name=decl.generic_name,
        value_type="unknown",
        domain_kind="unknown",
        disposition="unknown",
        evidence_refs=(evidence_ref,),
        source_sha256=source_sha,
        reason="; ".join(reason_parts),
    )


def _resolve_effective_type(decl: GenericDeclaration) -> str:
    """Return the effective type for routing decisions.

    The Phase 7 parser may set ``written_type`` to ``"unknown"`` when it
    encounters a subtype range (e.g. ``natural range 0 to 255``).  In
    that case we extract the actual type from the full default text.
    """
    type_lower = decl.written_type.lower()
    if type_lower in ("integer", "natural", "positive", "boolean"):
        return type_lower
    # Parser fell back to "unknown" — try to recover the real type from
    # the default_text which contains the full declaration line.
    if decl.default_text is not None:
        # default_text may look like: "natural range 0 to 255 := 128"
        # or "COUNT : natural range 0 to 255 := 128"
        for candidate in ("integer", "natural", "positive", "boolean"):
            # Match the type keyword when it appears before "range" or
            # before ":=" or at end of the text.
            pattern = rf"\b{candidate}\b"
            if re.search(pattern, decl.default_text, re.IGNORECASE):
                return candidate
    return type_lower


def _build_evidence_for_generic(
    decl: GenericDeclaration, source_sha: str,
) -> DomainEvidence:
    """Route a single GenericDeclaration into the correct DomainEvidence."""
    type_lower = _resolve_effective_type(decl)

    if type_lower == "boolean":
        return _make_boolean_evidence(decl, source_sha)

    if type_lower in ("integer", "natural", "positive"):
        return _make_integer_evidence(decl, source_sha)

    # All other types → unknown with reason.
    return _make_unknown_evidence(decl, source_sha)


# ── public API ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class VhdlDomainProposal:
    """A single domain-proposal record for one VHDL generic.

    Attributes
        evidence:  The Phase 8 :class:`DomainEvidence` record.
        source_file:  Path to the VHDL source file.
        line_number:  1-based line of the generic declaration.
    """

    evidence: DomainEvidence
    source_file: str
    line_number: int

    def to_dict(self) -> dict:
        return {
            "evidence": self.evidence.to_dict(),
            "source_file": self.source_file,
            "line_number": self.line_number,
        }


@dataclass(frozen=True)
class VhdlDomainProposals:
    """Ordered collection of domain proposals for one entity.

    Attributes
        entity_name:  The VHDL entity name.
        proposals:    Ordered list of :class:`VhdlDomainProposal` records.
        source_file:  The file containing the entity.
        source_sha256:  SHA-256 of the source file.
    """

    entity_name: str
    proposals: tuple[VhdlDomainProposal, ...]
    source_file: str
    source_sha256: str

    def to_dict(self) -> dict:
        return {
            "entity_name": self.entity_name,
            "proposals": [p.to_dict() for p in self.proposals],
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
        }


def build_vhdl_domain_proposals(
    file_paths: Iterable[str | Path],
    entity_name: str,
) -> VhdlDomainProposals:
    """Build Phase 8 domain proposals for a single VHDL entity.

    Extracts generic declarations from the given files, filters to the
    named entity, and produces ordered :class:`DomainEvidence` records.

    Parameters
        file_paths:  Iterable of VHDL source file paths.
        entity_name: Exact entity identifier to extract generics for.

    Returns
        A :class:`VhdlDomainProposals` containing one proposal per generic.

    Raises
        FileNotFoundError: if any file path does not exist.
    """
    extraction: VhdlGenericExtraction = extract_vhdl_generics(file_paths)
    generics: tuple[GenericDeclaration, ...] = get_generics_for_entity(
        extraction, entity_name
    )

    source_file: str | None = None
    source_sha: str | None = None

    if generics:
        source_file = generics[0].source_file
        source_sha = _compute_sha256(source_file)

    proposals: list[VhdlDomainProposal] = []
    for decl in generics:
        evidence = _build_evidence_for_generic(decl, source_sha or "")
        proposals.append(VhdlDomainProposal(
            evidence=evidence,
            source_file=decl.source_file,
            line_number=decl.line_number,
        ))

    return VhdlDomainProposals(
        entity_name=entity_name,
        proposals=tuple(proposals),
        source_file=source_file or "",
        source_sha256=source_sha or "",
    )


def build_vhdl_domain_proposals_for_files(
    file_paths: Iterable[str | Path],
) -> list[VhdlDomainProposals]:
    """Build domain proposals for every entity found in the given files.

    Returns one :class:`VhdlDomainProposals` per distinct entity, in
    source-file order.
    """
    extraction: VhdlGenericExtraction = extract_vhdl_generics(file_paths)
    results: list[VhdlDomainProposals] = []

    for entity in extraction.entities:
        source_sha = _compute_sha256(entity.source_file)
        proposals: list[VhdlDomainProposal] = []
        for decl in entity.generics:
            evidence = _build_evidence_for_generic(decl, source_sha)
            proposals.append(VhdlDomainProposal(
                evidence=evidence,
                source_file=decl.source_file,
                line_number=decl.line_number,
            ))
        results.append(VhdlDomainProposals(
            entity_name=entity.entity_name,
            proposals=tuple(proposals),
            source_file=entity.source_file,
            source_sha256=source_sha,
        ))

    return results
