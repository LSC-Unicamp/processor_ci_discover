"""Focused DIS-03 evidence and uncertainty checks."""

import pytest

from processor_discover.sources.provisional_clues import Observation, build_provisional_clues


def observed(kind, value, ref, origin="source_declaration"):
    return Observation(kind, value, origin, ref, "rev123")


def test_missing_clues_are_unknown_without_bootstrap_facts():
    clues = build_provisional_clues([], source_revision="rev123")
    assert [clue.clue_type for clue in clues] == ["source", "top", "isa", "clock"]
    assert all(clue.status == "unknown" and clue.value is None for clue in clues)
    assert all(clue.source_revision == "rev123" for clue in clues)
    assert not {"boot", "memory", "topology", "pipeline"} & {c.clue_type for c in clues}


def test_conflicting_isa_and_top_keep_each_revision_and_evidence():
    clues = build_provisional_clues([
        observed("top", "CoreA", "rtl/a.sv:1"),
        observed("top", "CoreB", "rtl/b.sv:1"),
        observed("isa", "rv32e", "rtl/a.sv:8"),
        observed("isa", "rv64imac", "rtl/b.sv:8"),
    ], source_revision="rev123")
    assert [(c.value, c.evidence_reference) for c in clues if c.clue_type == "top"] == [
        ("CoreA", "rtl/a.sv:1"), ("CoreB", "rtl/b.sv:1")]
    assert all(c.status == "conflicting" for c in clues if c.clue_type in {"top", "isa"})
    assert all(c.source_revision == "rev123" for c in clues)


def test_source_and_clock_declarations_remain_provisional():
    clues = build_provisional_clues([
        observed("source", "rtl/pkg.sv", "manifest:2"),
        observed("source", "rtl/cpu.sv", "manifest:3"),
        observed("clock", "50 MHz", "rtl/cpu.sv:9", "lint"),
    ], source_revision="rev123")
    assert [c.value for c in clues if c.clue_type == "source"] == ["rtl/pkg.sv", "rtl/cpu.sv"]
    assert [c.to_dict()["status"] for c in clues if c.clue_type == "clock"] == ["declared"]
    assert all(c.status != "validated" for c in clues)


def test_effective_defaults_cannot_be_observations():
    with pytest.raises(ValueError, match="unsupported"):
        build_provisional_clues([observed("isa", "rv32i", "config:march",
                                          "bootstrap_assumption")], source_revision="rev123")
    with pytest.raises(ValueError, match="incomplete"):
        build_provisional_clues([observed("isa", "rv64i", "")], source_revision="rev123")
