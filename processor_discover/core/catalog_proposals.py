"""Static catalog and recipe proposal extraction — DIS-B / DIS-02 adapter.

This module is a pure, no-execution adapter.  It reads catalog metadata,
pinned HDL source annotations, and generator metadata to produce typed
proposal records: declaration / default / constraint / binding proposals
with source location, confidence, and explicit-unknown defaults, plus
reviewed / unreviewed Chisel and Bluespec preparation-recipe proposals.

It reuses the neutral CFG-01 catalog and typed-binding projection
(`processor_ci_configuration_contracts.parameters.project_selected_values`)
rather than maintaining a private resolver.  When the neutral package is
not available on ``PYTHONPATH`` the adapter emits honest *unavailable*
evidence instead of fabricating results.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceLocation:
    """Where a catalog entry was observed."""

    manifest_path: str
    line: int | None = None
    family: str = ""


@dataclass(frozen=True)
class Constraint:
    """Typed bounds on a catalog declaration."""

    name: str
    constraint_type: str  # "range", "enum", "encoding", "pattern"
    value: Any


@dataclass(frozen=True)
class DeclarationProposal:
    """A single catalog declaration with its type, default and constraints."""

    name: str
    catalog_family: str
    param_type: str  # "int", "bool", "enum", "range", "string", "unknown"
    default: Any  # concrete value or None when unknown
    default_status: str  # "known", "unknown", "omitted"
    constraints: tuple[Constraint, ...] = ()
    source_location: SourceLocation | None = None
    confidence: str = "high"  # "high", "medium", "low", "unavailable"


@dataclass(frozen=True)
class BindingProposal:
    """How a declaration is bound in a specific frontend context."""

    declaration_name: str
    catalog_family: str
    binding_kind: str  # "verilog_top_param", "vhdl_generic",
                       # "generator_input", "top_selector", "catalog_only"
    target: str | None  # parameter/generic name or recipe name
    application: dict[str, Any] = field(default_factory=dict)
    encoding: dict[str, Any] | None = None
    source_location: SourceLocation | None = None
    confidence: str = "high"


@dataclass(frozen=True)
class RecipeProposal:
    """Preparation recipe (Chisel / Bluespec) with review state.

    Recipe proposals carry review state and are never executed during
    extraction.
    """

    recipe_name: str
    catalog_family: str
    language: str  # "chisel" or "bluespec"
    review_state: str  # "reviewed", "unreviewed", "pending"
    source_files: tuple[str, ...] = ()
    build_command: tuple[str, ...] = ()
    generator_inputs: tuple[str, ...] = ()
    source_location: SourceLocation | None = None
    confidence: str = "medium"


@dataclass(frozen=True)
class CatalogProposalSet:
    """Complete proposal set extracted from one or more catalog sources."""

    declarations: tuple[DeclarationProposal, ...]
    bindings: tuple[BindingProposal, ...]
    recipe_proposals: tuple[RecipeProposal, ...]
    summary: dict[str, int]  # counts by category
    neutral_package_available: bool = True


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _constraint_from_spec(spec: dict[str, Any], name: str) -> list[Constraint]:
    """Extract constraint objects from a catalog parameter spec."""
    constraints: list[Constraint] = []
    if "min" in spec or "max" in spec or "step" in spec:
        constraints.append(Constraint(
            name=name,
            constraint_type="range",
            value={k: spec[k] for k in ("min", "max", "step") if k in spec},
        ))
    if "values" in spec and isinstance(spec["values"], list):
        constraints.append(Constraint(
            name=name,
            constraint_type="enum",
            value=spec["values"],
        ))
    if "encoding" in spec and isinstance(spec["encoding"], dict):
        constraints.append(Constraint(
            name=name,
            constraint_type="encoding",
            value=spec["encoding"],
        ))
    return constraints


def _make_location(manifest_path: str, line: int | None, family: str) -> SourceLocation:
    return SourceLocation(manifest_path=manifest_path, line=line, family=family)


# ---------------------------------------------------------------------------
# CFG-01 neutral adapter
# ---------------------------------------------------------------------------


def _try_import_neutral() -> Any:
    """Return the *project_selected_values* callable or None."""
    try:
        from processor_ci_configuration_contracts.parameters import (
            project_selected_values,
        )
        return project_selected_values
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_catalog_proposals(
    catalog_sources: list[dict[str, Any]],
    *,
    manifest_root: str = "",
    recipe_sources: list[dict[str, Any]] | None = None,
) -> CatalogProposalSet:
    """Extract typed declaration/default/constraint/binding proposals.

    Parameters
    ----------
    catalog_sources:
        A list of catalog dictionaries, each conforming to the neutral
        ``processor_ci_configuration_contracts`` catalog schema:
        ``{"family": str, "parameters": [{"name": str, "type": str, ...}, ...]}``.
    manifest_root:
        Base path used for source-location reporting.
    recipe_sources:
        Optional list of generator-metadata entries for Chisel / Bluespec
        preparation recipes.  Each entry must contain at least ``recipe_name``,
        ``language`` ("chisel" or "bluespec"), ``review_state``, and
        ``source_files``.

    Returns
    -------
    CatalogProposalSet with declarations, bindings, and recipe proposals.

    No HDL compiler or generator is executed.  Unknown defaults remain
    explicitly unknown (``default=None``, ``default_status="unknown"``).
    """
    neutral_fn = _try_import_neutral()
    neutral_available = neutral_fn is not None

    all_declarations: list[DeclarationProposal] = []
    all_bindings: list[BindingProposal] = []
    all_recipes: list[RecipeProposal] = []

    for idx, catalog in enumerate(catalog_sources):
        family = catalog.get("family", f"catalog-{idx}")
        manifest_path = catalog.get("manifest_path", manifest_root or f"catalog-{idx}")
        parameters = catalog.get("parameters", [])
        if not isinstance(parameters, list):
            continue

        for param_idx, param in enumerate(parameters):
            if not isinstance(param, dict):
                continue
            name = param.get("name")
            if not name:
                continue

            param_type = param.get("type", "unknown")
            default = param.get("default")
            has_default = "default" in param
            default_status = "known" if has_default and default is not None else (
                "unknown" if has_default and default is None else "omitted"
            )

            constraints = _constraint_from_spec(param, name)
            loc = _make_location(manifest_path, param_idx + 1, family)

            # Confidence: high when neutral package available and type known,
            # medium when neutral is unavailable (catalog data is still valid).
            confidence = "high" if neutral_available and param_type != "unknown" else "medium"

            decl = DeclarationProposal(
                name=name,
                catalog_family=family,
                param_type=param_type,
                default=default,
                default_status=default_status,
                constraints=tuple(constraints),
                source_location=loc,
                confidence=confidence,
            )
            all_declarations.append(decl)

            # Binding proposal from the catalog application spec.
            application = param.get("application")
            if isinstance(application, dict):
                binding_kind = application.get("kind", "catalog_only")
                target = application.get("target") or application.get("recipe")
                encoding = param.get("encoding")

                # Only emit binding proposals for known binding kinds.
                if binding_kind in (
                    "verilog_top_param",
                    "vhdl_generic",
                    "generator_input",
                    "top_selector",
                ):
                    bind = BindingProposal(
                        declaration_name=name,
                        catalog_family=family,
                        binding_kind=binding_kind,
                        target=target,
                        application=application,
                        encoding=encoding,
                        source_location=loc,
                        confidence=confidence,
                    )
                    all_bindings.append(bind)
                else:
                    # catalog_only — still emit a binding record.
                    bind = BindingProposal(
                        declaration_name=name,
                        catalog_family=family,
                        binding_kind="catalog_only",
                        target=None,
                        application=application,
                        encoding=encoding,
                        source_location=loc,
                        confidence=confidence,
                    )
                    all_bindings.append(bind)

    # Recipe proposals from generator metadata.
    for recipe_src in (recipe_sources or []):
        if not isinstance(recipe_src, dict):
            continue
        recipe_name = recipe_src.get("recipe_name")
        language = recipe_src.get("language", "")
        review_state = recipe_src.get("review_state", "unreviewed")
        source_files = recipe_src.get("source_files", [])
        build_command = recipe_src.get("build_command", [])
        generator_inputs = recipe_src.get("generator_inputs", [])

        recipe = RecipeProposal(
            recipe_name=recipe_name or f"recipe-{len(all_recipes)}",
            catalog_family=recipe_src.get("family", "generator"),
            language=language,
            review_state=review_state,
            source_files=tuple(source_files) if isinstance(source_files, list) else (),
            build_command=tuple(build_command) if isinstance(build_command, list) else (),
            generator_inputs=tuple(generator_inputs) if isinstance(generator_inputs, list) else (),
            source_location=_make_location(
                recipe_src.get("manifest_path", manifest_root),
                None,
                recipe_src.get("family", "generator"),
            ),
            confidence="medium",
        )
        all_recipes.append(recipe)

    # Summary counts.
    verilog_bindings = sum(1 for b in all_bindings if b.binding_kind == "verilog_top_param")
    vhdl_bindings = sum(1 for b in all_bindings if b.binding_kind == "vhdl_generic")
    generator_bindings = sum(1 for b in all_bindings if b.binding_kind == "generator_input")
    top_bindings = sum(1 for b in all_bindings if b.binding_kind == "top_selector")
    catalog_only_bindings = sum(1 for b in all_bindings if b.binding_kind == "catalog_only")
    reviewed_recipes = sum(1 for r in all_recipes if r.review_state == "reviewed")
    unreviewed_recipes = sum(1 for r in all_recipes if r.review_state == "unreviewed")

    summary = {
        "total_declarations": len(all_declarations),
        "total_bindings": len(all_bindings),
        "verilog_params": verilog_bindings,
        "vhdl_generics": vhdl_bindings,
        "generator_inputs": generator_bindings,
        "top_selectors": top_bindings,
        "catalog_only": catalog_only_bindings,
        "total_recipe_proposals": len(all_recipes),
        "reviewed_recipes": reviewed_recipes,
        "unreviewed_recipes": unreviewed_recipes,
        "neutral_package_available": neutral_available,
    }

    return CatalogProposalSet(
        declarations=tuple(all_declarations),
        bindings=tuple(all_bindings),
        recipe_proposals=tuple(all_recipes),
        summary=summary,
        neutral_package_available=neutral_available,
    )


def project_binding(
    catalog: dict[str, Any],
    selected_values: dict[str, Any],
    family: str,
    original_top: str,
) -> dict[str, Any] | None:
    """Delegate to CFG-01 *project_selected_values* and return the projection.

    Returns ``None`` when the neutral package is unavailable; the caller
    must handle that as *unavailable* evidence rather than fabrication.
    """
    neutral_fn = _try_import_neutral()
    if neutral_fn is None:
        return None
    return neutral_fn(
        family=family,
        selected_values=selected_values,
        catalog=catalog,
        original_top=original_top,
    )


def catalog_sha256(catalog: dict[str, Any]) -> str:
    """Deterministic SHA-256 of a catalog dictionary."""
    return hashlib.sha256(
        json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def proposal_set_to_dict(proposal_set: CatalogProposalSet) -> dict[str, Any]:
    """Serialize a CatalogProposalSet to a plain dict (JSON-safe)."""

    def _decl_to_dict(d: DeclarationProposal) -> dict[str, Any]:
        result: dict[str, Any] = {
            "name": d.name,
            "catalog_family": d.catalog_family,
            "param_type": d.param_type,
            "default": d.default,
            "default_status": d.default_status,
            "constraints": [
                {"name": c.name, "constraint_type": c.constraint_type, "value": c.value}
                for c in d.constraints
            ],
            "confidence": d.confidence,
        }
        if d.source_location is not None:
            result["source_location"] = {
                "manifest_path": d.source_location.manifest_path,
                "line": d.source_location.line,
                "family": d.source_location.family,
            }
        return result

    def _bind_to_dict(b: BindingProposal) -> dict[str, Any]:
        result: dict[str, Any] = {
            "declaration_name": b.declaration_name,
            "catalog_family": b.catalog_family,
            "binding_kind": b.binding_kind,
            "target": b.target,
            "application": b.application,
            "confidence": b.confidence,
        }
        if b.source_location is not None:
            result["source_location"] = {
                "manifest_path": b.source_location.manifest_path,
                "line": b.source_location.line,
                "family": b.source_location.family,
            }
        if b.encoding is not None:
            result["encoding"] = b.encoding
        return result

    def _recipe_to_dict(r: RecipeProposal) -> dict[str, Any]:
        result: dict[str, Any] = {
            "recipe_name": r.recipe_name,
            "catalog_family": r.catalog_family,
            "language": r.language,
            "review_state": r.review_state,
            "source_files": list(r.source_files),
            "build_command": list(r.build_command),
            "generator_inputs": list(r.generator_inputs),
            "confidence": r.confidence,
        }
        if r.source_location is not None:
            result["source_location"] = {
                "manifest_path": r.source_location.manifest_path,
                "line": r.source_location.line,
                "family": r.source_location.family,
            }
        return result

    return {
        "declarations": [_decl_to_dict(d) for d in proposal_set.declarations],
        "bindings": [_bind_to_dict(b) for b in proposal_set.bindings],
        "recipe_proposals": [_recipe_to_dict(r) for r in proposal_set.recipe_proposals],
        "summary": proposal_set.summary,
        "neutral_package_available": proposal_set.neutral_package_available,
    }
