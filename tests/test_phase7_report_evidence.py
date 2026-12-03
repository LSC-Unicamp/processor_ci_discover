"""Focused Phase 7F report shape and canonical byte linkage."""

import hashlib
import json

import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import _save_report_with_context
from processor_discover.core.output import save_discovery_report


def _report(success=True, dirty=False):
    candidate = CandidateResult(top_module="Top", status="compilation_success" if success else "failure")
    return DiscoveryReport(
        repo_name="tiny", candidates=[candidate],
        successful_candidate=candidate if success else None,
        provenance={"repository_revision": "a" * 40, "repository_dirty": dirty},
    )


def test_saved_success_links_exact_canonical_bytes_and_preserves_identity(tmp_path):
    canonical = tmp_path / "tiny.json"
    canonical.write_bytes(b'{"kind":"core-config","schema_version":"1.0.0"}\n')
    report = _report(dirty=False)
    report.provenance["source_digests"] = {"rtl/top.sv": "b" * 64}
    report.canonical_config_path = str(canonical)
    report.field_evidence = [
        {"legacy_path": "top_module", "status": "emitted", "neutral_path": "/elaboration/top",
         "evidence_refs": ["candidate:Top"]},
        {"legacy_path": "isa", "status": "unknown", "evidence_refs": [],
         "reason": "No reviewed source declaration"},
    ]
    identity = report.to_dict()["report_id"]
    path = save_discovery_report(report, str(tmp_path / "discovery"), "tiny")
    saved = json.loads(open(path, encoding="utf-8").read())
    assert saved["report_id"] == identity
    assert saved["canonical_config_artifact"] == {
        "path": str(canonical), "sha256": hashlib.sha256(canonical.read_bytes()).hexdigest()}
    assert saved["source_pin_reusable"] is True
    assert saved["field_evidence"] == report.field_evidence


def test_failed_report_has_null_artifact_and_dirty_revision_is_not_reusable(tmp_path):
    report = _report(success=False, dirty=True)
    report.canonical_config_path = str(tmp_path / "stale.json")
    saved = json.loads(open(save_discovery_report(report, str(tmp_path), "tiny"), encoding="utf-8").read())
    assert saved["canonical_config_artifact"] is None
    assert saved["source_pin_reusable"] is False
    assert saved["source_revision"] == "a" * 40
    assert "field_evidence" not in saved
    report.provenance["repository_dirty"] = None
    assert report.to_dict()["source_pin_reusable"] is False
    report.provenance["repository_dirty"] = False
    assert report.to_dict()["source_pin_reusable"] is False
    report.provenance["source_digests"] = {"rtl/missing.sv": "unavailable"}
    assert report.to_dict()["source_pin_reusable"] is False


@pytest.mark.parametrize("record", [
    {"legacy_path": "x", "status": "invented", "evidence_refs": [], "reason": "x"},
    {"legacy_path": "x", "status": "unknown", "evidence_refs": []},
    {"legacy_path": "x", "status": "proposed", "evidence_refs": [], "reason": ""},
])
def test_invalid_field_evidence_is_rejected(tmp_path, record):
    report = _report(success=False)
    report.field_evidence = [record]
    with pytest.raises(ValueError, match="Could not save discovery report"):
        save_discovery_report(report, str(tmp_path), "tiny")


def test_context_handoff_reads_saved_report_and_links_bytes(tmp_path):
    canonical = tmp_path / "tiny.json"
    canonical.write_bytes(b"canonical bytes\n")
    context = RunContext(repo_root=tmp_path)
    report = _report()
    before = report.to_dict()["report_id"]
    _save_report_with_context(report, str(tmp_path / "discovery"), "tiny", context,
                              canonical_config_path=str(canonical))
    assert context.report_data == json.loads(open(context.report_path, encoding="utf-8").read())
    assert context.report_data["report_id"] == before
    assert context.report_data["canonical_config_artifact"]["sha256"] == hashlib.sha256(canonical.read_bytes()).hexdigest()


def test_success_rejects_missing_canonical_file(tmp_path):
    report = _report()
    report.canonical_config_path = str(tmp_path / "missing.json")
    with pytest.raises(ValueError, match="canonical config file is unavailable"):
        save_discovery_report(report, str(tmp_path), "tiny")
