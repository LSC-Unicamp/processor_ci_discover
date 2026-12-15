import copy

from processor_discover.reporting.wrapper_handoff import (
    build_handoff_reference, verify_handoff_reference,
)


def _report():
    selected = {
        "candidate_id": "candidate-1", "status": "compilation_success",
        "top_module": "Cpu", "top_file": "rtl/cpu.sv",
        "files": ["rtl/pkg.sv", "rtl/cpu.sv"],
        "include_dirs": ["rtl/include"], "extra_flags": ["-DSIM"],
        "parameters": {"WIDTH": 32, "ENABLE": False},
    }
    return {
        "report_id": "report-1", "final_status": "success",
        "successful_candidate": selected, "candidates": [copy.deepcopy(selected)],
        "source_revision": "abc123", "source_dirty": False,
        "provenance_records": [
            {"property": "two_memory", "value": False,
             "origin": "bootstrap_assumption", "status": "declared"},
            {"property": "split_instruction_data", "value": True,
             "origin": "explicit_claim", "status": "declared",
             "evidence_reference": "report:ports:3"},
        ],
    }


def test_validated_selection_is_ordered_and_verifiable_without_mutating_report():
    report = _report()
    before = copy.deepcopy(report)
    reference = build_handoff_reference(report)
    value = reference.to_dict()
    assert report == before
    assert value["status"] == "available"
    assert value["selected_candidate"]["effective_files"] == ["rtl/pkg.sv", "rtl/cpu.sv"]
    assert value["selected_candidate"]["parameters"] == [
        {"name": "WIDTH", "value": 32}, {"name": "ENABLE", "value": False}]
    assert value["ambiguity"] == {
        "kind": "bootstrap_two_memory_vs_split_ports", "evidence_refs": ["report:ports:3"]}
    assert verify_handoff_reference(value)
    value["selected_candidate"]["effective_files"].append("tampered.sv")
    assert not verify_handoff_reference(value)
    assert reference.to_dict()["selected_candidate"]["effective_files"] == ["rtl/pkg.sv", "rtl/cpu.sv"]


def test_failed_or_unlisted_candidate_cannot_become_available():
    report = _report()
    report["successful_candidate"]["status"] = "failure"
    assert build_handoff_reference(report).to_dict()["status"] == "unavailable"
    report = _report()
    report["candidates"] = []
    assert build_handoff_reference(report).to_dict()["selected_candidate"] is None
    report["final_status"] = "blocked"
    assert build_handoff_reference(report).to_dict()["status"] == "blocked"


def test_explicit_null_connection_is_distinct_from_missing_and_not_synthesized():
    report = _report()
    missing = build_handoff_reference(report).to_dict()
    assert missing["connection_candidates"] == {"state": "omitted"}
    report["connection_candidates"] = None
    explicit_null = build_handoff_reference(report).to_dict()
    assert explicit_null["connection_candidates"] == {"state": "null", "value": None}
    assert explicit_null["digest"] != missing["digest"]
    report["connection_candidates"] = [{"source": None, "target": "cpu.data"}]
    present = build_handoff_reference(report).to_dict()
    assert present["connection_candidates"]["value"][0]["source"] is None
    assert present["connection_candidates"]["state"] == "present"


def test_ambiguity_requires_explicit_structured_split_evidence():
    report = _report()
    report["provenance_records"] = report["provenance_records"][:1]
    report["provenance"] = {"note": "split instruction and data ports"}
    assert build_handoff_reference(report).to_dict()["ambiguity"] is None


def test_request_path_hint_requires_complete_source_pinned_groups():
    report = _report()
    ports = []
    for prefix in ("instr_", "data_"):
        for suffix, direction in (("req_o", "output"), ("addr_o", "output"),
                                  ("rdata_i", "input"), ("gnt_i", "input")):
            ports.append({"name": prefix + suffix, "direction": direction,
                          "status": "observed", "ambiguous": False,
                          "width_or_type_text": "[31:0]"})
    report["interface_clues"] = {
        "status": "observed", "candidate_id": "candidate-1", "top_module": "Cpu",
        "top_file": "rtl/cpu.sv", "source_revision": "abc123",
        "top_file_sha256": "a" * 64, "ports": ports,
    }
    hint = build_handoff_reference(report).to_dict()["request_path_candidate"]
    assert hint["status"] == "source_candidate"
    assert hint["request_path_count"] == 2
    assert hint["second_request_path"] is True
    assert hint["roles"]["data"] == ["data_req_o", "data_addr_o", "data_rdata_i", "data_gnt_i"]
    report["interface_clues"]["ports"] = [
        {**port, "direction": "out" if port["direction"] == "output" else "in"}
        for port in ports]
    assert build_handoff_reference(report).to_dict()["request_path_candidate"]["request_path_count"] == 2
    report["interface_clues"]["ports"] = ports[:-1]
    assert build_handoff_reference(report).to_dict()["request_path_candidate"]["status"] == "unknown"
    report["interface_clues"]["ports"] = ports
    report["interface_clues"]["top_file_sha256"] = "bad"
    assert build_handoff_reference(report).to_dict()["request_path_candidate"]["second_request_path"] is None
