"""Focused checks for the pure, bounded Phase 7D selection planner."""

import builtins

import pytest

from processor_discover.core.phase7_parameter_sweeps import plan_parameter_sweep


CATALOG = {"parameters": [
    {"name": "WIDTH", "type": "int", "default": 8,
     "application": {"kind": "verilog_top_param", "target": "WIDTH"}},
    {"name": "ENABLED", "type": "bool", "default": None,
     "application": {"kind": "vhdl_generic", "target": "ENABLED"}},
]}


def _plan(entries, cap=2, catalog=CATALOG):
    return plan_parameter_sweep(entries, family="cpu", catalog=catalog,
                                original_top="Cpu", max_attempts=cap)


def test_distinct_typed_selections_and_defaults_are_only_proposals():
    pytest.importorskip("processor_ci_configuration_contracts")
    plan = _plan([
        {"preset_id": "small", "selected_values": {"WIDTH": 8}},
        {"choices": [{"name": "WIDTH", "value": 16},
                     {"name": "ENABLED", "value": True}]},
    ])
    assert [item.variant["selected_values"] for item in plan.scheduled] == [
        {"WIDTH": 8}, {"WIDTH": 16, "ENABLED": True}]
    assert [item.projection["verilog_params"] for item in plan.scheduled] == [
        {"WIDTH": "8"}, {"WIDTH": "16"}]
    assert plan.scheduled[0].identity != plan.scheduled[1].identity
    assert plan.untried == ()
    assert "ENABLED" not in plan.scheduled[0].variant["selected_values"]


def test_stable_dedup_then_cap_and_declared_untried_order():
    pytest.importorskip("processor_ci_configuration_contracts")
    plan = _plan([
        {"selected_values": {"WIDTH": 8}},
        {"preset_id": "same", "selected_values": {"WIDTH": 8}},
        {"choices": [{"name": "WIDTH", "value": 16}]},
        {"selected_values": {"WIDTH": 32}},
        {"selected_values": {}},
    ], cap=2)
    assert [item.source_index for item in plan.scheduled] == [0, 2]
    assert [item.source_index for item in plan.untried] == [3, 4]
    assert plan.duplicate_indices == (1,)
    assert plan.untried[-1].variant["selected_values"] == {}


def test_invalid_type_binding_conflict_and_cap_fail_before_any_plan():
    pytest.importorskip("processor_ci_configuration_contracts")
    with pytest.raises(Exception, match="invalid_value"):
        _plan([{"selected_values": {"WIDTH": "8"}}])
    unbound = {"parameters": [{"name": "WIDTH", "type": "int"}]}
    with pytest.raises(Exception, match="missing_binding"):
        _plan([{"selected_values": {"WIDTH": 8}}], catalog=unbound)
    with pytest.raises(ValueError, match="duplicate or conflicting choice"):
        _plan([{"choices": [{"name": "WIDTH", "value": 8},
                            {"name": "WIDTH", "value": 16}]}])
    conflicting_targets = {"parameters": [
        {"name": name, "type": "int", "application":
         {"kind": "verilog_top_param", "target": "WIDTH"}}
        for name in ("A", "B")]}
    with pytest.raises(ValueError, match="conflicting binding target"):
        _plan([{"selected_values": {"A": 8, "B": 16}}], catalog=conflicting_targets)
    with pytest.raises(ValueError, match="positive integer"):
        _plan([{"selected_values": {"WIDTH": 8}}], cap=0)
    with pytest.raises(ValueError, match="selected_values or choices"):
        _plan([{"preset_id": "omitted"}])
    with pytest.raises(ValueError, match="typed scalars"):
        _plan([{"selected_values": {"WIDTH": None}}])


def test_invalid_untried_entry_fails_before_schedule_is_returned():
    pytest.importorskip("processor_ci_configuration_contracts")
    with pytest.raises(Exception, match="invalid_value"):
        _plan([{"selected_values": {"WIDTH": 8}},
               {"selected_values": {"WIDTH": "bad"}}], cap=1)


def test_unavailable_neutral_contract_fails_closed(monkeypatch):
    actual_import = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name == "processor_ci_configuration_contracts":
            raise ImportError("unavailable")
        return actual_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", unavailable)
    with pytest.raises(ValueError, match="neutral_contract_unavailable"):
        _plan([{"selected_values": {"WIDTH": 8}}])
