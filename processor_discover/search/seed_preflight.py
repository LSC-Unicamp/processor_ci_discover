"""Pure seed selection and documented constraint preflight.

Only a source declaration, a reviewed preset, or an explicit typed request may
select values. Catalog defaults are never promoted into a seed. This module
does not execute a compiler, infer restrictions from compiler failures, or
publish a configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from processor_discover.search.domain import DomainEvidence, Scalar


@dataclass(frozen=True)
class ReviewedPreset:
    preset_id: str
    selected_values: Mapping[str, Scalar]
    evidence_ref: str


@dataclass(frozen=True)
class IncompatibleCombination:
    """An authored restriction on one exact combination of two or more values."""

    choices: Mapping[str, Scalar]
    evidence_ref: str


@dataclass(frozen=True)
class SeedBlock:
    code: str
    detail: str
    names: tuple[str, ...] = ()
    evidence_ref: str | None = None


@dataclass(frozen=True)
class SeedPreflight:
    status: str
    selected_values: dict[str, Scalar] | None
    provenance: dict[str, str]
    origin: str | None = None
    projection: dict[str, Any] | None = None
    blocked: SeedBlock | None = None


def _blocked(code: str, detail: str, names: tuple[str, ...] = (),
             evidence_ref: str | None = None) -> SeedPreflight:
    return SeedPreflight("blocked", None, {}, blocked=SeedBlock(code, detail, names, evidence_ref))


def _typed(values: Mapping[str, object]) -> bool:
    return all(isinstance(name, str) and bool(name) and type(value) in (bool, int, str)
               for name, value in values.items())


def preflight_seed(
    domains: Sequence[DomainEvidence], *, family: str, catalog: Mapping[str, Any],
    original_top: str, explicit_selected_values: Mapping[str, Scalar] | None = None,
    reviewed_preset: ReviewedPreset | None = None,
    incompatible_combinations: Sequence[IncompatibleCombination] = (),
) -> SeedPreflight:
    """Return a detached seed vector or a structured reason to stop before tools.

    ``explicit_selected_values={}`` is an intentional empty selection. When
    neither authored input is supplied, all searchable declarations need an
    evidenced source seed; catalog-correlated defaults do not qualify.
    Unknown constraints remain unknown unless supplied as documented rules.
    """
    if explicit_selected_values is not None and reviewed_preset is not None:
        return _blocked("ambiguous_seed", "explicit values and reviewed preset both supplied")
    if not isinstance(domains, (list, tuple)) or any(not isinstance(d, DomainEvidence) for d in domains):
        return _blocked("invalid_domain", "ordered DomainEvidence records required")
    if not isinstance(family, str) or not family or not isinstance(original_top, str) or not original_top:
        return _blocked("invalid_context", "family and original top are required")
    if not isinstance(catalog, Mapping):
        return _blocked("invalid_catalog", "accepted neutral family catalog required")
    by_name: dict[str, DomainEvidence] = {}
    for domain in domains:
        if domain.family != family:
            return _blocked("wrong_family", "domain belongs to another family", (domain.name,))
        if domain.name in by_name:
            return _blocked("ambiguous_domain", "duplicate domain declaration", (domain.name,))
        try:
            domain.to_dict()
        except ValueError as exc:
            return _blocked("invalid_domain", str(exc), (domain.name,))
        by_name[domain.name] = domain

    if explicit_selected_values is not None:
        if not isinstance(explicit_selected_values, Mapping) or not _typed(explicit_selected_values):
            return _blocked("invalid_seed", "explicit values require named bool, int or str scalars")
        chosen = dict(explicit_selected_values)
        origin = "explicit"
        provenance = {name: "explicit_request" for name in chosen}
    elif reviewed_preset is not None:
        if (not isinstance(reviewed_preset, ReviewedPreset) or not reviewed_preset.preset_id
                or not reviewed_preset.evidence_ref
                or not isinstance(reviewed_preset.selected_values, Mapping)
                or not _typed(reviewed_preset.selected_values)):
            return _blocked("invalid_preset", "reviewed preset needs identity, evidence and typed values")
        chosen = dict(reviewed_preset.selected_values)
        origin = "reviewed_preset"
        provenance = {name: reviewed_preset.evidence_ref for name in chosen}
    else:
        chosen = {}
        provenance = {}
        origin = "source_declared"
        searchable = [domain for domain in domains if domain.disposition == "searchable"]
        if not searchable:
            return _blocked("missing_seed", "no searchable source declaration")
        for domain in searchable:
            source_seed = (domain.domain_kind == "declared" or
                           (domain.domain_kind == "trial_window" and
                            domain.source_sha256 is not None and
                            domain.seed_evidence_ref in domain.evidence_refs))
            if not source_seed and domain.seed is not None:
                code = "catalog_only_seed" if domain.domain_kind == "catalog_correlated" else "untrusted_seed"
                return _blocked(code, "seed has no source declaration",
                                (domain.name,), domain.seed_evidence_ref)
            if domain.seed is None or not domain.seed_evidence_ref:
                return _blocked("missing_seed", "source declaration has no evidenced seed", (domain.name,))
            chosen[domain.name] = domain.seed
            provenance[domain.name] = domain.seed_evidence_ref

    for name, value in chosen.items():
        domain = by_name.get(name)
        if domain is None:
            return _blocked("unknown_domain", "selected name has no domain evidence", (name,))
        if domain.disposition != "searchable" or not domain.binding:
            return _blocked("unsupported_binding", domain.reason or "parameter is not searchable", (name,))
        valid_type = (type(value) is bool if domain.value_type == "bool" else
                      type(value) is int if domain.value_type in {"int", "range"} else
                      type(value) in (bool, int, str) if domain.value_type == "enum" else False)
        if not valid_type:
            return _blocked("type_conflict", "value does not match evidenced domain type", (name,))
        if type(value) is int:
            if ((domain.range_min is not None and value < domain.range_min)
                    or (domain.range_max is not None and value > domain.range_max)
                    or (domain.range_step is not None
                        and (value - (domain.range_min or 0)) % domain.range_step)):
                return _blocked("range_conflict", "value violates documented bounds or step", (name,))

    try:
        from processor_ci_configuration_contracts import project_selected_values
    except ImportError:
        return _blocked("neutral_contract_unavailable", "neutral selected-value projector unavailable")
    try:
        projection = project_selected_values(family=family, selected_values=dict(chosen),
                                             catalog=dict(catalog), original_top=original_top)
    except ValueError as exc:
        return _blocked(getattr(exc, "code", "neutral_projection_failed"), str(exc))
    for name, binding in projection["bindings"].items():
        if binding != dict(by_name[name].binding):
            return _blocked("binding_conflict", "domain binding differs from accepted catalog", (name,))
    targets: dict[tuple[str, str], str] = {}
    for name, binding in projection["bindings"].items():
        if binding["kind"] not in {"verilog_top_param", "vhdl_generic"}:
            continue
        target = (binding["kind"], binding["target"])
        if target in targets:
            return _blocked("conflicting_binding_target", "multiple values bind the same target",
                            (targets[target], name))
        targets[target] = name
    for rule in incompatible_combinations:
        if (not isinstance(rule, IncompatibleCombination) or not rule.evidence_ref
                or not isinstance(rule.choices, Mapping) or len(rule.choices) < 2
                or not _typed(rule.choices)):
            return _blocked("invalid_constraint", "documented combination needs evidence and typed choices")
        if all(name in chosen and type(chosen[name]) is type(value) and chosen[name] == value
               for name, value in rule.choices.items()):
            return _blocked("incompatible_combination", "documented combination is incompatible",
                            tuple(rule.choices), rule.evidence_ref)
    return SeedPreflight("ready", dict(chosen), dict(provenance), origin,
                         projection=projection)
