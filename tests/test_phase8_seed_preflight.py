"""Focused no-tool seed and constraint checks for Phase 8D."""

from copy import deepcopy
from dataclasses import replace

import pytest

pytest.importorskip("processor_ci_configuration_contracts")

from processor_discover.core.phase8_domain import DomainEvidence
from processor_discover.core.phase8_seed_preflight import (
    IncompatibleCombination, ReviewedPreset, preflight_seed,
)


def domain(name="WIDTH", *, kind="declared", seed=8, value_type="range",
           binding=None, minimum=0, maximum=16, step=2):
    return DomainEvidence(
        family="cpu", name=name, value_type=value_type, domain_kind=kind,
        disposition="searchable", evidence_refs=(f"rtl:{name}",),
        binding=binding or {"kind": "verilog_top_param", "target": name},
        seed=seed, seed_evidence_ref=f"rtl:{name}" if seed is not None else None,
        range_min=minimum if value_type in {"int", "range"} else None,
        range_max=maximum if value_type in {"int", "range"} else None,
        range_step=step if value_type in {"int", "range"} else None,
    )


def catalog(*specs):
    return {"parameters": list(specs) or [{
        "name": "WIDTH", "type": "range", "min": 0, "max": 16, "step": 2,
        "default": 8, "application": {"kind": "verilog_top_param", "target": "WIDTH"},
    }]}


def check(domains=None, selected=None, preset=None, rules=(), cat=None):
    kwargs = {}
    if selected is not None:
        kwargs["explicit_selected_values"] = selected
    return preflight_seed(domains if domains is not None else [domain()],
                          family="cpu", catalog=cat if cat is not None else catalog(),
                          original_top="Cpu", reviewed_preset=preset,
                          incompatible_combinations=rules, **kwargs)


def test_source_backed_seed_and_provenance():
    result = check()
    assert result.status == "ready"
    assert result.selected_values == {"WIDTH": 8}
    assert result.provenance == {"WIDTH": "rtl:WIDTH"}
    assert result.origin == "source_declared"
    assert result.projection["verilog_params"] == {"WIDTH": "8"}


def test_reviewed_preset_and_explicit_typed_seed():
    no_seed = [domain(seed=None)]
    preset = ReviewedPreset("small", {"WIDTH": 4}, "review:small")
    reviewed = check(no_seed, preset=preset)
    assert reviewed.selected_values == {"WIDTH": 4}
    assert reviewed.provenance == {"WIDTH": "review:small"}
    assert reviewed.origin == "reviewed_preset"
    explicit = check(no_seed, selected={"WIDTH": 6})
    assert explicit.selected_values == {"WIDTH": 6}
    assert explicit.provenance == {"WIDTH": "explicit_request"}
    assert explicit.origin == "explicit"


def test_catalog_default_never_selected_and_empty_explicit_is_distinct():
    catalog_seed = check([domain(kind="catalog_correlated")])
    assert catalog_seed.blocked.code == "catalog_only_seed"
    missing = check([domain(seed=None)])
    assert missing.blocked.code == "missing_seed"
    empty = check([domain(seed=None)], selected={})
    assert empty.status == "ready"
    assert empty.selected_values == {}
    assert empty.projection["selected_values"] == {}
    assert empty.origin == "explicit"


def test_source_backed_trial_window_seed_requires_matching_digest_evidence():
    evidenced = replace(domain(kind="trial_window"), source_sha256="a" * 64)
    assert check([evidenced]).selected_values == {"WIDTH": 8}
    assert check([domain(kind="trial_window")]).blocked.code == "untrusted_seed"


def test_ambiguous_seed_and_duplicate_domain_block():
    result = check(selected={"WIDTH": 8}, preset=ReviewedPreset("p", {"WIDTH": 8}, "review:p"))
    assert result.blocked.code == "ambiguous_seed"
    assert check([domain(), domain()]).blocked.code == "ambiguous_domain"


@pytest.mark.parametrize("selected,code", [
    ({"WIDTH": True}, "type_conflict"),
    ({"WIDTH": 17}, "range_conflict"),
    ({"WIDTH": 3}, "range_conflict"),
    ({"WIDTH": "8"}, "type_conflict"),
])
def test_type_and_documented_range_conflicts(selected, code):
    assert check(selected=selected).blocked.code == code


def test_neutral_type_and_binding_are_exact():
    bad_type = catalog({"name": "WIDTH", "type": "bool",
                        "application": {"kind": "verilog_top_param", "target": "WIDTH"}})
    assert check(cat=bad_type).blocked.code == "invalid_value"
    bad_binding = catalog({"name": "WIDTH", "type": "range", "min": 0, "max": 16,
                           "application": {"kind": "vhdl_generic", "target": "WIDTH"}})
    assert check(cat=bad_binding).blocked.code == "binding_conflict"


def test_unsupported_binding_and_invalid_catalog_stop_preflight():
    unbound = DomainEvidence("cpu", "WIDTH", "range", "declared", "unsupported",
                             ("rtl:WIDTH",), reason="no supported frontend binding")
    assert check([unbound], selected={"WIDTH": 8}).blocked.code == "unsupported_binding"
    result = preflight_seed([domain()], family="cpu", catalog=None, original_top="Cpu")
    assert result.blocked.code == "invalid_catalog"


def test_conflicting_targets_and_documented_incompatible_pair():
    domains = [domain("A", seed=2), domain("B", seed=4,
               binding={"kind": "verilog_top_param", "target": "A"})]
    cat = catalog(
        {"name": "A", "type": "int", "application": {"kind": "verilog_top_param", "target": "A"}},
        {"name": "B", "type": "int", "application": {"kind": "verilog_top_param", "target": "A"}},
    )
    assert check(domains, cat=cat).blocked.code == "conflicting_binding_target"
    domains[1] = domain("B", seed=4)
    cat["parameters"][1]["application"]["target"] = "B"
    rule = IncompatibleCombination({"A": 2, "B": 4}, "manual:pair")
    blocked = check(domains, cat=cat, rules=(rule,))
    assert blocked.blocked.code == "incompatible_combination"
    assert blocked.blocked.evidence_ref == "manual:pair"
    assert check(domains, cat=cat).status == "ready"  # No inferred universal rule.


def test_inputs_are_unchanged():
    domains = [domain()]
    cat = catalog()
    selected = {"WIDTH": 8}
    rule = IncompatibleCombination({"WIDTH": 8, "OTHER": False}, "manual:conditional")
    before = deepcopy((domains, cat, selected, rule))
    assert check(domains, selected=selected, cat=cat, rules=(rule,)).status == "ready"
    assert (domains, cat, selected, rule) == before
