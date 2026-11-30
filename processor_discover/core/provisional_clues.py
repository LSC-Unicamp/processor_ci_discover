"""Provisional operational clues adapter for DIS-03.

Produces evidence-linked source/top/ISA/clock clue proposals with
revision tracking and honest declared / unknown / conflicting status.

Key invariants
--------------
* RV64 / RV32E / extension declarations remain provisional or
  conflicting; Discover never emits a validated ISA from the
  ``rv32i`` compatibility default.
* Missing clock is reported as **unknown**; no bootstrap value is
  invented.
* No boot / memory / topology / pipeline validation claim is ever
  produced.  Inspector owns operational characterization.
* Clues cite origin, evidence reference and source revision.
* Conflicting RV32E / RV64 / extension evidence is preserved as
  ``conflicting``, never silently resolved.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Clue:
    """A single provisional operational clue.

    Attributes
    ----------
    clue_type : str
        One of ``"source"``, ``"top"``, ``"isa"``, ``"clock"``.
    value : str or None
        The observed or declared value.  ``None`` when the clue is
        absent or explicitly unknown.
    origin : str
        One of:

        * ``"declared"`` — value asserted by source evidence.
        * ``"conflicting"`` — multiple sources disagree.
        * ``"unknown"`` — value is absent or null.

    status : str
        One of:

        * ``"declared"`` — the value is asserted (claim or evidence).
        * ``"conflicting"`` — multiple sources disagree.
        * ``"unknown"`` — value is absent or null.

    evidence_reference : str or None
        Optional reference to the evidence that supports or conflicts
        with the value.  Always ``None`` when there is no evidence.
    source_revision : str or None
        Git revision (or equivalent) of the source that produced the
        clue.  ``None`` when the revision is unavailable.
    """

    clue_type: str
    value: Optional[str] = None
    origin: str = "unknown"
    status: str = "unknown"
    evidence_reference: Optional[str] = None
    source_revision: Optional[str] = None


# ---------------------------------------------------------------------------
# Allowed clue types
# ---------------------------------------------------------------------------

_ALLOWED_CLUE_TYPES: List[str] = ["source", "top", "isa", "clock"]

# ISA variants that may conflict with each other.
_ISA_VARIANTS: List[str] = ["rv32i", "rv32e", "rv64i", "rv32imac", "rv64imac"]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_provisional_clues(
    source_declarations: Optional[Dict[str, Any]] = None,
    top_declarations: Optional[Dict[str, Any]] = None,
    isa_claims: Optional[Dict[str, Any]] = None,
    clock_declaration: Optional[str] = None,
    source_revision: Optional[str] = None,
    evidence_references: Optional[Dict[str, Any]] = None,
) -> List[Clue]:
    """Build a list of provisional operational clues.

    Parameters
    ----------
    source_declarations : dict or None
        Parsed source declarations, keyed by file path.  Values may
        include ``top_module``, ``march``, and other attributes.
    top_declarations : dict or None
        Parsed top-module declarations, keyed by module name.  Values
        may include ``file``, ``ports``, and other attributes.
    isa_claims : dict or None
        ISA-related claims keyed by variant name (e.g. ``"rv32i"``,
        ``"rv64i"``, ``"rv32e"``).  A value of ``None`` means the
        variant is absent; an explicit value means it was observed.
    clock_declaration : str or None
        Observed clock frequency or period string (e.g. ``"50 MHz"``).
        ``None`` means no clock evidence was found.
    source_revision : str or None
        Git revision of the source being analysed.  ``None`` when
        unavailable.
    evidence_references : dict or None
        Optional evidence references keyed by clue type.  Each entry
        is either a string (URI / label) or a mapping with
        ``"reference"`` and optional ``"observed_value"``.

    Returns
    -------
    list[Clue]
        One clue per observed type, ordered by clue type.  Missing
        types are reported as ``unknown``.
    """
    source_declarations = source_declarations or {}
    top_declarations = top_declarations or {}
    isa_claims = isa_claims or {}
    evidence_references = evidence_references or {}

    clues: List[Clue] = []

    # Source clue — derived from source declarations.
    clues.append(
        _build_source_clue(source_declarations, source_revision, evidence_references)
    )

    # Top clue — derived from top declarations.
    clues.append(
        _build_top_clue(top_declarations, source_revision, evidence_references)
    )

    # ISA clue — derived from ISA claims (never from rv32i default).
    clues.append(
        _build_isa_clue(isa_claims, source_revision, evidence_references)
    )

    # Clock clue — missing clock is unknown.
    clues.append(
        _build_clock_clue(clock_declaration, source_revision, evidence_references)
    )

    return clues


def clue_to_dict(clue: Clue) -> Dict[str, Any]:
    """Serialize a single :class:`Clue` to a plain dictionary."""
    return {
        "clue_type": clue.clue_type,
        "value": clue.value,
        "origin": clue.origin,
        "status": clue.status,
        "evidence_reference": clue.evidence_reference,
        "source_revision": clue.source_revision,
    }


def clues_to_dict_list(clues: List[Clue]) -> List[Dict[str, Any]]:
    """Serialize a list of :class:`Clue` instances to dicts."""
    return [clue_to_dict(c) for c in clues]


# ---------------------------------------------------------------------------
# Internal clue builders
# ---------------------------------------------------------------------------

def _build_source_clue(
    source_declarations: Dict[str, Any],
    source_revision: Optional[str],
    evidence_references: Dict[str, Any],
) -> Clue:
    """Build the source clue from source declarations.

    When source declarations are present the clue is declared with the
    count of sources; when absent it is unknown.
    """
    ref = _resolve_ref("source", evidence_references)

    if source_declarations:
        # Use the number of source files as the value.
        value = str(len(source_declarations))
        origin = "declared"
        status = "declared"
    else:
        value = None
        origin = "unknown"
        status = "unknown"

    return Clue(
        clue_type="source",
        value=value,
        origin=origin,
        status=status,
        evidence_reference=ref,
        source_revision=source_revision,
    )


def _build_top_clue(
    top_declarations: Dict[str, Any],
    source_revision: Optional[str],
    evidence_references: Dict[str, Any],
) -> Clue:
    """Build the top clue from top declarations.

    When top declarations are present the clue is declared with the
    top module name; when absent it is unknown.
    """
    ref = _resolve_ref("top", evidence_references)

    if top_declarations:
        # Use the first top module name (sorted for determinism).
        value = sorted(top_declarations.keys())[0]
        origin = "declared"
        status = "declared"
    else:
        value = None
        origin = "unknown"
        status = "unknown"

    return Clue(
        clue_type="top",
        value=value,
        origin=origin,
        status=status,
        evidence_reference=ref,
        source_revision=source_revision,
    )


def _build_isa_clue(
    isa_claims: Dict[str, Any],
    source_revision: Optional[str],
    evidence_references: Dict[str, Any],
) -> Clue:
    """Build the ISA clue from ISA claims.

    Never derives a validated ISA from the ``rv32i`` compatibility
    default.  Conflicting ISA variants (RV32E / RV64 / extensions)
    remain ``conflicting``.

    Rules
    -----
    * If exactly one ISA variant is observed and non-conflicting,
      status is ``declared`` with that value.
    * If multiple variants are present, status is ``conflicting`` and
      value is a sorted comma-separated list of all observed variants.
    * If no variant is observed, status is ``unknown`` (not
      ``rv32i`` default).
    * Extensions (e.g. ``rv32imac``) are treated as distinct from
      base variants (``rv32i`` / ``rv32e``).
    """
    ref = _resolve_ref("isa", evidence_references)

    # Collect observed variants: only keys whose value is truthy.
    observed: List[str] = sorted(
        name for name, val in isa_claims.items() if val
    )

    if not observed:
        # No ISA evidence — unknown, NOT rv32i default.
        return Clue(
            clue_type="isa",
            value=None,
            origin="unknown",
            status="unknown",
            evidence_reference=ref,
            source_revision=source_revision,
        )

    if len(observed) == 1:
        # Single variant — declared.
        return Clue(
            clue_type="isa",
            value=observed[0],
            origin="declared",
            status="declared",
            evidence_reference=ref,
            source_revision=source_revision,
        )

    # Multiple variants — conflicting.
    value = ",".join(observed)
    return Clue(
        clue_type="isa",
        value=value,
        origin="conflicting",
        status="conflicting",
        evidence_reference=ref,
        source_revision=source_revision,
    )


def _build_clock_clue(
    clock_declaration: Optional[str],
    source_revision: Optional[str],
    evidence_references: Dict[str, Any],
) -> Clue:
    """Build the clock clue.

    Missing clock is **unknown**; no bootstrap value is invented.
    """
    ref = _resolve_ref("clock", evidence_references)

    if clock_declaration:
        return Clue(
            clue_type="clock",
            value=clock_declaration,
            origin="declared",
            status="declared",
            evidence_reference=ref,
            source_revision=source_revision,
        )

    return Clue(
        clue_type="clock",
        value=None,
        origin="unknown",
        status="unknown",
        evidence_reference=ref,
        source_revision=source_revision,
    )


def _resolve_ref(
    clue_type: str,
    evidence_references: Dict[str, Any],
) -> Optional[str]:
    """Extract the evidence reference string for a clue type.

    Parameters
    ----------
    clue_type : str
        One of the allowed clue types.
    evidence_references : dict
        Evidence references keyed by clue type.

    Returns
    -------
    str or None
        The reference string, or ``None`` when absent.
    """
    if clue_type not in evidence_references:
        return None

    entry = evidence_references[clue_type]
    if isinstance(entry, dict):
        return entry.get("reference")
    return entry


def validate_clue_types(clues: List[Clue]) -> List[str]:
    """Return a list of invalid clue types found in *clues*.

    Used by integration code to validate before report insertion.
    """
    invalid: List[str] = []
    for clue in clues:
        if clue.clue_type not in _ALLOWED_CLUE_TYPES:
            invalid.append(clue.clue_type)
    return invalid


# ---------------------------------------------------------------------------
# Convenience: build from a flat config dict (schema 2.0)
# ---------------------------------------------------------------------------

def clues_from_config(
    config: Dict[str, Any],
    source_revision: Optional[str] = None,
) -> List[Clue]:
    """Build provisional clues from a flat config dict.

    This is a convenience adapter for callers that only have the final
    config dict and need to extract provisional clues from it.

    Parameters
    ----------
    config : dict
        Flat config dictionary (schema 2.0).  May contain ``march``
        (ISA), ``top_module``, and ``source_files`` keys.
    source_revision : str or None
        Git revision of the source.

    Returns
    -------
    list[Clue]
        Provisional clues derived from the config.
    """
    source_declarations: Dict[str, Any] = {}
    if "source_files" in config and config["source_files"]:
        for f in config["source_files"]:
            source_declarations[f] = {"top_module": config.get("top_module", "")}

    top_declarations: Dict[str, Any] = {}
    top_mod = config.get("top_module")
    if top_mod:
        top_declarations[top_mod] = {"file": config.get("source_files", [""])[0] if config.get("source_files") else None}

    isa_claims: Dict[str, Any] = {}
    march = config.get("march")
    if march:
        isa_claims[march] = True

    clock_decl = config.get("clock", None)

    return build_provisional_clues(
        source_declarations=source_declarations,
        top_declarations=top_declarations,
        isa_claims=isa_claims,
        clock_declaration=clock_decl,
        source_revision=source_revision,
    )


__all__ = [
    "Clue",
    "build_provisional_clues",
    "clue_to_dict",
    "clues_to_dict_list",
    "validate_clue_types",
    "clues_from_config",
    "_ALLOWED_CLUE_TYPES",
    "_ISA_VARIANTS",
]
