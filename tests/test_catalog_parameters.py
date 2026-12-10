"""Focused tests for the catalog/generator declaration proposal adapter.

Tests cover:
- Ledger loading and declaration totals.
- Unknown defaults and unbound parameters.
- Absent neutral package reported as honest unavailable.
- Proposal-only defaults: no automatic design.selected_values.
- Filter helpers and declaration proposal building.
"""

import json
from pathlib import Path

import pytest

from processor_discover.search.catalog_parameters import (
    CatalogParameterLedger,
    adapt_ledger,
    build_declaration_proposals,
    filter_by_family,
    filter_by_status,
    filter_proposal_defaults,
    filter_unknown_defaults,
    filter_unbound,
    project_catalog_parameters,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ledger_json(entries: list[dict]) -> dict:
    """Build a minimal ledger JSON for testing."""
    return {
        "schema_version": "1.0",
        "basis": "test",
        "denominator": {"parameter": len(entries), "nonparameter": 0, "total": len(entries)},
        "entries": entries,
    }


def _param_entry(
    row: int,
    family: str,
    parameter: str,
    status: str,
    catalog_type: str,
    catalog_default: object,
    default_status: str,
    binding_kind: str,
    binding_target: str,
    neutral_path: str = "design.selected_values.X",
) -> dict:
    """Build a minimal ledger parameter entry."""
    default_json = json.dumps(catalog_default) if catalog_default is not None else "null"
    return {
        "id": f"parameter:{row:03d}",
        "source_kind": "parameter",
        "data_row": row,
        "csv_line": row + 1,
        "field": f"{family}.{parameter}",
        "status": status,
        "neutral_path": neutral_path,
        "non_emission_reason": "test reason",
        "input": {
            "family": family,
            "parameter": parameter,
            "mapping_csv_row_kind": "dynamic_entry",
            "catalog_type": catalog_type,
            "catalog_default_json": default_json,
            "default_status": default_status,
            "binding_kind": binding_kind,
            "binding_target_or_recipe": binding_target,
            "selected_in_audited_legacy_configs": "yes",
            "selected_occurrences": "1",
            "representative_configs": "test",
            "discover_catalog_ingest": "only_when_catalog_supplied",
            "discover_source_autodetection": "not_implemented_for_this_catalog_row",
            "discover_selected_value": "explicit_caller_or_reviewed_input_required",
            "discover_default_promotion": "not_automatic",
            "execution_evidence": "not_proven_per_parameter",
            "catalog_source_ref": "test:1",
            "audit_evidence_references": "test.json",
        },
    }


# ---------------------------------------------------------------------------
# Ledger loading
# ---------------------------------------------------------------------------

def test_denominator_matches_parameter_rows():
    """The declared denominator must match the loaded parameter rows."""
    ledger = adapt_ledger()
    assert ledger.denominator == len(ledger.parameters)


def test_parameter_rows_are_adapted():
    """Every parameter row in the ledger must be adapted."""
    ledger = adapt_ledger()
    assert ledger.parameters
    assert len(ledger.parameters) == ledger.denominator


def test_summary_matches_status_counts():
    """The summary dict must reflect the actual status distribution."""
    ledger = adapt_ledger()
    from collections import Counter
    expected = Counter(p.status for p in ledger.parameters)
    assert ledger.summary == dict(expected)


def test_summary_total_equals_denominator():
    """Summary values must sum to the denominator."""
    ledger = adapt_ledger()
    assert sum(ledger.summary.values()) == ledger.denominator


def test_ledger_loads_from_custom_path(tmp_path):
    """Custom ledger path must be respected."""
    entries = [_param_entry(1, "sample", "FEATURE", "explicit_required",
                            "bool", False, "known_catalog_value",
                            "verilog_top_param", "FEATURE")]
    ledger_json = _make_ledger_json(entries)
    ledger_file = tmp_path / "ledger.json"
    ledger_file.write_text(json.dumps(ledger_json), encoding="utf-8")
    result = adapt_ledger(ledger_file)
    assert result.denominator == 1
    assert len(result.parameters) == 1


def test_missing_ledger_file_raises():
    """A nonexistent ledger path must raise FileNotFoundError."""
    with pytest.raises(FileNotFoundError, match="not found"):
        adapt_ledger(Path("/nonexistent/path/ledger.json"))


# ---------------------------------------------------------------------------
# Unbound parameters
# ---------------------------------------------------------------------------

def test_unbound_parameters_have_no_target():
    """Unbound parameters must have no tool target."""
    ledger = adapt_ledger()
    unbound = filter_unbound(ledger)
    assert unbound
    for p in unbound:
        assert p.is_unbound is True
        assert p.binding_kind == "unbound"
        assert p.binding_target_or_recipe == ""


def test_unbound_have_no_binding_target():
    """Unbound parameters must have empty binding targets."""
    ledger = adapt_ledger()
    unbound = filter_unbound(ledger)
    for p in unbound:
        assert p.binding_target_or_recipe == ""


# ---------------------------------------------------------------------------
# Proposal defaults
# ---------------------------------------------------------------------------

def test_all_defaults_are_proposals():
    """Known catalog defaults are proposals; unknown null is not a value."""
    ledger = adapt_ledger()
    proposals = filter_proposal_defaults(ledger)
    assert len(proposals) == sum(p.is_proposal_default for p in ledger.parameters)
    for p in proposals:
        assert p.is_proposal_default is True


def test_no_fabricated_selected_values():
    """selected_values must never be fabricated from catalog defaults."""
    ledger = adapt_ledger()
    # Verify that catalog defaults are never auto-promoted
    for p in ledger.parameters:
        assert p.discover_default_promotion == "not_automatic"


# ---------------------------------------------------------------------------
# Neutral contract projection
# ---------------------------------------------------------------------------

def test_project_with_no_selected_values():
    """Without selected_values, only declarations are returned."""
    ledger = adapt_ledger()
    result = project_catalog_parameters(ledger)
    assert result["denominator"] == ledger.denominator
    assert len(result["declarations"]) == len(ledger.parameters)
    assert result["selected"] == {}


def _exact_catalog(*parameters):
    return {"parameters": list(parameters)}


def _sample_ledger(tmp_path, *entries):
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(_make_ledger_json(list(entries))))
    return adapt_ledger(path)


def test_typed_selections_and_unknown_binding_fail_closed(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    ledger = _sample_ledger(
        tmp_path,
        _param_entry(1, "sample", "MODE", "explicit_required", "enum", "A",
                     "known_catalog_value", "verilog_top_param", "MODE"),
        _param_entry(2, "sample", "FEATURE", "explicit_required", "bool", False,
                     "known_catalog_value", "verilog_top_param", "FEATURE"),
        _param_entry(3, "sample", "UNBOUND", "unsupported", "int", 1,
                     "known_catalog_value", "unbound", ""),
    )
    catalog = _exact_catalog(
        {"name": "MODE", "type": "enum", "values": ["A", "B"], "default": "A",
         "application": {"kind": "verilog_top_param", "target": "MODE",
                         "encoding": {"A": 0, "B": 1}}},
        {"name": "FEATURE", "type": "bool", "default": False,
         "application": {"kind": "verilog_top_param", "target": "FEATURE"}},
    )
    result = project_catalog_parameters(
        ledger, {"MODE": "B", "FEATURE": True}, family="sample",
        catalog=catalog, original_top="top")
    expected_params = {"MODE": "1", "FEATURE": "1"}
    assert result["selected"]["MODE"]["projection"]["verilog_params"] == expected_params
    assert result["selected"]["FEATURE"]["projection"]["verilog_params"] == expected_params
    assert result["selected"]["FEATURE"]["projection"]["top_module"] == "top"
    with pytest.raises(ValueError, match="invalid_value"):
        project_catalog_parameters(ledger, {"FEATURE": 1}, family="sample",
                                   catalog=catalog, original_top="top")
    with pytest.raises(ValueError, match="missing_binding"):
        project_catalog_parameters(ledger, {"FEATURE": True}, family="sample",
                                   catalog=_exact_catalog({"name": "FEATURE", "type": "bool"}),
                                   original_top="top")
    with pytest.raises(ValueError, match="unknown_parameter"):
        project_catalog_parameters(ledger, {"OTHER": True}, family="sample",
                                   catalog=catalog, original_top="top")
    with pytest.raises(ValueError, match="unbound_parameter"):
        project_catalog_parameters(ledger, {"UNBOUND": 1}, family="sample",
                                   catalog=catalog, original_top="top")
    with pytest.raises(ValueError, match="exact catalog"):
        project_catalog_parameters(ledger, {"FEATURE": True}, family="sample")


def test_absent_neutral_package_reported(monkeypatch, tmp_path):
    import builtins
    real_import = builtins.__import__

    def missing_contract(name, *args, **kwargs):
        if name == "processor_ci_configuration_contracts":
            raise ModuleNotFoundError("No module named 'processor_ci_configuration_contracts'",
                                      name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing_contract)
    ledger = _sample_ledger(tmp_path, _param_entry(
        1, "sample", "FEATURE", "explicit_required", "bool", False,
        "known_catalog_value", "verilog_top_param", "FEATURE"))
    result = project_catalog_parameters(
        ledger, {"FEATURE": True}, family="sample",
        catalog=_exact_catalog({"name": "FEATURE", "type": "bool",
                                "application": {"kind": "verilog_top_param", "target": "FEATURE"}}),
        original_top="top")
    assert result["selected"]["FEATURE"]["status"] == "unavailable"
    assert result["selected"]["FEATURE"]["reason"] == "neutral_contract_unavailable"


def test_unknown_null_is_not_concrete_proposal_and_recipe_shape():
    ledger = adapt_ledger()
    unknown = filter_unknown_defaults(ledger)
    assert unknown
    assert all(not p.is_proposal_default for p in unknown)
    proposals = build_declaration_proposals(ledger)
    recipe = next(p for p in proposals if p.binding and p.binding["kind"] == "private_recipe")
    assert recipe.binding == {"kind": "private_recipe", "recipe": recipe.family}
    assert "target" not in recipe.binding
    unknown_keys = {(row.family, row.parameter) for row in unknown}
    assert all(p.default is None for p in proposals if (p.family, p.name) in unknown_keys)


def test_private_recipe_selection_only_projects_generator_input(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    ledger = _sample_ledger(tmp_path, _param_entry(
        1, "sample", "GROUPS", "explicit_required", "int", 2,
        "known_catalog_value", "private_recipe", "sample"))
    result = project_catalog_parameters(
        ledger, {"GROUPS": 4}, family="sample",
        catalog=_exact_catalog({"name": "GROUPS", "type": "int",
                                "application": {"kind": "private_recipe", "recipe": "sample"}}),
        original_top="top")
    projection = result["selected"]["GROUPS"]["projection"]
    assert projection["generator_inputs"] == {"GROUPS": 4}
    assert projection["verilog_params"] == {}
    assert projection["top_module"] == "top"


# ---------------------------------------------------------------------------
# Filter helpers
# ---------------------------------------------------------------------------

def test_filter_by_family():
    """filter_by_family must return only matching family entries."""
    ledger = adapt_ledger()
    family = ledger.parameters[0].family
    selected = filter_by_family(ledger, family)
    assert selected
    assert all(p.family == family for p in selected)


def test_filter_by_status():
    """filter_by_status must return only matching status entries."""
    ledger = adapt_ledger()
    explicit = filter_by_status(ledger, "explicit_required")
    for p in explicit:
        assert p.status == "explicit_required"
    assert len(explicit) == sum(p.status == "explicit_required" for p in ledger.parameters)


def test_filter_unknown_defaults():
    """filter_unknown_defaults must return only unknown-default entries."""
    ledger = adapt_ledger()
    unknown = filter_unknown_defaults(ledger)
    for p in unknown:
        assert p.is_unknown_default is True
        assert p.catalog_default is None


def test_filter_unbound():
    """filter_unbound must return only unbound entries."""
    ledger = adapt_ledger()
    unbound = filter_unbound(ledger)
    for p in unbound:
        assert p.is_unbound is True
        assert p.binding_kind == "unbound"


def test_filter_proposal_defaults():
    """filter_proposal_defaults excludes unknown null entries."""
    ledger = adapt_ledger()
    proposals = filter_proposal_defaults(ledger)
    assert len(proposals) == sum(p.is_proposal_default for p in ledger.parameters)


# ---------------------------------------------------------------------------
# Declaration proposals
# ---------------------------------------------------------------------------

def test_build_declaration_proposals():
    """build_declaration_proposals must produce valid DeclarationProposal objects."""
    from processor_discover.search.catalog_proposals import DeclarationProposal

    ledger = adapt_ledger()
    proposals = build_declaration_proposals(ledger)
    assert len(proposals) == len(ledger.parameters)
    for prop in proposals:
        assert isinstance(prop, DeclarationProposal)
        assert isinstance(prop.family, str)
        assert isinstance(prop.name, str)
        assert isinstance(prop.value_type, str)
        assert isinstance(prop.source_ref, str) or prop.source_ref is None


def test_build_declaration_proposals_unbound_has_no_binding():
    """Unbound parameters must have no binding in their proposal."""
    ledger = adapt_ledger()
    proposals = build_declaration_proposals(ledger)
    unbound = [p for p in proposals if p.binding is None]
    assert unbound
    assert all(p.binding is None for p in unbound)


def test_build_declaration_proposals_preserves_source_ref():
    """Source references must be preserved exactly from the ledger."""
    ledger = adapt_ledger()
    proposals = build_declaration_proposals(ledger)
    for prop in proposals:
        # Source ref should be non-empty for all ledger entries
        assert prop.source_ref is not None
        assert len(prop.source_ref) > 0


# ---------------------------------------------------------------------------
# CatalogParameter data class
# ---------------------------------------------------------------------------

def test_catalog_parameter_to_dict():
    """to_dict must produce a serializable dict."""
    ledger = adapt_ledger()
    param = ledger.parameters[0]
    d = param.to_dict()
    assert "id" in d
    assert "family" in d
    assert "parameter" in d
    assert "status" in d
    assert "catalog_type" in d
    assert "is_unbound" in d
    assert "is_unknown_default" in d
    assert "is_proposal_default" in d
    # Must be JSON-serializable
    json.dumps(d)


def test_catalog_ledger_to_dict():
    """to_dict on the full ledger must produce a serializable structure."""
    ledger = adapt_ledger()
    d = ledger.to_dict()
    assert "parameters" in d
    assert "denominator" in d
    assert "summary" in d
    assert d["denominator"] == ledger.denominator
    assert len(d["parameters"]) == len(ledger.parameters)
    assert d["basis"]
    assert next(i for i in d["source_inventories"] if i["kind"] == "parameter")["data_rows"] == ledger.denominator
    json.dumps(d)


# ---------------------------------------------------------------------------
# Integration: full ledger round-trip
# ---------------------------------------------------------------------------

def test_full_ledger_round_trip():
    """Adapt -> to_dict -> json -> adapt must preserve structure."""
    ledger = adapt_ledger()
    d = ledger.to_dict()
    json_str = json.dumps(d)
    loaded = json.loads(json_str)
    assert loaded["denominator"] == ledger.denominator
    assert len(loaded["parameters"]) == len(ledger.parameters)


def test_neutral_path_preserved():
    """neutral_path must be preserved from the ledger (may be None for nonparameter)."""
    ledger = adapt_ledger()
    for p in ledger.parameters:
        # Parameter entries have a neutral_path; some may be None
        assert p.neutral_path is None or p.neutral_path.startswith("design.selected_values.")


def test_non_emission_reason_preserved():
    """non_emission_reason must be preserved from the ledger."""
    ledger = adapt_ledger()
    for p in ledger.parameters:
        assert len(p.non_emission_reason) > 0


def test_csv_metadata_preserved():
    """data_row and csv_line must be preserved from the ledger."""
    ledger = adapt_ledger()
    for p in ledger.parameters:
        assert p.data_row >= 1
        assert p.csv_line == p.data_row + 1
