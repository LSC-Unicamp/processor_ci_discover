"""Focused tests for the Phase 8 catalog-domain correlation helper.

Covers:
- Bool correlation (catalog-only, source-corroborated, neutral-corroborated).
- Enum correlation (catalog default, neutral values, combined).
- Bounded integer (documented min/max/step preserved).
- Catalog-only default (proposal only, never a seed).
- Conflicting source (family/name/type conflicts rejected).
- Unknown null (preserved as unknown).
- Unbound rows (not promoted to searchable without binding).
- Trial window for source-corroborated int with no reviewed bound.
- Batch correlation.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from processor_discover.core.phase7_catalog_parameters import (
    CatalogParameter,
    adapt_ledger,
)
from processor_discover.core.phase8_catalog_domains import (
    correlate_batch,
    correlate_catalog_parameter,
)
from processor_discover.core.phase8_domain import DomainEvidence, Scalar

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_param(
    row: int,
    family: str,
    parameter: str,
    catalog_type: str,
    catalog_default: Any,
    default_status: str,
    binding_kind: str,
    binding_target: str,
    status: str = "explicit_required",
    is_unknown_default: bool = False,
    is_unbound: bool = False,
    is_proposal_default: bool = True,
    catalog_source_ref: str = "test:1",
    audit_evidence_references: str = "test.json",
    disposition_evidence: tuple[str, ...] = ("test:1",),
    discover_catalog_ingest: str = "only_when_catalog_supplied",
    discover_source_autodetection: str = "not_implemented",
    discover_selected_value: str = "explicit_caller_required",
    discover_default_promotion: str = "not_automatic",
    neutral_path: str = "design.selected_values.X",
    non_emission_reason: str = "test",
) -> CatalogParameter:
    """Build a minimal CatalogParameter for testing."""
    default_json = json.dumps(catalog_default) if catalog_default is not None else "null"
    return CatalogParameter(
        id=f"parameter:{row:03d}",
        family=family,
        parameter=parameter,
        data_row=row,
        csv_line=row + 1,
        status=status,
        catalog_type=catalog_type,
        catalog_default=catalog_default,
        default_status=default_status,
        binding_kind=binding_kind,
        binding_target_or_recipe=binding_target,
        discover_catalog_ingest=discover_catalog_ingest,
        discover_source_autodetection=discover_source_autodetection,
        discover_selected_value=discover_selected_value,
        discover_default_promotion=discover_default_promotion,
        catalog_source_ref=catalog_source_ref,
        audit_evidence_references=audit_evidence_references,
        disposition_evidence=disposition_evidence,
        neutral_path=neutral_path,
        non_emission_reason=non_emission_reason,
        is_unbound=is_unbound,
        is_unknown_default=is_unknown_default,
        is_proposal_default=is_proposal_default,
    )


def _neutral_bool(name: str = "X") -> dict[str, Any]:
    return {"type": "bool", "default": False, "application": {"kind": "verilog_top_param", "target": name}}


def _neutral_int(name: str = "X", *, min_val: int = 0, max_val: int = 100, step: int = 1) -> dict[str, Any]:
    return {"type": "int", "default": 50, "min": min_val, "max": max_val, "step": step,
            "application": {"kind": "verilog_top_param", "target": name}}


def _neutral_enum(name: str = "X", values: list[str] | None = None) -> dict[str, Any]:
    vals = values or ["A", "B", "C"]
    return {"type": "enum", "default": "A", "values": vals,
            "application": {"kind": "verilog_top_param", "target": name}}


def _source(value: Scalar, evidence_ref: str = "src:10", sha256: str = "a" * 64) -> dict[str, Any]:
    return {"value": value, "evidence_ref": evidence_ref, "source_sha256": sha256}


# ---------------------------------------------------------------------------
# Bool correlation
# ---------------------------------------------------------------------------

def test_bool_catalog_only_proposal():
    """Catalog default alone: no seed, empty candidates, unsupported."""
    p = _make_param(1, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    result = correlate_catalog_parameter(p)
    assert result.family == "ibex"
    assert result.name == "RV32E"
    assert result.value_type == "bool"
    assert result.domain_kind == "declared"
    assert result.disposition == "unsupported"
    assert result.candidates == ()
    assert result.seed is None
    assert result.reason is not None
    assert "catalog_default_proposal" in result.reason


def test_bool_source_corroborated_candidates():
    """Source-corroborated bool: both True and False as candidates."""
    p = _make_param(2, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(True)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.candidates == (True, False)
    assert result.seed is True
    assert result.seed_evidence_ref == "src:10"
    assert result.disposition == "searchable"


def test_bool_neutral_corroborated():
    """Neutral catalog default remains a proposal without source or preset."""
    p = _make_param(3, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    spec = _neutral_bool("RV32E")
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.seed is None
    assert result.seed_evidence_ref is None
    assert result.domain_kind == "catalog_correlated"


def test_bool_neutral_spec_type_match():
    """Neutral spec type must match catalog type."""
    p = _make_param(4, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    spec = {"type": "int", "default": 1, "application": {"kind": "verilog_top_param", "target": "RV32E"}}
    with pytest.raises(ValueError, match="type conflict"):
        correlate_catalog_parameter(p, catalog_spec=spec)


def test_bool_source_value_not_bool():
    """A mismatched source value cannot corroborate a Boolean domain."""
    p = _make_param(5, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(1)  # int, not bool
    with pytest.raises(ValueError, match="type conflict"):
        correlate_catalog_parameter(p, source_evidence=src)


# ---------------------------------------------------------------------------
# Enum correlation
# ---------------------------------------------------------------------------

def test_enum_catalog_default():
    """Enum with catalog default: default is a candidate, unsupported without corroboration."""
    p = _make_param(6, "RS5", "AMOEXT", "enum", "AMO_A", "known_catalog_value",
                     "verilog_top_param", "AMOEXT")
    result = correlate_catalog_parameter(p)
    assert "AMO_A" in result.candidates
    assert result.disposition == "unsupported"  # catalog default alone


def test_enum_neutral_values_added():
    """Neutral spec values are added as candidates."""
    p = _make_param(7, "RS5", "AMOEXT", "enum", "AMO_A", "known_catalog_value",
                     "verilog_top_param", "AMOEXT")
    spec = _neutral_enum("AMOEXT", values=["AMO_OFF", "AMO_ZALRSC", "AMO_ZAAMO", "AMO_A"])
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert "AMO_A" in result.candidates  # from catalog default
    assert "AMO_OFF" in result.candidates  # from neutral spec
    assert "AMO_ZALRSC" in result.candidates
    assert "AMO_A" in result.candidates  # deduplicated


def test_enum_type_conflict():
    """Neutral spec type must match catalog enum type."""
    p = _make_param(8, "RS5", "AMOEXT", "enum", "AMO_A", "known_catalog_value",
                     "verilog_top_param", "AMOEXT")
    spec = {"type": "bool", "default": True, "application": {"kind": "verilog_top_param", "target": "AMOEXT"}}
    with pytest.raises(ValueError, match="type conflict"):
        correlate_catalog_parameter(p, catalog_spec=spec)


# ---------------------------------------------------------------------------
# Bounded integer correlation
# ---------------------------------------------------------------------------

def test_int_bounded_preserves_min_max_step():
    """Documented integer bounds are preserved exactly."""
    p = _make_param(9, "ibex", "ICacheSize", "int", 1024, "known_catalog_value",
                     "verilog_top_param", "ICacheSize")
    spec = _neutral_int("ICacheSize", min_val=0, max_val=4096, step=1024)
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.range_min == 0
    assert result.range_max == 4096
    assert result.range_step == 1024
    assert result.domain_kind == "catalog_correlated"
    # Candidates should be [0, 1024, 2048, 3072, 4096]
    assert result.candidates == (0, 1024, 2048, 3072, 4096)


def test_int_catalog_default_only_no_seed():
    """Integer catalog default alone: no seed, no candidates, unsupported."""
    p = _make_param(10, "ibex", "ICacheScrNumPrinceRoundsHalf", "int", 2, "known_catalog_value",
                     "verilog_top_param", "ICacheScrNumPrinceRoundsHalf")
    result = correlate_catalog_parameter(p)
    assert result.seed is None
    assert result.candidates == ()
    assert result.disposition == "unsupported"  # catalog default alone


# ---------------------------------------------------------------------------
# Trial window for unbounded source-corroborated integer
# ---------------------------------------------------------------------------

def test_int_source_corroborated_trial_window():
    """Source-corroborated int with no reviewed bound: trial window around seed."""
    p = _make_param(11, "ibex", "ICacheSize", "int", 1024, "known_catalog_value",
                     "verilog_top_param", "ICacheSize")
    src = _source(512)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.seed == 512
    assert result.seed_evidence_ref == "src:10"
    assert result.domain_kind == "trial_window"
    assert (result.range_min, result.range_max, result.range_step) == (None, None, None)
    # Trial window: seed first, then adjacent values through ±10%.
    window = max(1, 512 // 10)  # 51
    expected = (512, *(value for distance in range(1, window + 1)
                       for value in (512 - distance, 512 + distance)))
    assert result.candidates == expected


def test_int_source_corroborated_zero():
    """Zero seed: trial window should still work."""
    p = _make_param(12, "ibex", "ZeroParam", "int", 0, "known_catalog_value",
                     "verilog_top_param", "ZeroParam")
    src = _source(0)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.seed == 0
    window = max(1, 0 // 10)  # 1
    assert result.candidates == (0, 0 - window, 0 + window)


# ---------------------------------------------------------------------------
# Catalog-only default: never a seed
# ---------------------------------------------------------------------------

def test_catalog_default_never_becomes_seed():
    """Catalog default alone must never become a seed."""
    p = _make_param(13, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    result = correlate_catalog_parameter(p)
    assert result.seed is None
    assert result.seed_evidence_ref is None


def test_catalog_default_int_never_becomes_seed():
    """Integer catalog default alone must never become a seed."""
    p = _make_param(14, "ibex", "ICacheSize", "int", 1024, "known_catalog_value",
                     "verilog_top_param", "ICacheSize")
    result = correlate_catalog_parameter(p)
    assert result.seed is None


# ---------------------------------------------------------------------------
# Unknown null preservation
# ---------------------------------------------------------------------------

def test_unknown_null_preserved():
    """Unknown-null defaults stay unknown disposition."""
    p = _make_param(15, "vexriscv", "dcache_size_bytes", "int", None, "unknown_null",
                     "verilog_top_param", "dcache_size_bytes",
                     is_unknown_default=True, is_proposal_default=False)
    result = correlate_catalog_parameter(p)
    assert result.disposition == "unknown"
    assert result.domain_kind == "unknown"
    assert result.reason is not None
    assert "unknown_null_default" in result.reason
    assert result.candidates == ()


def test_unknown_null_no_seed():
    """Unknown null must never produce a seed."""
    p = _make_param(16, "vexriscv", "dcache_size_bytes", "int", None, "unknown_null",
                     "verilog_top_param", "dcache_size_bytes",
                     is_unknown_default=True, is_proposal_default=False)
    result = correlate_catalog_parameter(p)
    assert result.seed is None


# ---------------------------------------------------------------------------
# Unbound rows
# ---------------------------------------------------------------------------

def test_unbound_no_binding_unsupported():
    """Unbound row without reviewed binding: unsupported."""
    p = _make_param(17, "ibex", "LockstepOffset", "int", 0, "known_catalog_value",
                     "unbound", "", is_unbound=True)
    result = correlate_catalog_parameter(p)
    assert result.disposition == "unsupported"
    assert result.binding is None
    assert result.reason is not None
    assert "unbound" in result.reason


def test_unbound_with_neutral_binding_searchable():
    """Unbound row with neutral binding: searchable."""
    p = _make_param(18, "ibex", "LockstepOffset", "int", 0, "known_catalog_value",
                     "unbound", "", is_unbound=True)
    spec = _neutral_int("LockstepOffset")
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.disposition == "searchable"
    assert result.binding is not None
    assert result.binding["kind"] == "verilog_top_param"


def test_unbound_with_source_binding_searchable():
    """Unbound row with source binding: searchable."""
    p = _make_param(19, "ibex", "LockstepOffset", "int", 0, "known_catalog_value",
                     "unbound", "", is_unbound=True)
    src = _source(0)
    src["binding"] = {"kind": "verilog_top_param", "target": "LockstepOffset"}
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.disposition == "searchable"
    assert result.binding is not None


# ---------------------------------------------------------------------------
# Family/name/type conflicts
# ---------------------------------------------------------------------------

def test_type_conflict_rejected():
    """Type conflict between catalog and neutral spec: rejected."""
    p = _make_param(20, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    spec = {"type": "int", "default": 1, "application": {"kind": "verilog_top_param", "target": "RV32E"}}
    with pytest.raises(ValueError, match="type conflict"):
        correlate_catalog_parameter(p, catalog_spec=spec)


def test_no_type_conflict_when_types_match():
    """Matching types: no conflict."""
    p = _make_param(21, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    spec = _neutral_bool("RV32E")
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.family == "ibex"
    assert result.name == "RV32E"


# ---------------------------------------------------------------------------
# Evidence references
# ---------------------------------------------------------------------------

def test_evidence_refs_deduplicated():
    """Evidence references are deduplicated."""
    p = _make_param(22, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E",
                     catalog_source_ref="test:1",
                     audit_evidence_references="test:1",
                     disposition_evidence=("test:1",))
    result = correlate_catalog_parameter(p)
    refs = result.evidence_refs
    assert len(refs) == len(set(refs))  # no duplicates


def test_evidence_refs_includes_source():
    """Source evidence ref is included."""
    p = _make_param(23, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(True, evidence_ref="src:50")
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert "src:50" in result.evidence_refs


def test_no_evidence_raises():
    """No evidence references at all: raises ValueError."""
    p = _make_param(24, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E",
                     catalog_source_ref="",
                     audit_evidence_references="",
                     disposition_evidence=())
    with pytest.raises(ValueError, match="no evidence references"):
        correlate_catalog_parameter(p)


# ---------------------------------------------------------------------------
# Catalog ID and SHA
# ---------------------------------------------------------------------------

def test_catalog_id_preserved():
    """Catalog ID is preserved from the parameter."""
    p = _make_param(25, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    result = correlate_catalog_parameter(p)
    assert result.catalog_id == "parameter:025"


def test_source_sha256_preserved():
    """Source SHA-256 is preserved from source evidence."""
    p = _make_param(26, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(True, sha256="b" * 64)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.source_sha256 == "b" * 64


# ---------------------------------------------------------------------------
# DomainEvidence validation
# ---------------------------------------------------------------------------

def test_domain_evidence_to_dict_valid():
    """Result must be a valid DomainEvidence (passes validation)."""
    p = _make_param(27, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(True)
    result = correlate_catalog_parameter(p, source_evidence=src)
    d = result.to_dict()
    assert d["family"] == "ibex"
    assert d["name"] == "RV32E"
    assert d["value_type"] == "bool"
    assert d["domain_kind"] == "catalog_correlated"
    assert d["disposition"] == "searchable"
    assert d["seed"] is True


def test_domain_evidence_unknown_valid():
    """Unknown disposition must also be valid DomainEvidence."""
    p = _make_param(28, "vexriscv", "dcache_size_bytes", "int", None, "unknown_null",
                     "verilog_top_param", "dcache_size_bytes",
                     is_unknown_default=True, is_proposal_default=False)
    result = correlate_catalog_parameter(p)
    d = result.to_dict()
    assert d["disposition"] == "unknown"
    assert d["domain_kind"] == "unknown"


# ---------------------------------------------------------------------------
# Unsupported catalog type
# ---------------------------------------------------------------------------

def test_unsupported_catalog_type():
    """Unsupported catalog type raises ValueError."""
    p = _make_param(29, "ibex", "BadType", "float", 1.0, "known_catalog_value",
                     "verilog_top_param", "BadType")
    with pytest.raises(ValueError, match="unsupported catalog type"):
        correlate_catalog_parameter(p)


# ---------------------------------------------------------------------------
# Invalid inputs
# ---------------------------------------------------------------------------

def test_invalid_catalog_spec():
    """Non-mapping catalog spec raises ValueError."""
    p = _make_param(30, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    with pytest.raises(ValueError, match="neutral catalog spec must be a mapping"):
        correlate_catalog_parameter(p, catalog_spec="not a mapping")


def test_invalid_source_evidence():
    """Non-mapping source evidence raises ValueError."""
    p = _make_param(31, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    with pytest.raises(ValueError, match="source declaration evidence must be a mapping"):
        correlate_catalog_parameter(p, source_evidence="not a mapping")


# ---------------------------------------------------------------------------
# Batch correlation
# ---------------------------------------------------------------------------

def test_batch_correlation():
    """Batch correlates all parameters with per-key specs."""
    p1 = _make_param(32, "ibex", "RV32E", "bool", True, "known_catalog_value",
                      "verilog_top_param", "RV32E")
    p2 = _make_param(33, "ibex", "ICacheSize", "int", 1024, "known_catalog_value",
                      "verilog_top_param", "ICacheSize")
    specs = {
        "ibex.RV32E": _neutral_bool("RV32E"),
        "ibex.ICacheSize": _neutral_int("ICacheSize", min_val=0, max_val=4096, step=1024),
    }
    results = correlate_batch((p1, p2), catalog_specs=specs)
    assert len(results) == 2
    assert results[0].name == "RV32E"
    assert results[0].seed is None  # neutral catalog default is not a reviewed preset
    assert results[1].range_min == 0
    assert results[1].range_max == 4096


def test_batch_no_specs():
    """Batch with no specs: all catalog-only."""
    p1 = _make_param(34, "ibex", "RV32E", "bool", True, "known_catalog_value",
                      "verilog_top_param", "RV32E")
    results = correlate_batch((p1,))
    assert len(results) == 1
    assert results[0].seed is None


# ---------------------------------------------------------------------------
# Integration: real ledger parameters
# ---------------------------------------------------------------------------

def test_real_ledger_ibex_bool():
    """Real ledger Ibex RV32E parameter with source evidence."""
    ledger = adapt_ledger()
    rv32e = next(p for p in ledger.parameters if p.family == "ibex" and p.parameter == "RV32E")
    assert rv32e.catalog_type == "bool"
    src = _source(True)
    result = correlate_catalog_parameter(rv32e, source_evidence=src)
    assert result.candidates == (True, False)
    assert result.seed is True
    assert result.disposition == "searchable"


def test_real_ledger_ibex_int():
    """Real ledger Ibex DbgHwBreakNum parameter with neutral spec."""
    ledger = adapt_ledger()
    hw_break = next(p for p in ledger.parameters if p.family == "ibex" and p.parameter == "DbgHwBreakNum")
    spec = _neutral_int("DbgHwBreakNum", min_val=0, max_val=8, step=1)
    result = correlate_catalog_parameter(hw_break, catalog_spec=spec)
    assert result.range_min == 0
    assert result.range_max == 8
    assert result.range_step == 1


def test_real_ledger_vexriscv_unknown():
    """Real ledger VexRiscv unknown-null parameter stays unknown."""
    ledger = adapt_ledger()
    dcache = next(p for p in ledger.parameters
                  if p.family == "vexriscv" and p.parameter == "dcache_size_bytes")
    assert dcache.is_unknown_default
    result = correlate_catalog_parameter(dcache)
    assert result.disposition == "unknown"
    assert result.domain_kind == "unknown"


def test_real_ledger_unbound():
    """Real ledger unbound parameter stays unsupported without binding."""
    ledger = adapt_ledger()
    lockstep = next(p for p in ledger.parameters
                    if p.family == "ibex" and p.parameter == "LockstepOffset")
    assert lockstep.is_unbound
    result = correlate_catalog_parameter(lockstep)
    assert result.disposition == "unsupported"


def test_real_ledger_enum():
    """Real ledger RS5 AMOEXT enum parameter."""
    ledger = adapt_ledger()
    amo = next(p for p in ledger.parameters if p.family == "RS5" and p.parameter == "AMOEXT")
    assert amo.catalog_type == "enum"
    assert amo.catalog_default == "AMO_A"
    result = correlate_catalog_parameter(amo)
    assert "AMO_A" in result.candidates


def test_real_ledger_batch_all():
    """Batch correlation over the full ledger denominator."""
    ledger = adapt_ledger()
    assert ledger.denominator == 179
    results = correlate_batch(ledger.parameters)
    assert len(results) == 179
    # Verify all are valid DomainEvidence
    for d in results:
        d.to_dict()  # should not raise


def test_real_ledger_unknown_count():
    """Real ledger: exactly 4 unknown defaults."""
    ledger = adapt_ledger()
    results = correlate_batch(ledger.parameters)
    unknown_count = sum(1 for d in results if d.disposition == "unknown")
    assert unknown_count == 4


def test_real_ledger_unbound_count():
    """Real ledger: unbound rows are unsupported without binding."""
    ledger = adapt_ledger()
    results = correlate_batch(ledger.parameters)
    unbound_results = [d for d in results if d.disposition == "unsupported" and d.reason and "unbound" in d.reason]
    # At least some unbound params
    assert len(unbound_results) >= 1


def test_real_ledger_catalog_default_no_seed():
    """Real ledger: catalog-only params have no seed."""
    ledger = adapt_ledger()
    results = correlate_batch(ledger.parameters)
    for d in results:
        if d.disposition == "unknown":
            continue  # unknown has no seed by design
        if d.domain_kind == "declared":
            assert d.seed is None, f"{d.family}.{d.name} should not have a seed"


def test_real_ledger_source_corroborated_bool():
    """Real ledger: source-corroborated bool gets both candidates."""
    ledger = adapt_ledger()
    rv32e = next(p for p in ledger.parameters if p.family == "ibex" and p.parameter == "RV32E")
    src = _source(True)
    result = correlate_catalog_parameter(rv32e, source_evidence=src)
    assert result.candidates == (True, False)


# ---------------------------------------------------------------------------
# Range type
# ---------------------------------------------------------------------------

def test_range_type_bounded():
    """Range type with neutral spec: bounded candidates."""
    p = _make_param(35, "ibex", "RangeParam", "range", 10, "known_catalog_value",
                     "verilog_top_param", "RangeParam")
    spec = {"type": "range", "min": 0, "max": 30, "step": 10,
            "application": {"kind": "verilog_top_param", "target": "RangeParam"}}
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.candidates == (0, 10, 20, 30)
    assert result.range_min == 0
    assert result.range_max == 30
    assert result.range_step == 10


# ---------------------------------------------------------------------------
# Private recipe binding
# ---------------------------------------------------------------------------

def test_private_recipe_binding():
    """Private recipe binding is preserved; catalog-only is unsupported."""
    p = _make_param(36, "flute", "BTB_Num_Sets", "int", 4, "known_catalog_value",
                     "private_recipe", "flute")
    result = correlate_catalog_parameter(p)
    assert result.binding == {"kind": "private_recipe", "recipe": "flute"}
    # Catalog default alone: unsupported even with binding
    assert result.disposition == "unsupported"
    # But with source corroboration: searchable
    src = _source(4)
    result2 = correlate_catalog_parameter(p, source_evidence=src)
    assert result2.disposition == "searchable"


# ---------------------------------------------------------------------------
# Trial window edge cases
# ---------------------------------------------------------------------------

def test_trial_window_small_seed():
    """Small seed value: trial window uses minimum window size."""
    p = _make_param(37, "ibex", "SmallInt", "int", 1, "known_catalog_value",
                     "verilog_top_param", "SmallInt")
    src = _source(1)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.seed == 1
    window = max(1, 1 // 10)  # 1
    assert result.candidates == (1, 0, 2)


@pytest.mark.parametrize("catalog_type", ["int", "range"])
def test_huge_documented_range_is_sampled_with_exact_metadata(catalog_type):
    p = _make_param(50, "ibex", "Huge", catalog_type, 0, "known_catalog_value",
                    "verilog_top_param", "Huge")
    spec = {"type": catalog_type, "min": 5, "max": 10**30 + 7, "step": 3}
    result = correlate_catalog_parameter(p, catalog_spec=spec, candidate_cap=5)
    count = (spec["max"] - 5) // 3 + 1
    assert result.candidates == tuple(5 + (i * (count - 1) // 4) * 3 for i in range(5))
    assert (result.range_min, result.range_max, result.range_step) == (5, 10**30 + 7, 3)
    assert result.domain_kind == "catalog_correlated"


def test_huge_source_seed_has_bounded_seed_first_trial_window():
    p = _make_param(51, "ibex", "HugeSeed", "int", 0, "known_catalog_value",
                    "verilog_top_param", "HugeSeed")
    seed = 10**30
    result = correlate_catalog_parameter(p, source_evidence=_source(seed), candidate_cap=4)
    assert result.candidates == (seed, seed - 1, seed + 1, seed - 2)
    assert result.domain_kind == "trial_window"
    assert (result.range_min, result.range_max, result.range_step) == (None, None, None)


def test_unbounded_range_type_uses_trial_window():
    p = _make_param(56, "ibex", "RangeSeed", "range", 4, "known_catalog_value",
                    "verilog_top_param", "RangeSeed")
    result = correlate_catalog_parameter(p, source_evidence=_source(4), candidate_cap=2)
    assert result.candidates == (4, 3)
    assert result.domain_kind == "trial_window"
    assert (result.range_min, result.range_max, result.range_step) == (None, None, None)


@pytest.mark.parametrize("field,value", [
    ("min", True), ("max", "10"), ("step", False), ("step", "2"),
    ("step", 0), ("step", -1), ("min", 11),
])
def test_malformed_documented_bounds_fail_closed(field, value):
    p = _make_param(52, "ibex", "Malformed", "int", 0, "known_catalog_value",
                    "verilog_top_param", "Malformed")
    spec = {"type": "int", "min": 0, "max": 10, "step": 1}
    spec[field] = value
    with pytest.raises(ValueError):
        correlate_catalog_parameter(p, catalog_spec=spec)


def test_partial_documented_bounds_and_invalid_caps_fail_closed():
    p = _make_param(53, "ibex", "Partial", "int", 0, "known_catalog_value",
                    "verilog_top_param", "Partial")
    for spec in ({"type": "int", "min": 0}, {"type": "int", "step": 2}):
        with pytest.raises(ValueError, match="bounds and step must be integers"):
            correlate_catalog_parameter(p, catalog_spec=spec)
    for cap in (0, -1, True, "5"):
        with pytest.raises(ValueError, match="candidate_cap"):
            correlate_catalog_parameter(p, candidate_cap=cap)


def test_batch_passes_candidate_cap_and_keeps_order():
    params = tuple(_make_param(row, "ibex", f"P{row}", "int", 0,
                               "known_catalog_value", "verilog_top_param", f"P{row}")
                   for row in (54, 55))
    specs = {f"ibex.P{row}": {"type": "int", "min": 0, "max": 1000}
             for row in (54, 55)}
    results = correlate_batch(params, catalog_specs=specs, candidate_cap=2)
    assert tuple(result.name for result in results) == ("P54", "P55")
    assert all(result.candidates == (0, 1000) and result.range_step == 1
               for result in results)


# ---------------------------------------------------------------------------
# Neutral spec without default
# ---------------------------------------------------------------------------

def test_neutral_spec_no_default():
    """Neutral spec without default: no seed from spec."""
    p = _make_param(38, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    spec = {"type": "bool", "application": {"kind": "verilog_top_param", "target": "RV32E"}}
    result = correlate_catalog_parameter(p, catalog_spec=spec)
    assert result.seed is None  # no source, no neutral default


# ---------------------------------------------------------------------------
# Catalog-only default with source: seed from source, not catalog
# ---------------------------------------------------------------------------

def test_catalog_default_with_source_seed_from_source():
    """When both catalog default and source exist: seed from source."""
    p = _make_param(39, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E")
    src = _source(False)
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.seed is False  # from source, not catalog default


# ---------------------------------------------------------------------------
# Evidence ref from source with no catalog ref
# ---------------------------------------------------------------------------

def test_source_only_evidence_ref():
    """Source evidence ref used when catalog refs are empty."""
    p = _make_param(40, "ibex", "RV32E", "bool", True, "known_catalog_value",
                     "verilog_top_param", "RV32E",
                     catalog_source_ref="",
                     audit_evidence_references="",
                     disposition_evidence=("test:1",))
    src = _source(True, evidence_ref="rtl/ibex_core.sv:42")
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert "rtl/ibex_core.sv:42" in result.evidence_refs
    assert "test:1" in result.evidence_refs


# ---------------------------------------------------------------------------
# Regression: step=0 causes infinite loop (defect fix)
# ---------------------------------------------------------------------------

def test_int_step_zero_raises():
    """Neutral spec step=0 must raise before any enumeration."""
    p = _make_param(41, "ibex", "StepZero", "int", 10, "known_catalog_value",
                      "verilog_top_param", "StepZero")
    spec = {"type": "int", "min": 0, "max": 100, "step": 0,
            "application": {"kind": "verilog_top_param", "target": "StepZero"}}
    with pytest.raises(ValueError, match="step must be a positive integer"):
        correlate_catalog_parameter(p, catalog_spec=spec)


def test_range_step_zero_raises():
    """Range type with neutral spec step=0 must raise before enumeration."""
    p = _make_param(42, "ibex", "RangeStepZero", "range", 10, "known_catalog_value",
                      "verilog_top_param", "RangeStepZero")
    spec = {"type": "range", "min": 0, "max": 30, "step": 0,
            "application": {"kind": "verilog_top_param", "target": "RangeStepZero"}}
    with pytest.raises(ValueError, match="step must be a positive integer"):
        correlate_catalog_parameter(p, catalog_spec=spec)


# ---------------------------------------------------------------------------
# Regression: source value without evidence_ref/digest accepted (defect fix)
# ---------------------------------------------------------------------------

def test_source_value_no_evidence_ref_rejected():
    """Source evidence with value but no evidence_ref must be rejected."""
    p = _make_param(43, "ibex", "NoRef", "int", 100, "known_catalog_value",
                      "verilog_top_param", "NoRef")
    src = {"value": 512, "source_sha256": "a" * 64}
    with pytest.raises(ValueError, match="must include a nonempty evidence_ref"):
        correlate_catalog_parameter(p, source_evidence=src)


def test_source_value_no_sha256_rejected():
    """Source evidence with value but no source_sha256 must be rejected."""
    p = _make_param(44, "ibex", "NoSha", "int", 100, "known_catalog_value",
                      "verilog_top_param", "NoSha")
    src = {"value": 512, "evidence_ref": "src:10"}
    with pytest.raises(ValueError, match="must include a source_sha256"):
        correlate_catalog_parameter(p, source_evidence=src)


def test_source_value_no_ref_no_sha_rejected():
    """Source evidence with value but neither ref nor sha256 must be rejected."""
    p = _make_param(45, "ibex", "NoRefNoSha", "int", 100, "known_catalog_value",
                      "verilog_top_param", "NoRefNoSha")
    src = {"value": 512}
    with pytest.raises(ValueError, match="must include a source_sha256"):
        correlate_catalog_parameter(p, source_evidence=src)


def test_source_invalid_sha256_rejected():
    """Source evidence with invalid SHA-256 must be rejected."""
    p = _make_param(46, "ibex", "BadSha", "int", 100, "known_catalog_value",
                      "verilog_top_param", "BadSha")
    src = {"value": 512, "evidence_ref": "src:10", "source_sha256": "notahash"}
    with pytest.raises(ValueError, match="valid 64-char hex digest"):
        correlate_catalog_parameter(p, source_evidence=src)


# ---------------------------------------------------------------------------
# Regression: cross-family/source evidence accepted as corroboration (defect fix)
# ---------------------------------------------------------------------------

def test_source_family_conflict_rejected():
    """Source evidence with different family must be rejected."""
    p = _make_param(47, "ibex", "RV32E", "bool", True, "known_catalog_value",
                      "verilog_top_param", "RV32E")
    src = {"value": True, "evidence_ref": "src:10", "source_sha256": "a" * 64,
           "family": "vexriscv"}
    with pytest.raises(ValueError, match="family conflict"):
        correlate_catalog_parameter(p, source_evidence=src)


def test_source_name_conflict_rejected():
    """Source evidence with different name must be rejected."""
    p = _make_param(48, "ibex", "RV32E", "bool", True, "known_catalog_value",
                      "verilog_top_param", "RV32E")
    src = {"value": True, "evidence_ref": "src:10", "source_sha256": "a" * 64,
           "name": "SomeOtherParam"}
    with pytest.raises(ValueError, match="name conflict"):
        correlate_catalog_parameter(p, source_evidence=src)


def test_source_matching_family_name_accepted():
    """Source evidence with matching family/name must be accepted."""
    p = _make_param(49, "ibex", "RV32E", "bool", True, "known_catalog_value",
                      "verilog_top_param", "RV32E")
    src = {"value": True, "evidence_ref": "src:10", "source_sha256": "a" * 64,
           "family": "ibex", "name": "RV32E"}
    result = correlate_catalog_parameter(p, source_evidence=src)
    assert result.seed is True
    assert result.disposition == "searchable"


@pytest.mark.parametrize("source", [
    {"value": 1, "evidence_ref": "rtl:1", "source_sha256": "a" * 64},
    {"value": True, "type": "int", "evidence_ref": "rtl:1", "source_sha256": "a" * 64},
])
def test_source_type_conflict_cannot_correlate(source):
    p = _make_param(50, "ibex", "RV32E", "bool", True, "known_catalog_value",
                    "verilog_top_param", "RV32E")
    with pytest.raises(ValueError, match="type conflict"):
        correlate_catalog_parameter(p, source_evidence=source)
