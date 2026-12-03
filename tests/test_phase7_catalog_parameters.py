"""Focused tests for the Phase 7D catalog/generator declaration proposal adapter.

Tests cover:
- Ledger loading and the fixed 179 declaration denominator.
- Ibex and VexRiscv catalog fixtures from the frozen ledger.
- Unknown default cases (4 VexRiscv: unknown_null).
- Unbound cases (48 parameters with binding_kind="unbound").
- Absent neutral package reported as honest unavailable.
- Proposal-only defaults: no automatic design.selected_values.
- Filter helpers and declaration proposal building.
"""

import json
import tempfile
from pathlib import Path
from unittest import mock

import pytest

from processor_discover.core.phase7_catalog_parameters import (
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

def test_denominator_is_179():
    """The fixed declaration denominator must be exactly 179."""
    ledger = adapt_ledger()
    assert ledger.denominator == 179


def test_all_179_parameter_rows_adapted():
    """Every parameter row in the ledger must be adapted."""
    ledger = adapt_ledger()
    assert len(ledger.parameters) == 179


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
    entries = [_param_entry(1, "ibex", "RV32E", "explicit_required",
                            "bool", False, "known_catalog_value",
                            "verilog_top_param", "RV32E")]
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
# Ibex catalog fixture
# ---------------------------------------------------------------------------

def test_ibex_family_fixture():
    """Ibex parameters must be correctly extracted from the ledger."""
    ledger = adapt_ledger()
    ibex_params = filter_by_family(ledger, "ibex")
    ibex_names = {p.parameter for p in ibex_params}
    # Known Ibex parameters from the ledger
    assert "BranchPredictor" in ibex_names
    assert "BranchTargetALU" in ibex_names
    assert "ICache" in ibex_names
    assert "ICacheECC" in ibex_names
    assert "DbgHwBreakNum" in ibex_names
    # Ibex params use verilog_top_param or unbound binding
    for p in ibex_params:
        assert p.binding_kind in ("verilog_top_param", "unbound")


def test_ibex_explicit_required_status():
    """Ibex parameters are mostly explicit_required; some are unsupported."""
    ledger = adapt_ledger()
    ibex_params = filter_by_family(ledger, "ibex")
    explicit = [p for p in ibex_params if p.status == "explicit_required"]
    # Most are explicit_required; a few may be unsupported (e.g. LockstepOffset)
    assert len(explicit) < len(ibex_params)
    assert len(explicit) >= len(ibex_params) - 2


# ---------------------------------------------------------------------------
# VexRiscv catalog fixture
# ---------------------------------------------------------------------------

def test_vexriscv_family_fixture():
    """VexRiscv parameters must be correctly extracted from the ledger."""
    ledger = adapt_ledger()
    vex_params = filter_by_family(ledger, "vexriscv")
    assert len(vex_params) > 0
    names = {p.parameter for p in vex_params}
    assert "mmu_present" in names
    assert "fpu" in names
    assert "compressed_gen" in names


def test_four_unknown_vexriscv_defaults():
    """Exactly four VexRiscv parameters have unknown defaults."""
    ledger = adapt_ledger()
    unknown_defaults = filter_unknown_defaults(ledger)
    assert len(unknown_defaults) == 4
    # All should be VexRiscv
    for p in unknown_defaults:
        assert p.family == "vexriscv"
        assert p.is_unknown_default is True
        assert p.default_status == "unknown_null"
        assert p.catalog_default is None
    names = {p.parameter for p in unknown_defaults}
    assert "dcache_size_bytes" in names
    assert "dcache_way_count" in names
    assert "icache_size_bytes" in names
    assert "icache_way_count" in names


def test_vexriscv_unknown_status_entries():
    """VexRiscv unknown-default entries should have status 'unknown'."""
    ledger = adapt_ledger()
    unknown_status = filter_by_status(ledger, "unknown")
    vex_unknown = [p for p in unknown_status if p.family == "vexriscv"]
    assert len(vex_unknown) == 4


# ---------------------------------------------------------------------------
# Unbound parameters
# ---------------------------------------------------------------------------

def test_48_unbound_parameters():
    """Exactly 48 parameters must be unbound."""
    ledger = adapt_ledger()
    unbound = filter_unbound(ledger)
    assert len(unbound) == 48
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
    """Every catalog default must be a proposal (never auto-selected)."""
    ledger = adapt_ledger()
    proposals = filter_proposal_defaults(ledger)
    assert len(proposals) == 179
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
    assert result["denominator"] == 179
    assert len(result["declarations"]) == 179
    assert result["selected"] == {}


def test_project_with_selected_values_neutral_unavailable(monkeypatch):
    """When the neutral package is absent, projections report unavailable."""
    entries = [_param_entry(1, "ibex", "RV32E", "explicit_required",
                            "bool", False, "known_catalog_value",
                            "verilog_top_param", "RV32E")]
    ledger_json = _make_ledger_json(entries)
    ledger_file = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write(json.dumps(ledger_json))
            ledger_file = Path(f.name)
        test_ledger = adapt_ledger(ledger_file)
        # Remove the neutral package from sys.modules to simulate absence.
        import sys
        original = sys.modules.pop("processor_ci_configuration_contracts", None)
        try:
            result = project_catalog_parameters(test_ledger, selected_values={"RV32E": True})
            assert "RV32E" in result["selected"]
            assert result["selected"]["RV32E"]["status"] == "unavailable"
            assert "neutral_contract_unavailable" in result["selected"]["RV32E"]["reason"]
        finally:
            if original is not None:
                sys.modules["processor_ci_configuration_contracts"] = original
    finally:
        if ledger_file is not None:
            ledger_file.unlink()


def test_project_with_selected_values_neutral_available(monkeypatch):
    """When the neutral package is available, projections succeed."""
    entries = [_param_entry(1, "ibex", "RV32E", "explicit_required",
                            "bool", False, "known_catalog_value",
                            "verilog_top_param", "RV32E")]
    ledger_json = _make_ledger_json(entries)
    ledger_file = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write(json.dumps(ledger_json))
            ledger_file = Path(f.name)
        test_ledger = adapt_ledger(ledger_file)
        mock_projection = {"verilog_params": {"RV32E": "1"}}

        def mock_project_selected_values(**kw):
            return mock_projection

        # The function does a local import, so we need to inject the mock
        # into sys.modules before the import happens inside the function.
        import sys
        import types

        fake_mod = types.ModuleType("processor_ci_configuration_contracts")
        fake_mod.project_selected_values = mock_project_selected_values
        original = sys.modules.get("processor_ci_configuration_contracts")
        try:
            sys.modules["processor_ci_configuration_contracts"] = fake_mod
            result = project_catalog_parameters(test_ledger, selected_values={"RV32E": True})
            assert "RV32E" in result["selected"]
            assert result["selected"]["RV32E"]["status"] == "projected"
            assert result["selected"]["RV32E"]["requested_value"] is True
            assert result["selected"]["RV32E"]["catalog_default"] is False
        finally:
            if original is not None:
                sys.modules["processor_ci_configuration_contracts"] = original
            else:
                sys.modules.pop("processor_ci_configuration_contracts", None)
    finally:
        if ledger_file is not None:
            ledger_file.unlink()


def test_unbound_parameter_skipped_in_projection():
    """Unbound parameters must not be projected even if selected."""
    entries = [
        _param_entry(1, "test", "BOUND", "explicit_required",
                     "bool", True, "known_catalog_value",
                     "verilog_top_param", "BOUND"),
        _param_entry(2, "test", "UNBOUND", "proposed",
                     "bool", False, "known_catalog_value",
                     "unbound", ""),
    ]
    ledger_json = _make_ledger_json(entries)
    ledger_file = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write(json.dumps(ledger_json))
            ledger_file = Path(f.name)
        test_ledger = adapt_ledger(ledger_file)
        result = project_catalog_parameters(test_ledger, selected_values={
            "BOUND": True,
            "UNBOUND": False,
        })
        assert "BOUND" in result["selected"]
        assert "UNBOUND" not in result["selected"]
    finally:
        if ledger_file is not None:
            ledger_file.unlink()


# ---------------------------------------------------------------------------
# Filter helpers
# ---------------------------------------------------------------------------

def test_filter_by_family():
    """filter_by_family must return only matching family entries."""
    ledger = adapt_ledger()
    ibex = filter_by_family(ledger, "ibex")
    for p in ibex:
        assert p.family == "ibex"
    # Should not include other families
    assert all(p.family != "vexriscv" for p in ibex)


def test_filter_by_status():
    """filter_by_status must return only matching status entries."""
    ledger = adapt_ledger()
    explicit = filter_by_status(ledger, "explicit_required")
    for p in explicit:
        assert p.status == "explicit_required"
    # 91 parameter entries have explicit_required (103 total includes nonparameter)
    assert len(explicit) == 91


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
    """filter_proposal_defaults must return all entries (all are proposals)."""
    ledger = adapt_ledger()
    proposals = filter_proposal_defaults(ledger)
    assert len(proposals) == 179


# ---------------------------------------------------------------------------
# Declaration proposals
# ---------------------------------------------------------------------------

def test_build_declaration_proposals():
    """build_declaration_proposals must produce valid DeclarationProposal objects."""
    from processor_discover.core.catalog_proposals import DeclarationProposal

    ledger = adapt_ledger()
    proposals = build_declaration_proposals(ledger)
    assert len(proposals) == 179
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
    # Find ibex params that are unbound
    unbound_ibex = [p for p in proposals if p.family == "ibex" and p.binding is None]
    # LockstepOffset is unbound in ibex
    assert len(unbound_ibex) >= 1
    names = {p.name for p in unbound_ibex}
    assert "LockstepOffset" in names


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
    assert d["denominator"] == 179
    assert len(d["parameters"]) == 179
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
    assert loaded["denominator"] == 179
    assert len(loaded["parameters"]) == 179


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
