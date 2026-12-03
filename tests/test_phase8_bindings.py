"""Focused accounting and safe binding boundary for reviewed Phase 8C rows."""

from dataclasses import replace

import pytest

from processor_discover.core.phase7_catalog_parameters import adapt_ledger
from processor_discover.core.phase8_bindings import classify_unbound


def _by_id():
    review = classify_unbound(adapt_ledger())
    return review, {row.catalog_id: row for row in review.rows}


def test_all_frozen_unbound_rows_have_one_evidenced_disposition():
    source_only = ({"name": "source_only", "source_ref": "fixture.sv:1"},)
    review = classify_unbound(adapt_ledger(), source_only_declarations=source_only)
    assert review.denominator == 179
    assert len(review.rows) == 48
    assert {row.catalog_id for row in review.rows} == {
        f"parameter:{number:03d}" for number in range(132, 180)}
    assert review.counts == {"searchable": 24, "unsupported": 9, "unknown": 15}
    assert review.source_only_declarations == source_only
    assert all(row.reason and len(row.evidence_refs) == 3
               and all(row.evidence_refs) for row in review.rows)
    assert all(bool(row.binding) == (row.status == "searchable") for row in review.rows)


def test_hdl_and_generic_bindings_name_proven_top_targets():
    _, rows = _by_id()
    assert rows["parameter:132"].binding == {"kind": "verilog_top_param", "target": "DEBUG"}
    assert rows["parameter:140"].binding == {"kind": "verilog_top_param", "target": "NUM_BTB_ENTRIES_W"}
    assert rows["parameter:164"].binding == {"kind": "verilog_top_param", "target": "BOOT_ADDRESS"}
    assert rows["parameter:175"].binding == {"kind": "vhdl_generic", "target": "RISCV_ISA_Zmmul"}
    assert rows["parameter:177"].binding == {"kind": "vhdl_generic", "target": "CPU_RF_ARCH_SEL"}


def test_stage_macro_is_simulation_define_and_unproven_macro_has_no_binding():
    _, rows = _by_id()
    assert rows["parameter:166"].binding == {
        "kind": "stage_define", "stage": "simulation", "target": "ENABLE_FPU",
        "neutral_path": "tool_options.simulation.defines"}
    assert rows["parameter:144"].binding["target"] == "__BIG__"
    assert rows["parameter:145"].status == "unknown"  # zero versus absent
    assert rows["parameter:145"].binding is None
    assert rows["parameter:148"].status == "unsupported"  # header defines it


def test_generator_candidate_and_internal_values_do_not_fabricate_binding():
    _, rows = _by_id()
    for number in (154, 155, 156, 157, 162, 163):
        row = rows[f"parameter:{number:03d}"]
        assert row.status == "unknown"
        assert row.input_class == "generator_recipe_input"
        assert row.binding is None
    for number in (158, 159, 160, 170, 171, 179):
        row = rows[f"parameter:{number:03d}"]
        assert row.status == "unsupported"
        assert row.binding is None
    assert rows["parameter:176"].status == "unknown"  # derived CPU generic
    assert rows["parameter:176"].binding is None


def test_changed_ledger_fails_closed_instead_of_binding_an_unreviewed_name():
    ledger = adapt_ledger()
    changed = replace(ledger, parameters=tuple(
        replace(row, parameter="NOT_DEBUG") if row.id == "parameter:132" else row
        for row in ledger.parameters))
    with pytest.raises(ValueError, match="names differ"):
        classify_unbound(changed)
