"""Focused deterministic Phase 8E neighborhood scheduling checks."""

from copy import deepcopy

import pytest

from processor_discover.core.phase8_domain import DomainEvidence, SearchAttemptEvidence
from processor_discover.core.phase8_search_planner import plan_coordinate_search
from processor_discover.core.phase8_seed_preflight import SeedPreflight


def domain(name, candidates, value_type="int", disposition="searchable"):
    return DomainEvidence("cpu", name, value_type, "trial_window", disposition,
                          (f"rtl:{name}",), tuple(candidates),
                          binding={"kind": "verilog_top_param", "target": name}
                          if disposition == "searchable" else None,
                          reason="unknown domain" if disposition != "searchable" else None)


def evidence(values, outcome="validated", invocation=("real-job",)):
    return SearchAttemptEvidence(0, dict(values), (), outcome, "real-variant",
                                 invocation, None if outcome == "validated" else "compile failed")


def plan(domains=None, seed=None, names=("A", "B"), cap=4, prior=(), anchor=None):
    domains = domains if domains is not None else [domain("A", (1, 2)), domain("B", (1, 2))]
    seed = seed if seed is not None else SeedPreflight("ready", {"A": 0, "B": 0}, {})
    return plan_coordinate_search(domains, seed, names, max_attempts=cap,
                                  prior_attempts=prior, anchor=anchor)


def test_seed_first_then_round_robin_without_cartesian_expansion():
    first = plan()
    assert first.next_choice.selected_values == {"A": 0, "B": 0}
    assert first.next_choice.reason == "seed_requires_validation"
    seed = evidence({"A": 0, "B": 0})
    result = plan(prior=(seed,))
    assert result.next_choice.selected_values == {"A": 1, "B": 0}
    assert [(c.coordinate, c.selected_values) for c in result.untried] == [
        ("B", {"A": 0, "B": 1}), ("A", {"A": 2, "B": 0}),
        ("B", {"A": 0, "B": 2})]
    assert {"A": 1, "B": 1} not in [c.selected_values for c in result.untried]
    after = plan(prior=(seed, evidence({"A": 1, "B": 0}, "rejected")))
    assert after.next_choice.selected_values == {"A": 0, "B": 1}


def test_budget_stop_and_untried_order():
    seed = evidence({"A": 0, "B": 0})
    result = plan(cap=1, prior=(seed,))
    assert result.next_choice is None and result.jobs_used == 1
    assert [c.selected_values for c in result.untried] == [
        {"A": 1, "B": 0}, {"A": 0, "B": 1},
        {"A": 2, "B": 0}, {"A": 0, "B": 2}]
    assert {c.reason for c in result.untried} == {"budget_exhausted"}


def test_exact_typed_dedup_and_unknown_domain_reason():
    domains = [domain("A", (False, 1, 1, True), "enum"),
               domain("B", (), "unknown", "unknown")]
    seed = SeedPreflight("ready", {"A": 0, "B": 0}, {})
    result = plan(domains, seed, prior=(evidence({"A": 0, "B": 0}),))
    assert result.next_choice.candidate is False
    assert [c.candidate for c in result.untried] == [None, 1, True]
    assert result.untried[0].reason == "unknown domain"
    assert result.next_choice.selected_values != result.untried[1].selected_values


def test_rejected_or_stopped_vector_cannot_become_anchor():
    seed = evidence({"A": 0, "B": 0})
    rejected = evidence({"A": 1, "B": 0}, "rejected")
    with pytest.raises(ValueError, match="validated"):
        plan(prior=(seed, rejected), anchor={"A": 1, "B": 0})
    with pytest.raises(ValueError, match="validated"):
        plan(prior=(seed, evidence({"A": 1, "B": 0}, "blocked")),
             anchor={"A": 1, "B": 0})
    assert plan(prior=(seed, rejected)).next_choice.selected_values == {"A": 0, "B": 1}
    validated = evidence({"A": 1, "B": 0})
    assert plan(prior=(seed, validated), anchor={"A": 1, "B": 0}).next_choice.selected_values == {"A": 1, "B": 1}


def test_inputs_unchanged_and_positive_budget():
    domains = [domain("A", (1, 2)), domain("B", (1, 2))]
    seed = SeedPreflight("ready", {"A": 0, "B": 0}, {})
    prior = [evidence({"A": 0, "B": 0})]
    before = deepcopy((domains, seed, prior))
    plan(domains, seed, prior=prior)
    assert (domains, seed, prior) == before
    with pytest.raises(ValueError, match="positive integer"):
        plan(domains, seed, cap=0)


def test_rejected_seed_does_not_open_neighborhood():
    rejected = evidence({"A": 0, "B": 0}, "rejected")
    result = plan(prior=(rejected,))
    assert result.next_choice is None
    assert result.untried == ()
    assert result.jobs_used == 1


def test_budgeted_out_seed_and_neighbor_can_run_after_budget_increases():
    seed_untried = SearchAttemptEvidence(0, {"A": 0, "B": 0}, (),
                                         "untried", "seed", (), "old budget")
    first = plan(prior=(seed_untried,))
    assert first.next_choice.selected_values == {"A": 0, "B": 0}
    neighbor_untried = SearchAttemptEvidence(1, {"A": 1, "B": 0}, (),
                                             "untried", "neighbor", (), "old budget")
    resumed = plan(prior=(evidence({"A": 0, "B": 0}), neighbor_untried))
    assert resumed.next_choice.selected_values == {"A": 1, "B": 0}
