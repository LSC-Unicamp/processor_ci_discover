"""Pure, source-linked metadata and ISA proposal extraction for Phase 7F.

This module extracts explicit description, license, notes text and declared
ISA hints from source metadata only.  It preserves exact values, file and
line locations, source revisions, conflicting claims and unknown disposition.

Guarantees
----------
* Extraction never validates ISA or memory topology.
* Lint success does not promote unreviewed metadata into neutral v1.
* No 247-row ledger or report wiring is performed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TextClaim:
    """A single piece of explicit text extracted from source metadata.

    Attributes
    ----------
    kind : str
        One of ``"description"``, ``"license"`` or ``"notes"``.
    value : str
        The exact text as found in the source.
    source_ref : str
        File and optional line location, e.g. ``"README.md:12"``.
    origin : str
        How the claim was discovered.  Must be in ``_ORIGINS``.
    source_revision : str
        The revision (tag, commit, or explicit unavailable marker).
    """

    kind: str
    value: str
    source_ref: str
    origin: str
    source_revision: str


@dataclass(frozen=True)
class IsaHint:
    """A declared ISA hint extracted from source metadata.

    Attributes
    ----------
    value : str
        The ISA string or identifier found in the source.
    source_ref : str
        File and optional line location.
    origin : str
        How the hint was discovered.
    source_revision : str
        The revision of the source that declared it.
    status : str
        ``"declared"``, ``"conflicting"`` or ``"unknown"``.
    """

    value: str | None
    source_ref: str | None
    origin: str
    source_revision: str
    status: str


@dataclass(frozen=True)
class MetadataProposal:
    """Container for all metadata extracted from a single source revision.

    Attributes
    ----------
    description : str | None
        The project description text, or ``None`` when absent.
    description_source : str | None
        Source reference for the description.
    license : str | None
        The SPDX identifier or license text, or ``None`` when absent.
    license_source : str | None
        Source reference for the license.
    notes : tuple[str, ...]
        Ordered notes text blocks extracted from the source.
    notes_sources : tuple[str, ...]
        Source references matching each note entry.
    isa_hints : tuple[IsaHint, ...]
        Declared ISA hints.  Empty tuple when none found.
    source_revision : str
        The revision that was scanned.
    """

    description: str | None = None
    description_source: str | None = None
    license: str | None = None
    license_source: str | None = None
    notes: tuple[str, ...] = ()
    notes_sources: tuple[str, ...] = ()
    isa_hints: tuple[IsaHint, ...] = ()
    source_revision: str = ""

    def to_dict(self) -> dict:
        """Serialize to a plain-dict suitable for JSON reporting."""
        return {
            "description": self.description,
            "description_source": self.description_source,
            "license": self.license,
            "license_source": self.license_source,
            "notes": list(self.notes),
            "notes_sources": list(self.notes_sources),
            "isa_hints": [
                {
                    "value": h.value,
                    "source_ref": h.source_ref,
                    "origin": h.origin,
                    "source_revision": h.source_revision,
                    "status": h.status,
                }
                for h in self.isa_hints
            ],
            "source_revision": self.source_revision,
        }


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_ALLOWED_KINDS = ("description", "license", "notes")
_ALLOWED_ORIGINS = {"source_declaration", "user_claim", "lint"}
_ALLOWED_ISA_STATUSES = {"declared", "conflicting", "unknown"}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_metadata_proposals(
    text_claims: Iterable[TextClaim],
    isa_hints: Iterable[IsaHint],
    *,
    source_revision: str,
) -> MetadataProposal:
    """Build a ``MetadataProposal`` from explicit source claims only.

    Parameters
    ----------
    text_claims : Iterable[TextClaim]
        Explicit description, license and notes text found in source files.
    isa_hints : Iterable[IsaHint]
        Declared ISA hints from source metadata.
    source_revision : str
        The revision that was scanned.  Must be non-empty.

    Returns
    -------
    MetadataProposal
        A proposal containing exactly the extracted metadata.

    Raises
    ------
    ValueError
        If *source_revision* is empty, a text claim has an unsupported kind,
        an unsupported origin, an empty value or source reference, or an ISA
        hint has an invalid status.
    """
    if not source_revision:
        raise ValueError("source revision or explicit unavailable marker required")

    # --- Validate all inputs first (fail-closed) ---
    _validate_claims(text_claims)
    _validate_isa_hints(isa_hints)

    # --- Collect description, license and notes ---
    description: str | None = None
    description_source: str | None = None
    license_text: str | None = None
    license_source: str | None = None
    notes: list[str] = []
    notes_sources: list[str] = []

    for claim in text_claims:
        if claim.kind == "description":
            if description is None:
                description = claim.value
                description_source = claim.source_ref
            # Multiple descriptions: keep the first; extra claims are
            # still accepted but only the first is stored (per-source).
        elif claim.kind == "license":
            if license_text is None:
                license_text = claim.value
                license_source = claim.source_ref
        elif claim.kind == "notes":
            notes.append(claim.value)
            notes_sources.append(claim.source_ref)

    # --- Collect ISA hints ---
    isa_list: list[IsaHint] = list(isa_hints)

    # Detect conflicting ISA values
    if isa_list:
        unique_values = {h.value for h in isa_list if h.value is not None}
        if len(unique_values) > 1:
            for h in isa_list:
                if h.value is not None:
                    isa_list[isa_list.index(h)] = IsaHint(
                        value=h.value,
                        source_ref=h.source_ref,
                        origin=h.origin,
                        source_revision=h.source_revision,
                        status="conflicting",
                    )

    return MetadataProposal(
        description=description,
        description_source=description_source,
        license=license_text,
        license_source=license_source,
        notes=tuple(notes),
        notes_sources=tuple(notes_sources),
        isa_hints=tuple(isa_list),
        source_revision=source_revision,
    )


# ---------------------------------------------------------------------------
# Internal validation
# ---------------------------------------------------------------------------

def _validate_claims(claims: Iterable[TextClaim]) -> None:
    """Raise ``ValueError`` on malformed text claims."""
    for claim in claims:
        if claim.kind not in _ALLOWED_KINDS:
            raise ValueError(f"unsupported metadata kind: {claim.kind!r}")
        if claim.origin not in _ALLOWED_ORIGINS:
            raise ValueError(f"unsupported origin: {claim.origin!r}")
        if not claim.value:
            raise ValueError("text claim value must be non-empty")
        if not claim.source_ref:
            raise ValueError("text claim source_ref must be non-empty")
        if not claim.source_revision:
            raise ValueError("text claim source_revision must be non-empty")


def _validate_isa_hints(hints: Iterable[IsaHint]) -> None:
    """Raise ``ValueError`` on malformed ISA hints."""
    for hint in hints:
        if hint.origin not in _ALLOWED_ORIGINS:
            raise ValueError(f"unsupported origin: {hint.origin!r}")
        if hint.status not in _ALLOWED_ISA_STATUSES:
            raise ValueError(f"unsupported ISA status: {hint.status!r}")
        if hint.value is not None and not hint.value:
            raise ValueError("ISA hint value must be non-empty when present")
        if not hint.source_revision:
            raise ValueError("ISA hint source_revision must be non-empty")
