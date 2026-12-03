"""Pure, source-linked metadata and ISA proposal extraction for Phase 7F.

This module extracts explicit description, license, notes text and declared
ISA hints from source metadata only.  It preserves exact values, file and
line locations, source revisions, conflicting claims and unknown disposition.

Guarantees
----------
* Extraction never validates ISA or memory topology.
* Lint success does not promote unreviewed metadata into neutral v1.
* The scanner reads a bounded set of repository metadata files only.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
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
    scope: str = "repository"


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
    text_claims: tuple[TextClaim, ...] = ()

    def to_dict(self) -> dict:
        """Serialize to a plain-dict suitable for JSON reporting."""
        return {
            "description": self.description,
            "description_source": self.description_source,
            "license": self.license,
            "license_source": self.license_source,
            "notes": list(self.notes),
            "notes_sources": list(self.notes_sources),
            "text_claims": [
                {"kind": claim.kind, "value": claim.value,
                 "source_ref": claim.source_ref, "origin": claim.origin,
                 "source_revision": claim.source_revision, "scope": claim.scope}
                for claim in self.text_claims
            ],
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

    # Materialize once: callers may supply generators, and validation must not
    # consume the evidence before the report is built.
    claims = tuple(text_claims)
    hints = tuple(isa_hints)
    _validate_claims(claims)
    _validate_isa_hints(hints)
    if any(claim.source_revision != source_revision for claim in claims) or any(
        hint.source_revision != source_revision for hint in hints
    ):
        raise ValueError("claim source revision differs from scanned revision")

    # --- Collect description, license and notes ---
    description: str | None = None
    description_source: str | None = None
    license_text: str | None = None
    license_source: str | None = None
    notes: list[str] = []
    notes_sources: list[str] = []

    for claim in claims:
        if claim.kind == "description":
            if description is None:
                description = claim.value
                description_source = claim.source_ref
        elif claim.kind == "license" and claim.scope == "repository":
            if license_text is None:
                license_text = claim.value
                license_source = claim.source_ref
        elif claim.kind == "notes":
            notes.append(claim.value)
            notes_sources.append(claim.source_ref)

    # --- Collect ISA hints ---
    isa_list: list[IsaHint] = list(hints)

    # Detect conflicting ISA values
    if isa_list:
        unique_values = {h.value for h in isa_list if h.value is not None}
        if len(unique_values) > 1:
            isa_list = [IsaHint(h.value, h.source_ref, h.origin,
                                h.source_revision, "conflicting")
                        if h.value is not None else h for h in isa_list]

    # Distinct claims stay in text_claims; do not choose one for publication.
    if len({claim.value for claim in claims if claim.kind == "description"}) > 1:
        description = description_source = None
    if len({claim.value for claim in claims if claim.kind == "license" and claim.scope == "repository"}) > 1:
        license_text = license_source = None

    return MetadataProposal(
        description=description,
        description_source=description_source,
        license=license_text,
        license_source=license_source,
        notes=tuple(notes),
        notes_sources=tuple(notes_sources),
        isa_hints=tuple(isa_list),
        source_revision=source_revision,
        text_claims=claims,
    )


_METADATA_FILES = (
    "README.md", "README.rst", "README.txt", "README",
    "LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE", "COPYING",
)
_HDL_SUFFIXES = {".sv", ".v", ".vhd", ".vhdl", ".scala", ".bsv"}
_LABEL = re.compile(r"^\s*(?:[#;/*-]+\s*)?(Description|Notes?|License|ISA)\s*:\s*(\S.*?)(?:\r?\n)?$", re.I)
_SPDX = re.compile(r"SPDX-License-Identifier:\s*(\S[^\r\n]*?)\s*(?:\*/)?\s*$", re.I)


def scan_source_metadata(repo_root: str | Path, source_files: Iterable[str], *,
                         source_revision: str) -> MetadataProposal:
    """Read explicit metadata from root documents and up to 32 selected sources.

    Files larger than 64 KiB, symlinks, and paths outside the checkout are
    skipped. Only the first 200 lines of each file are inspected. Source SPDX
    declarations are file-scoped and cannot populate the repository license.
    """
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError("repository metadata root is unavailable")
    paths: list[Path] = [root / name for name in _METADATA_FILES]
    for raw in list(dict.fromkeys(source_files))[:32]:
        path = Path(raw)
        if path.suffix.lower() in _HDL_SUFFIXES:
            paths.append(root / path)
    claims: list[TextClaim] = []
    hints: list[IsaHint] = []
    seen: set[str] = set()
    for path in paths:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                continue
            resolved = path.resolve()
            relative = resolved.relative_to(root).as_posix()
            if relative in seen:
                continue
            seen.add(relative)
            all_lines = resolved.read_text(encoding="utf-8").splitlines(keepends=True)
            lines = all_lines[:200]
        except (OSError, UnicodeError, ValueError):
            continue
        is_license = path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING"))
        is_source = path.suffix.lower() in _HDL_SUFFIXES
        for number, line in enumerate(lines, 1):
            ref = f"{relative}:{number}"
            spdx = _SPDX.search(line)
            if spdx:
                claims.append(TextClaim("license", spdx.group(1), ref,
                                        "source_declaration", source_revision,
                                        "file" if is_source else "repository"))
            match = _LABEL.match(line)
            if match:
                label, value = match.group(1).lower(), match.group(2)
                if label == "isa":
                    hints.append(IsaHint(value, ref, "source_declaration", source_revision, "declared"))
                elif not is_source:
                    kind = "notes" if label.startswith("note") else label
                    claims.append(TextClaim(kind, value, ref, "source_declaration", source_revision))
        if is_license and len(all_lines) <= 200 and not any(c.kind == "license" and c.source_ref.startswith(f"{relative}:")
                                  for c in claims):
            value = "".join(lines)
            if value:
                claims.append(TextClaim("license", value, f"{relative}:1", "source_declaration", source_revision))
    if not hints:
        hints.append(IsaHint(None, None, "source_declaration", source_revision, "unknown"))
    return extract_metadata_proposals(claims, hints, source_revision=source_revision)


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
        if claim.scope not in {"repository", "file"}:
            raise ValueError("unsupported metadata scope")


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
        if hint.status == "unknown" and hint.value is not None:
            raise ValueError("unknown ISA hint must have no value")
        if hint.status != "unknown" and (hint.value is None or not hint.source_ref):
            raise ValueError("declared ISA hint needs value and source_ref")
