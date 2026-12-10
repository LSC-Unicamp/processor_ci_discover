"""Focused static DIS-02 catalog and neutral projection checks."""

import pytest

from processor_discover.search.catalog_proposals import (
    extract_catalog_proposals, project_selected_binding,
)


def test_exact_catalog_bindings_defaults_and_location():
    catalog = {"parameters": [
        {"name": "RV32E", "type": "bool", "default": False,
         "source_ref": "rtl/ibex_top.sv:24", "confidence": "documented",
         "application": {"kind": "verilog_top_param", "target": "RV32E"}},
        {"name": "Unknown", "type": "int", "default": None},
        {"name": "Unselected", "type": "bool"},
    ]}
    result = extract_catalog_proposals({"ibex": catalog})
    assert len(result.declarations) == 3
    assert result.declarations[0].binding == {"kind": "verilog_top_param", "target": "RV32E"}
    assert result.declarations[0].source_ref == "rtl/ibex_top.sv:24"
    assert result.declarations[1].default_status == "unknown"
    assert result.declarations[2].default_status == "omitted"
    assert result.declarations[2].binding is None


def test_malformed_or_unknown_binding_never_drops_a_row():
    with pytest.raises(ValueError, match="unsupported binding"):
        extract_catalog_proposals({"ibex": {"parameters": [
            {"name": "x", "application": {"kind": "generator_input"}}]}})
    with pytest.raises(ValueError, match="duplicate"):
        extract_catalog_proposals({"ibex": {"parameters": [
            {"name": "x"}, {"name": "x"}]}})


def test_recipes_are_review_proposals_without_execution(monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("executed recipe"))
    proposals = extract_catalog_proposals({}, recipes=[
        {"family": "vexriscv", "language": "chisel", "argv": ["sbt", "run"],
         "source_files": ["Top.scala"]},
        {"family": "core", "language": "bluespec", "argv": ["bsc", "-u"],
         "review_reference": "review:42"},
    ])
    assert [r.review_state for r in proposals.recipes] == ["unreviewed", "reviewed"]


def test_neutral_selected_projection_and_type_rejection():
    pytest.importorskip("processor_ci_configuration_contracts")
    catalog = {"parameters": [
        {"name": "RV32E", "type": "bool", "application":
         {"kind": "verilog_top_param", "target": "RV32E"}}]}
    result = project_selected_binding(family="ibex", catalog=catalog,
                                      selected_values={"RV32E": True}, original_top="ibex_top")
    assert result["status"] == "projected"
    assert result["projection"]["verilog_params"] == {"RV32E": "1"}
    with pytest.raises(Exception, match="invalid_value"):
        project_selected_binding(family="ibex", catalog=catalog,
                                 selected_values={"RV32E": "true"}, original_top="ibex_top")
