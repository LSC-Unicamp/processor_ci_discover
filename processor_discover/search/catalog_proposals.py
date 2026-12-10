"""Static DIS-02 catalog and preparation-recipe proposals.

Catalog declarations are preserved as review evidence. Only the approved
neutral projector validates selected values; extraction never executes a recipe.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping

_BINDINGS = {"verilog_top_param", "vhdl_generic", "private_recipe", "top_module"}


@dataclass(frozen=True)
class DeclarationProposal:
    family: str
    name: str
    value_type: str
    default: Any
    default_status: str
    constraints: dict[str, Any]
    binding: dict[str, Any] | None
    source_ref: str | None
    confidence: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RecipeProposal:
    family: str
    language: str
    source_files: tuple[str, ...]
    argv: tuple[str, ...]
    review_state: str
    review_reference: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CatalogProposals:
    declarations: tuple[DeclarationProposal, ...]
    recipes: tuple[RecipeProposal, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"declarations": [d.to_dict() for d in self.declarations],
                "recipes": [r.to_dict() for r in self.recipes]}


def extract_catalog_proposals(
    catalogs: Mapping[str, Mapping[str, Any]], *,
    recipes: Iterable[Mapping[str, Any]] = (),
) -> CatalogProposals:
    """Retain every declaration and its exact catalog evidence, without I/O.

    Missing application stays catalog-only. An unknown application or malformed
    declaration fails the proposal instead of silently losing an audited row.
    """
    declarations: list[DeclarationProposal] = []
    for family, catalog in catalogs.items():
        entries = catalog.get("parameters")
        if not family or not isinstance(entries, list):
            raise ValueError("catalog family and parameters array required")
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
                raise ValueError("unnamed or malformed catalog declaration")
            name = entry["name"]
            if name in seen:
                raise ValueError(f"duplicate catalog declaration: {family}.{name}")
            seen.add(name)
            application = entry.get("application")
            if application is not None:
                if not isinstance(application, dict) or application.get("kind") not in _BINDINGS:
                    raise ValueError(f"unsupported binding: {family}.{name}")
                application = dict(application)
            default_status = ("omitted" if "default" not in entry else
                              "unknown" if entry["default"] is None else "known")
            declarations.append(DeclarationProposal(
                family=family, name=name, value_type=entry.get("type", "unknown"),
                default=entry.get("default"), default_status=default_status,
                constraints={key: entry[key] for key in ("min", "max", "step", "values")
                             if key in entry}, binding=application,
                source_ref=entry.get("source_ref"),
                confidence=entry.get("confidence", "unknown"),
            ))
    proposals: list[RecipeProposal] = []
    for recipe in recipes:
        language = recipe.get("language")
        if language not in {"chisel", "bluespec"}:
            raise ValueError("unsupported preparation recipe language")
        source_files = recipe.get("source_files", ())
        argv = recipe.get("argv", ())
        if (not isinstance(source_files, (list, tuple)) or
                not all(isinstance(value, str) for value in source_files) or
                not isinstance(argv, (list, tuple)) or
                not all(isinstance(value, str) for value in argv)):
            raise ValueError("recipe files and argv must be ordered strings")
        review_reference = recipe.get("review_reference")
        proposals.append(RecipeProposal(
            family=recipe.get("family", ""), language=language,
            source_files=tuple(source_files), argv=tuple(argv),
            review_state="reviewed" if review_reference else "unreviewed",
            review_reference=review_reference,
        ))
    return CatalogProposals(tuple(declarations), tuple(proposals))


def project_selected_binding(
    *, family: str, selected_values: dict[str, Any],
    catalog: dict[str, Any], original_top: str,
) -> dict[str, Any]:
    """Delegate typed selection to CFG-01, or report unavailable explicitly."""
    try:
        from processor_ci_configuration_contracts import project_selected_values
    except ImportError as exc:
        return {"status": "unavailable", "reason": f"neutral_contract_unavailable: {exc}"}
    projection = project_selected_values(
        family=family, selected_values=selected_values,
        catalog=catalog, original_top=original_top)
    return {"status": "projected", "projection": projection}
