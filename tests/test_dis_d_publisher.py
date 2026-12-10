"""Focused DIS-D non-writing preflight and blocked publication checkpoint."""
import json
import subprocess
from copy import deepcopy
from hashlib import sha256

import pytest

from processor_discover.core.api import CandidateResult, CandidateInvocationRecord, DiscoveryReport
from processor_discover.reporting.curated_publisher import (
    preflight_curated_publication, project_curated_job, publish_curated_core,
)

neutral = pytest.importorskip("processor_ci_configuration_contracts")


def fixture(family):
    name = family.lower()
    files = [f"rtl/{name}.sv", f"rtl/{name}_pkg.sv"]
    catalog = {"parameters": [{"name": f"P{i}", "type": "int", "application":
               {"kind": "verilog_top_param", "target": f"P{i}"}} for i in range(49)]}
    candidate = CandidateResult(top_module=name, status="compilation_success", files=files,
                                include_dirs=["rtl"], build_context={"selected_binding": {
                                    "top_module": name, "verilog_params": {"P0": "2"},
                                    "vhdl_generics": {}, "generator_inputs": {}}})
    candidate.source_sets = {"status": "proposed", "errors": [], "files": files,
                             "source_files": [files[0]],
                             "simulation": {"include": [], "exclude": [files[1]],
                                            "effective_files": [files[0]]},
                             "vhdl": {"default_library": None, "library_overrides": {}}}
    report = DiscoveryReport(repo_name=name, repository_url=f"https://example.org/{name}",
                             candidates=[candidate], successful_candidate=candidate,
                             provenance={"repository_revision": "abc123"})
    values = {"config_key": name, "name": name.upper(), "folder": name,
              "repository": report.repository_url}
    attribution = {key: {"source": "reviewed manifest", "evidence": "review:1", "value": value}
                   for key, value in values.items()}
    catalog_digest = sha256(json.dumps(catalog, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    args = dict(report_path="reports/report.json", saved_report_bytes=json.dumps(report.to_dict()).encode(),
                catalog_path=f"catalog/{family}.json", catalog=catalog, catalog_sha256=catalog_digest,
                **values, family=family, selected_values={"P0": 2}, attribution=attribution)
    return report, args


def test_multiple_families_roundtrip_and_blocked_publication():
    for family in ("alpha", "beta"):
        report, args = fixture(family)
        before = deepcopy(report)
        plan = preflight_curated_publication(report, **args)
        core = plan["core_draft"]
        assert neutral.load_core(core, config_key=family).raw == core
        assert plan["source_projection"]["normal"]["rtl_files"] == report.successful_candidate.files
        assert plan["source_projection"]["simulation"]["rtl_files"] == [report.successful_candidate.files[0]]
        assert len(args["catalog"]["parameters"]) == 49
        assert core["design"]["selected_values"] == {"P0": 2}
        assert plan["report_reference"]["report_id"] == report.to_dict()["report_id"]
        assert plan["publication_allowed"] is False and report == before
        with pytest.raises(ValueError, match="CFG-02"):
            publish_curated_core(plan, approved=True)
        legacy = neutral.load_legacy({"files": ["old.sv"], "connections": {"reset": None}},
                                     config_key=family, adapter_version="rvbench-v1.3")
        assert legacy.field_state("parameters") == "omitted"
        assert legacy.raw["connections"]["reset"] is None


def test_failed_unreviewed_or_mismatched_evidence_rejected():
    report, args = fixture("alpha")
    bad = deepcopy(report)
    bad.successful_candidate = None
    with pytest.raises(ValueError, match="successful"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="saved report"):
        preflight_curated_publication(report, **(args | {"saved_report_bytes": b'{}'}))
    bad = deepcopy(report)
    bad.successful_candidate.build_context["selected_binding"]["verilog_params"] = {"P0": "3"}
    with pytest.raises(ValueError, match="selected binding"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="catalog digest"):
        preflight_curated_publication(report, **(args | {"catalog_sha256": "0" * 64}))
    bad = deepcopy(report)
    bad.successful_candidate.source_sets["source_files"] = ["rtl/a.scala", "rtl/a.scala"]
    duplicate_plan = preflight_curated_publication(
        bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    assert duplicate_plan["source_projection"]["normal"]["source_files"] == [
        "rtl/a.scala", "rtl/a.scala"]
    bad = deepcopy(report)
    bad.preparation_invocations = [CandidateInvocationRecord(command="generator", outcome="success")]
    with pytest.raises(ValueError, match="unreviewed report preparation"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="missing attribution"):
        preflight_curated_publication(report, **(args | {"attribution": {}}))
    bad = deepcopy(report)
    bad.successful_candidate.source_sets["simulation"]["effective_files"] = ["rtl/wrong.sv"]
    with pytest.raises(ValueError, match="simulation"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))


def test_approved_neutral_job_projection_remains_non_writing(tmp_path):
    report, args = fixture("alpha")
    plan = preflight_curated_publication(report, **args)
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    for path in report.successful_candidate.files:
        (tmp_path / path).write_text("module alpha; endmodule\n")
    job = project_curated_job(
        plan, stage="simulation", source_root=tmp_path,
        catalog=args["catalog"], defaults={},
        request={"frontend": "verilator", "frontend_version": "5.054"},
        consumer="rvbench",
    )
    assert job.raw["rtl_files"] == [report.successful_candidate.files[0]]
    assert job.raw["source_files"] == [report.successful_candidate.files[0]]
    assert job.raw["top"] == "alpha"
    assert job.raw["design"]["verilog_params"] == {"P0": "2"}
    assert plan["publication_allowed"] is False
    assert not list(tmp_path.glob("*.json"))


def test_selected_without_observed_binding_is_declared_only():
    report, args = fixture("beta")
    report.successful_candidate.build_context.clear()
    args["saved_report_bytes"] = json.dumps(report.to_dict()).encode()
    plan = preflight_curated_publication(report, **args)
    assert plan["selected_binding_evidence"] == "declared_projection_only"
    assert plan["selected_execution_evidence"]["P0"]["status"] == "unavailable"


def test_committed_receipt_exact_publish_and_refusals(tmp_path, monkeypatch):
    report, args = fixture("beta")
    report.successful_candidate.source_sets["source_files"] = ["rtl/a.scala", "rtl/a.scala"]
    args["saved_report_bytes"] = json.dumps(report.to_dict()).encode()
    plan = preflight_curated_publication(report, **args)
    (tmp_path / "rtl").mkdir()
    for name in report.successful_candidate.files:
        (tmp_path / name).write_text("module beta; endmodule\n")
    job = project_curated_job(plan, stage="normal", source_root=tmp_path,
                              catalog=args["catalog"], defaults={},
                              request={"frontend": "verilator", "frontend_version": "5.054"},
                              consumer="rvbench")
    repo = tmp_path / "review_repo"
    repo.mkdir()
    def git(*parts):
        return subprocess.check_output(["git", "-C", str(repo), *parts], stderr=subprocess.DEVNULL).decode().strip()
    git("init", "-q")
    git("config", "user.email", "review@example.org")
    git("config", "user.name", "Review")
    review = {"gate": "CFG-02-all-consumer", "review_status": "reviewed",
              "comparison_status": "accepted",
              "evidence_ref": "cfg02:comparison:1",
              "core_digest": job.raw["core_digest"],
              "report_reference": plan["report_reference"],
              "effective_job_digest": job.digest, "source_revision": job.raw["source_revision"],
              "stage": job.raw["stage"], "consumer": job.raw["consumer"],
              "profile": {"frontend": job.raw["frontend"],
                          "frontend_version": job.raw["frontend_version"]}}
    blob = json.dumps(review, sort_keys=True).encode()
    (repo / "review.json").write_bytes(blob)
    git("add", "review.json")
    git("commit", "-qm", "review")
    receipt = {"review_commit": git("rev-parse", "HEAD"), "review_path": "review.json",
               "review_sha256": sha256(blob).hexdigest(), "review": review}
    output = tmp_path / "published" / "core.json"
    kwargs = {"effective_job": job, "receipt": receipt, "checkout": repo, "output_path": output}
    with pytest.raises(ValueError, match="not been accepted"):
        publish_curated_core(plan, **kwargs)
    assert not output.exists()
    monkeypatch.setattr("processor_discover.reporting.curated_publisher._ACCEPTED_CFG02_REVIEWS",
                        frozenset({(receipt["review_commit"], receipt["review_path"],
                                    receipt["review_sha256"])}))
    for changed in (
        {"receipt": None}, {"approved": True},
        {"receipt": receipt | {"review_commit": "0" * 40}},
        {"receipt": receipt | {"review": review | {"review_status": "unreviewed"}}},
        {"receipt": receipt | {"review": review | {"comparison_status": "failed"}}},
        {"receipt": receipt | {"review": review | {"gate": "CFG-02-one-consumer"}}},
        {"receipt": receipt | {"review": review | {"core_digest": "0" * 64}}},
        {"receipt": receipt | {"review": review | {"report_reference": {}}}},
        {"receipt": receipt | {"review": review | {"effective_job_digest": "0" * 64}}},
        {"receipt": receipt | {"review": review | {"consumer": "other"}}},
        {"receipt": receipt | {"review": review | {"profile": {}}}},
        {"effective_job": neutral.EffectiveJob(json.dumps(job.raw | {"consumer": "other"}))},
        {"effective_job": neutral.EffectiveJob(json.dumps(job.raw | {"source_revision": "other"}))},
    ):
        with pytest.raises((ValueError, RuntimeError)):
            publish_curated_core(plan, **(kwargs | changed))
        assert not output.exists()
    result = publish_curated_core(plan, **kwargs)
    assert result["report_reference"] == plan["report_reference"]
    assert neutral.load_core(json.loads(output.read_bytes()), config_key="beta").raw == plan["core_draft"]
    assert json.loads(output.read_bytes())["source_sets"]["source_files"] == ["rtl/a.scala", "rtl/a.scala"]
    assert "report_reference" not in json.loads(output.read_bytes())
    output.unlink()
    def fail_replace(*_args):
        raise OSError("rename failed")
    monkeypatch.setattr("processor_discover.reporting.curated_publisher.os.replace", fail_replace)
    with pytest.raises(OSError, match="rename failed"):
        publish_curated_core(plan, **kwargs)
    assert not output.exists() and not list(output.parent.glob("*.tmp"))
