"""Focused Phase 7A identity and isolated publication checks."""

import json

import pytest

from processor_discover.core.phase7_variants import (
    normalize_source_identity, parse_variant_request, publish_variant,
    repository_key, select_variant_candidate, variant_id,
)
from processor_discover.core.api import CandidateResult


SOURCE = "https://example.invalid/team/two-cpus.git"


def _flat(top: str, file: str) -> dict:
    return {"name": "two-cpus", "folder": "two-cpus", "repository": SOURCE,
            "top_module": top, "sim_files": [file]}


def test_two_cpu_identities_and_neutral_files(tmp_path):
    assert normalize_source_identity(SOURCE) == normalize_source_identity(
        "https://EXAMPLE.invalid/team/two-cpus/?unused=1")
    assert repository_key(SOURCE) != repository_key("https://example.invalid/other/two-cpus.git")
    choices = [{"top_module": "CpuA", "top_file": "rtl/a.v"},
               {"top_module": "CpuB", "top_file": "rtl/b.v"}]
    request = parse_variant_request({"schema_version": "1.0", "variants": choices}, max_variants=2)
    published = [publish_variant(tmp_path, SOURCE, choice, _flat(top, file), validated=True,
                                 source_revision="rev-a")
                 for choice, top, file in zip(request.variants, ("CpuA", "CpuB"),
                                               ("rtl/a.v", "rtl/b.v"))]
    assert len({p.variant_id for p in published}) == 2
    assert len({p.config_key for p in published}) == 2
    assert len({p.path for p in published}) == 2
    for item in published:
        document = json.loads(item.path.read_text())
        assert document["kind"] == "core-config" and document["schema_version"] == "1.1.0"
        assert document["config_key"] == item.config_key
        assert document["source_revision"] == "rev-a"
        assert item.path.parent == tmp_path / "variants" / item.repository_key
    assert variant_id(choices[0]) == variant_id({**choices[0]})
    assert variant_id(choices[0]) == variant_id({**choices[0], "top_file": "rtl/./a.v"})
    assert variant_id(choices[0]) != variant_id({**choices[0], "preset_id": "debug"})


def test_duplicate_top_disambiguation_and_ambiguity(tmp_path):
    base = {"top_module": "Cpu"}
    choices = [base, {**base, "dependency_target": "sim"},
               {**base, "top_file": "other/Cpu.v"},
               {**base, "selected_values": {"WIDTH": 32}, "family": "cpu", "catalog": {"x": 1}}]
    assert len({variant_id(c) for c in choices}) == 4
    assert variant_id(choices[3]) == variant_id({**choices[3], "catalog": {"changed": True}})
    attempts = [CandidateResult(top_module="Cpu", top_file="rtl/Cpu.v",
                                files=["rtl/Cpu.v"], status="compilation_success"),
                CandidateResult(top_module="Cpu", top_file="other/Cpu.v",
                                files=["other/Cpu.v"], status="compilation_success")]
    assert attempts[0].candidate_id != attempts[1].candidate_id
    with pytest.raises(ValueError, match="unambiguous"):
        select_variant_candidate(base, attempts)
    assert select_variant_candidate({**base, "top_file": "other/Cpu.v"}, attempts) is attempts[1]
    assert select_variant_candidate(base, [attempts[0]]) is attempts[0]
    with pytest.raises(ValueError, match="unambiguous"):
        publish_variant(tmp_path, SOURCE, base, _flat("Cpu", "Cpu.v"),
                        validated=True, ambiguous=True)
    assert not (tmp_path / "variants").exists()


def test_failed_sibling_and_invalid_request_do_not_mutate_valid_file(tmp_path):
    good = {"top_module": "CpuA", "top_file": "a.v"}
    bad = {"top_module": "CpuB", "top_file": "b.v"}
    item = publish_variant(tmp_path, SOURCE, good, _flat("CpuA", "a.v"), validated=True)
    original = item.path.read_bytes()
    with pytest.raises(ValueError, match="validated"):
        publish_variant(tmp_path, SOURCE, bad, _flat("CpuB", "b.v"), validated=False)
    assert item.path.read_bytes() == original
    assert not (item.path.parent / f"{variant_id(bad)}.json").exists()
    with pytest.raises(ValueError, match="selected values require"):
        parse_variant_request({"schema_version": "1.0", "variants":
                               [good, {"top_module": "CpuB", "selected_values": {"WIDTH": 32}}]},
                              max_variants=1)
    assert item.path.read_bytes() == original


def test_bounded_order_and_legacy_path_untouched(tmp_path):
    legacy = tmp_path / "two-cpus.json"
    legacy.write_bytes(b"old single-core bytes\n")
    choices = [{"top_module": "A"}, {"top_module": "B"}]
    request = parse_variant_request({"schema_version": "1.0", "variants": choices})
    assert request.variants == (choices[0],) and request.untried == (choices[1],)
    publish_variant(tmp_path, SOURCE, choices[0], _flat("A", "a.v"), validated=True)
    assert legacy.read_bytes() == b"old single-core bytes\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["two-cpus.json", "variants"]
    with pytest.raises(ValueError, match="duplicate"):
        parse_variant_request({"schema_version": "1.0", "variants": [choices[0], choices[0]]},
                              max_variants=1)
    with pytest.raises(ValueError, match="repository-relative"):
        parse_variant_request({"schema_version": "1.0", "variants":
                               [{"top_module": "A", "top_file": "../outside.v"}]})


def test_variant_keeps_selected_simulation_options(tmp_path):
    item = publish_variant(tmp_path, SOURCE, {"top_module": "Cpu"},
        _flat("Cpu", "Cpu.sv"), validated=True,
        tool_options={"simulation": {"defines": ["SIMULATION"],
                                     "flags": {"verilator": ["-Wno-fatal"]}}})
    document = json.loads(item.path.read_text())
    assert document["tool_options"]["simulation"] == {
        "defines": ["SIMULATION"], "flags": {"verilator": ["-Wno-fatal"]}}
