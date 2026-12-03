"""Phase 7D catalog/generator declaration proposal adapter.

Reads the frozen Phase 7 field ledger and adapts every parameter declaration
row into a typed catalog proposal that preserves source, reference, revision,
and explicit status.  Catalog defaults are proposals only; they never become
``design.selected_values`` without an authored preset or explicit typed
request.  Unbound entries stay unbound.  Unknown VexRiscv defaults remain
unknown.  The neutral contract package is consulted only when present; its
absence is reported honestly as unavailable rather than fabricated.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

# ---------------------------------------------------------------------------
# Ledger constants
# ---------------------------------------------------------------------------

_LEDGER_PATH = Path(__file__).resolve().parents[2] / "docs" / "phase7-field-ledger.json"

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CatalogParameter:
    """One parameter declaration adapted from the Phase 7 field ledger.

    Every field is preserved exactly from the ledger so that downstream
    adapters can inspect source, reference, revision, and status without
    guessing or fabricating values.
    """
    id: str
    family: str
    parameter: str
    data_row: int
    csv_line: int
    status: str
    catalog_type: str
    catalog_default: Any
    default_status: str
    binding_kind: str
    binding_target_or_recipe: str
    discover_catalog_ingest: str
    discover_source_autodetection: str
    discover_selected_value: str
    discover_default_promotion: str
    catalog_source_ref: str
    audit_evidence_references: str
    neutral_path: str
    non_emission_reason: str
    # Derived convenience
    is_unbound: bool
    is_unknown_default: bool
    is_proposal_default: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CatalogParameterLedger:
    """Complete set of adapted parameter declarations from the ledger.

    The ``denominator`` is the fixed 179 declaration count; it must never be
    altered or fabricated at runtime.
    """
    parameters: tuple[CatalogParameter, ...]
    denominator: int
    summary: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "parameters": [p.to_dict() for p in self.parameters],
            "denominator": self.denominator,
            "summary": self.summary,
        }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _load_ledger(path: Path | None = None) -> dict[str, Any]:
    """Read the frozen ledger JSON.

    The caller may override *path* for testing; the default resolves relative
    to this module.
    """
    target = path or _LEDGER_PATH
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise FileNotFoundError(f"phase7-field-ledger.json not found at {target}") from exc
    return json.loads(text)


def adapt_ledger(ledger_path: Path | None = None) -> CatalogParameterLedger:
    """Adapt every ledger parameter row into a typed catalog proposal.

    Returns a :class:`CatalogParameterLedger` containing exactly the 179
    parameter declarations from the frozen ledger.  The denominator is
    preserved at 179 and never fabricated.

    Rules enforced:
    - Catalog defaults are proposals only (``is_proposal_default``).
    - Unbound entries (``binding_kind == "unbound"``) stay unbound.
    - Unknown VexRiscv defaults (``default_status == "unknown_null"``) remain
      unknown and are flagged (``is_unknown_default``).
    - No ``design.selected_values`` are fabricated or auto-selected.
    """
    raw = _load_ledger(ledger_path)
    params: list[CatalogParameter] = []
    summary: dict[str, int] = {}

    for entry in raw["entries"]:
        if entry["source_kind"] != "parameter":
            continue

        inp = entry["input"]
        binding_kind = inp.get("binding_kind", "")
        default_status = inp.get("default_status", "")

        # Catalog default value (may be None/omitted)
        catalog_default_raw = inp.get("catalog_default_json")
        # The ledger stores the default as a JSON-encoded string; parse it.
        if catalog_default_raw is not None:
            try:
                catalog_default = json.loads(catalog_default_raw)
            except (json.JSONDecodeError, TypeError):
                catalog_default = catalog_default_raw
        else:
            catalog_default = None

        is_unbound = binding_kind == "unbound"
        is_unknown_default = default_status == "unknown_null"
        # Catalog default is always a proposal; it only enters selected_values
        # through an explicit authored preset or typed request.
        is_proposal_default = True

        key = entry.get("status", "unknown")
        summary[key] = summary.get(key, 0) + 1

        params.append(CatalogParameter(
            id=entry["id"],
            family=inp["family"],
            parameter=inp["parameter"],
            data_row=entry["data_row"],
            csv_line=entry["csv_line"],
            status=entry["status"],
            catalog_type=inp["catalog_type"],
            catalog_default=catalog_default,
            default_status=default_status,
            binding_kind=binding_kind,
            binding_target_or_recipe=inp["binding_target_or_recipe"],
            discover_catalog_ingest=inp["discover_catalog_ingest"],
            discover_source_autodetection=inp["discover_source_autodetection"],
            discover_selected_value=inp["discover_selected_value"],
            discover_default_promotion=inp["discover_default_promotion"],
            catalog_source_ref=inp["catalog_source_ref"],
            audit_evidence_references=inp["audit_evidence_references"],
            neutral_path=entry["neutral_path"],
            non_emission_reason=entry["non_emission_reason"],
            is_unbound=is_unbound,
            is_unknown_default=is_unknown_default,
            is_proposal_default=is_proposal_default,
        ))

    return CatalogParameterLedger(
        parameters=tuple(params),
        denominator=raw["denominator"]["parameter"],
        summary=summary,
    )


def filter_by_family(
    ledger: CatalogParameterLedger, family: str,
) -> tuple[CatalogParameter, ...]:
    """Return only declarations for the named family."""
    return tuple(p for p in ledger.parameters if p.family == family)


def filter_unbound(ledger: CatalogParameterLedger) -> tuple[CatalogParameter, ...]:
    """Return only unbound declarations (no binding target)."""
    return tuple(p for p in ledger.parameters if p.is_unbound)


def filter_unknown_defaults(
    ledger: CatalogParameterLedger,
) -> tuple[CatalogParameter, ...]:
    """Return only declarations with unknown defaults."""
    return tuple(p for p in ledger.parameters if p.is_unknown_default)


def filter_proposal_defaults(
    ledger: CatalogParameterLedger,
) -> tuple[CatalogParameter, ...]:
    """Return declarations whose catalog default is a proposal only."""
    return tuple(p for p in ledger.parameters if p.is_proposal_default)


def filter_by_status(
    ledger: CatalogParameterLedger, status: str,
) -> tuple[CatalogParameter, ...]:
    """Return only declarations matching the given ledger status."""
    return tuple(p for p in ledger.parameters if p.status == status)


# ---------------------------------------------------------------------------
# Neutral contract projection (when available)
# ---------------------------------------------------------------------------

def project_catalog_parameters(
    ledger: CatalogParameterLedger,
    selected_values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Adapt ledger declarations with an optional neutral-contract projection.

    Returns a dict with:
    - ``denominator``: the fixed 179 count.
    - ``declarations``: every catalog parameter with its full metadata.
    - ``selected``: a mapping of parameter name -> projection result, only for
      parameters whose name appears in *selected_values*.  The neutral
      contract package is consulted; its absence is reported as
      ``unavailable`` rather than fabricated.

    Catalog defaults are **never** automatically promoted to
    ``design.selected_values``.  Only the caller-supplied *selected_values*
    (authored presets or explicit typed choices) are projected.
    """
    selected_values = dict(selected_values) if selected_values else {}

    # Build a lookup: family -> catalog dict for neutral contract calls.
    family_catalogs: dict[str, dict[str, Any]] = {}
    for param in ledger.parameters:
        if param.family not in family_catalogs:
            family_catalogs[param.family] = {"parameters": []}
        family_catalogs[param.family]["parameters"].append({
            "name": param.parameter,
            "type": param.catalog_type,
            "default": param.catalog_default,
            "application": (
                {"kind": param.binding_kind, "target": param.binding_target_or_recipe}
                if param.binding_kind != "unbound"
                else None
            ),
        })

    declarations: list[dict[str, Any]] = []
    selected: dict[str, Any] = {}

    for param in ledger.parameters:
        declarations.append(param.to_dict())

        if param.parameter in selected_values and param.binding_kind != "unbound":
            value = selected_values[param.parameter]
            # Honest unavailable: neutral package absent -> report it.
            try:
                from processor_ci_configuration_contracts import project_selected_values
            except ImportError as exc:
                selected[param.parameter] = {
                    "status": "unavailable",
                    "reason": f"neutral_contract_unavailable: {exc}",
                    "catalog_default": param.catalog_default,
                    "requested_value": value,
                }
                continue

            catalog = family_catalogs.get(param.family, {})
            try:
                projection = project_selected_values(
                    family=param.family,
                    selected_values={param.parameter: value},
                    catalog=catalog,
                    original_top=param.family,
                )
                selected[param.parameter] = {
                    "status": "projected",
                    "projection": projection,
                    "catalog_default": param.catalog_default,
                    "requested_value": value,
                }
            except Exception as exc:
                selected[param.parameter] = {
                    "status": "projection_failed",
                    "reason": str(exc),
                    "catalog_default": param.catalog_default,
                    "requested_value": value,
                }

    return {
        "denominator": ledger.denominator,
        "declarations": declarations,
        "selected": selected,
    }


# ---------------------------------------------------------------------------
# Declaration proposals (re-usable via catalog_proposals)
# ---------------------------------------------------------------------------

def build_declaration_proposals(
    ledger: CatalogParameterLedger,
) -> Sequence[Mapping[str, Any]]:
    """Build declaration proposals compatible with catalog_proposals.

    Each proposal carries the full ledger metadata so that downstream
    adapters can inspect source, reference, revision, and status.  Catalog
    defaults are proposals only; they never become
    ``design.selected_values`` without an authored preset or explicit typed
    request.
    """
    from .catalog_proposals import DeclarationProposal

    proposals: list[DeclarationProposal] = []
    for param in ledger.parameters:
        # Map binding_kind to the accepted binding set.
        if param.binding_kind in ("verilog_top_param", "vhdl_generic", "private_recipe", "top_module"):
            binding: dict[str, Any] | None = {
                "kind": param.binding_kind,
                "target": param.binding_target_or_recipe,
            }
        else:
            # Unbound or other -> no binding.
            binding = None

        proposals.append(DeclarationProposal(
            family=param.family,
            name=param.parameter,
            value_type=param.catalog_type,
            default=param.catalog_default,
            default_status=param.default_status,
            constraints={},
            binding=binding,
            source_ref=param.catalog_source_ref,
            confidence=param.status,
        ))

    return proposals
