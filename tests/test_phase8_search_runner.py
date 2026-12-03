"""Focused bounded-runner checks with an executor adapter and neutral projector stub."""

import sys
from types import SimpleNamespace

import pytest

from processor_discover.core.phase8_domain import DomainEvidence
from processor_discover.core.phase8_search_request import parse_search_request
from processor_discover.core.phase8_search_runner import ExecutionResult, run_coordinate_search
from processor_discover.core.phase8_seed_preflight import IncompatibleCombination


@pytest.fixture(autouse=True)
def neutral_projector(monkeypatch):
    # Keep execution tests independent of optional installed neutral package.
    def project_selected_values(*, family, selected_values, catalog, original_top):
        by_name = {p["name"]: p for p in catalog["parameters"]}
        return {"bindings": {name: by_name[name]["application"]
                             for name in selected_values},
                "selected_values": dict(selected_values)}
    monkeypatch.setitem(sys.modules, "processor_ci_configuration_contracts",
                        SimpleNamespace(project_selected_values=project_selected_values))


def fixture(*, candidates=(1, 2), seed=0, second=False, explicit=None):
    names = ["A", "B"] if second else ["A"]
    catalog = {"parameters": [{"name": name, "type": "int",
                               "application": {"kind": "verilog_top_param", "target": name}}
                              for name in names]}
    request = parse_search_request({"schema_version": "1.0", "search": {
        "family": "cpu", "catalog": catalog, "top_module": "Cpu",
        "parameter_names": names,
        **({"seed": {"kind": "explicit", "selected_values": explicit}}
           if explicit is not None else {})}})
    domains = [DomainEvidence("cpu", name, "int", "declared", "searchable",
                              (f"rtl:{name}",), candidates,
                              binding={"kind": "verilog_top_param", "target": name},
                              seed=seed, seed_evidence_ref=f"rtl:{name}") for name in names]
    return request, domains


def test_source_seed_success_and_provenance():
    request, domains = fixture()
    calls = []
    def execute(values, remaining):
        calls.append((dict(values), remaining))
        return ExecutionResult("validated", (f"job-{len(calls)}",))
    result = run_coordinate_search(request, domains, max_attempts=2,
                                   total_runtime_seconds=10, execute=execute)
    assert [values for values, _ in calls] == [{"A": 0}, {"A": 1}]
    assert result.seed.origin == "source_declared"
    assert result.seed.provenance == {"A": "rtl:A"}
    assert [a.outcome for a in result.attempts] == ["validated", "validated"]
    assert all(a.invocation_ids for a in result.attempts)
    assert result.jobs_used == 2
    assert [c.selected_values for c in result.budgeted_out] == [{"A": 2}]


@pytest.mark.parametrize("kind,extra,expected_origin,expected_ref", [
    ("explicit", {}, "explicit", "explicit_request"),
    ("reviewed_preset", {"preset_id": "small", "evidence_ref": "review:small"},
     "reviewed_preset", "review:small"),
])
def test_authored_seed_runs_first_and_retains_origin(kind, extra, expected_origin, expected_ref):
    request, domains = fixture()
    raw = {"schema_version": "1.0", "search": {
        "family": request.family, "catalog": request.catalog,
        "top_module": request.top_module, "parameter_names": ["A"],
        "seed": {"kind": kind, "selected_values": {"A": 2}, **extra}}}
    request = parse_search_request(raw)
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("validated", ("job",))
    result = run_coordinate_search(request, domains, max_attempts=1,
                                   total_runtime_seconds=10, execute=execute)
    assert calls == [{"A": 2}]
    assert result.seed.origin == expected_origin
    assert result.seed.provenance == {"A": expected_ref}


def test_rejected_seed_stops_without_neighbors():
    request, domains = fixture()
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("rejected", ("job-1",), reason="compile failed")
    result = run_coordinate_search(request, domains, max_attempts=3,
                                   total_runtime_seconds=10, execute=execute)
    assert calls == [{"A": 0}]
    assert result.stop_reason == "seed_not_validated"
    assert result.attempts[0].outcome == "rejected"
    assert result.jobs_used == 1


def test_preflight_conflict_has_no_tool_call_and_does_not_consume_cap():
    request, domains = fixture(second=True)
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("validated", (f"job-{len(calls)}",))
    result = run_coordinate_search(
        request, domains, max_attempts=2, total_runtime_seconds=10, execute=execute,
        incompatible_combinations=(IncompatibleCombination({"A": 1, "B": 0}, "manual:1"),))
    assert calls == [{"A": 0, "B": 0}, {"A": 0, "B": 1}]
    assert [a.outcome for a in result.attempts] == ["validated", "blocked", "validated"]
    assert result.attempts[1].invocation_ids == ()
    assert result.jobs_used == 2


def test_time_budget_stops_and_lists_remaining_order():
    request, domains = fixture()
    ticks = iter((0.0, 0.0, 1.0))
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("validated", ("job-1",))
    result = run_coordinate_search(request, domains, max_attempts=3,
                                   total_runtime_seconds=1, execute=execute,
                                   clock=lambda: next(ticks))
    assert calls == [{"A": 0}]
    assert result.stop_reason == "time_budget_exhausted"
    assert [c.selected_values for c in result.budgeted_out] == [{"A": 1}, {"A": 2}]
    assert {c.reason for c in result.budgeted_out} == {"time_budget_exhausted"}


def test_duplicate_typed_vectors_launch_once_each():
    request, domains = fixture(candidates=(0, 1, 1, 2))
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("validated", (f"job-{len(calls)}",))
    result = run_coordinate_search(request, domains, max_attempts=4,
                                   total_runtime_seconds=10, execute=execute)
    assert calls == [{"A": 0}, {"A": 1}, {"A": 2}]
    assert result.jobs_used == 3


def test_bool_and_int_are_distinct_exact_vectors():
    request, domains = fixture(candidates=(0, False, 0, True), explicit={"A": False})
    domains[0] = DomainEvidence("cpu", "A", "enum", "declared", "searchable",
                                ("rtl:A",), (0, False, 0, True),
                                binding={"kind": "verilog_top_param", "target": "A"})
    calls = []
    def execute(values, remaining):
        calls.append(dict(values))
        return ExecutionResult("validated", (f"job-{len(calls)}",))
    result = run_coordinate_search(request, domains, max_attempts=3,
                                   total_runtime_seconds=10, execute=execute)
    assert [type(item["A"]) for item in calls] == [bool, int, bool]
    assert result.jobs_used == 3


def test_stage_define_tokens_change_attempt_identity():
    request, domains = fixture(candidates=())
    ordinary = run_coordinate_search(
        request, domains, max_attempts=1, total_runtime_seconds=10,
        execute=lambda values, remaining: ExecutionResult("validated", ("job",)),
    )
    defined = run_coordinate_search(
        request, domains, max_attempts=1, total_runtime_seconds=10,
        execute=lambda values, remaining: ExecutionResult(
            "validated", ("job",), ("FEATURE=1",)
        ),
    )
    assert ordinary.attempts[0].variant_id != defined.attempts[0].variant_id
    assert defined.attempts[0].stage_defines == ("FEATURE=1",)


def test_callback_failure_and_missing_invocation_cannot_validate_anchor():
    request, domains = fixture()
    def explode(values, remaining):
        raise RuntimeError("tool adapter crashed")
    failed = run_coordinate_search(request, domains, max_attempts=3,
                                   total_runtime_seconds=10, execute=explode)
    assert failed.stop_reason == "callback_error"
    assert failed.attempts[0].outcome == "blocked"
    assert failed.attempts[0].invocation_ids == ()
    missing = run_coordinate_search(request, domains, max_attempts=3,
                                    total_runtime_seconds=10,
                                    execute=lambda values, remaining: ExecutionResult("validated", ()))
    assert missing.stop_reason == "invalid_callback_evidence"
    assert missing.jobs_used == 0
    assert len(missing.attempts) == 1
