"""Read-only saved-report consumer contract; Wrapper integration remains separate."""

import hashlib
import json
from pathlib import Path

import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport
from processor_discover.reporting.output import save_discovery_report
from processor_discover.reporting.wrapper_handoff import verify_handoff_reference


def _report():
    candidate = CandidateResult(
        top_module="Cpu", top_file="rtl/cpu.sv", status="compilation_success",
        files=["rtl/pkg.sv", "rtl/cpu.sv"], include_dirs=["rtl/include"],
        extra_flags=["-DSIM"], parameters={"WIDTH": 32, "ENABLE": False},
    )
    report = DiscoveryReport(repo_name="demo", candidates=[candidate],
                             successful_candidate=candidate)
    report.provenance_records = [
        {"property": "two_memory", "value": False, "origin": "bootstrap_assumption", "status": "declared"},
        {"property": "split_instruction_data", "value": True, "origin": "explicit_claim",
         "status": "declared", "evidence_reference": "report:ports:3"},
        {"property": "bus_protocol", "value": None, "origin": "evidence", "status": "unknown"},
        {"property": "data_width", "value": None, "origin": "conflicting", "status": "conflicting"},
    ]
    return report


def _read(path):
    report = json.loads(path.read_text())
    reference = report["wrapper_handoff"]
    sibling = path.parent / reference["path"]
    assert sibling.parent == path.parent
    assert reference["path"] == f"handoff-{reference['digest']}.json"
    handoff = json.loads(sibling.read_text())
    assert handoff["digest"] == reference["digest"]
    assert verify_handoff_reference(handoff)
    assert handoff["report_id"] == {"state": "present", "value": report["report_id"]}
    return report, handoff


def test_saved_reference_read_only_consumer_and_failed_rerun(tmp_path):
    report = _report()
    # Model an explicitly supplied null without changing the production report model.
    original = report.to_dict
    def with_null():
        value = original()
        value["connection_candidates"] = None
        return value
    report.to_dict = with_null
    path = Path(save_discovery_report(report, str(tmp_path), "demo"))
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    saved, handoff = _read(path)
    selected = handoff["selected_candidate"]
    assert handoff["handoff_version"] == "1.0" and handoff["status"] == "available"
    assert selected["effective_files"] == ["rtl/pkg.sv", "rtl/cpu.sv"]
    assert selected["top_module"] == "Cpu" and selected["top_file"]["value"] == "rtl/cpu.sv"
    assert selected["parameters"] == [{"name": "WIDTH", "value": 32}, {"name": "ENABLE", "value": False}]
    assert handoff["connection_candidates"] == {"state": "null", "value": None}
    assert {r["status"] for r in handoff["property_records"]["value"]} == {"declared", "unknown", "conflicting"}
    assert handoff["ambiguity"]["kind"] == "bootstrap_two_memory_vs_split_ports"
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()} == before

    report.successful_candidate = None
    path = Path(save_discovery_report(report, str(tmp_path), "demo"))
    failed, unavailable = _read(path)
    assert failed["wrapper_handoff"]["digest"] != saved["wrapper_handoff"]["digest"]
    assert unavailable["status"] == "unavailable" and unavailable["selected_candidate"] is None


def test_saved_reference_rejects_tampered_sibling(tmp_path):
    path = Path(save_discovery_report(_report(), str(tmp_path), "demo"))
    saved, _ = _read(path)
    sibling = tmp_path / saved["wrapper_handoff"]["path"]
    value = json.loads(sibling.read_text())
    value["status"] = "blocked"
    sibling.write_text(json.dumps(value))
    assert not verify_handoff_reference(json.loads(sibling.read_text()))
    with pytest.raises(ValueError, match="existing handoff differs"):
        save_discovery_report(_report(), str(tmp_path), "demo")


def test_saved_reference_rejects_external_sibling(tmp_path):
    path = Path(save_discovery_report(_report(), str(tmp_path), "demo"))
    sibling = tmp_path / json.loads(path.read_text())["wrapper_handoff"]["path"]
    outside = tmp_path.parent / f"{tmp_path.name}-handoff.json"
    outside.write_bytes(sibling.read_bytes())
    sibling.unlink()
    sibling.symlink_to(outside)
    with pytest.raises(ValueError, match="handoff path is a symlink"):
        save_discovery_report(_report(), str(tmp_path), "demo")
    assert json.loads(outside.read_text())["status"] == "available"
