"""Focused saved-report evidence for the DIS-B/C route."""

import json

from processor_discover.core.api import CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import _attach_dis_proposals, _record_recipe_proposals
from processor_discover.reporting.output import save_discovery_report


def test_saved_proposals_keep_identity_and_unknowns(tmp_path):
    report = DiscoveryReport(repo_name="core", provenance={"repository_revision": "rev1"},
                             candidates=[CandidateResult(top_module="cpu", top_file="rtl/cpu.sv",
                                                         files=["rtl/cpu.sv"], status="compilation_success")])
    report.ranking = [{"candidate_id": report.candidates[0].candidate_id,
                       "top_module": "cpu", "top_file": "rtl/cpu.sv",
                       "build_context": {}, "score": 1, "score_components": {},
                       "reasons": [], "original_rank": 1}]
    before = report.to_dict()["report_id"]
    context = RunContext(repo_root=tmp_path, top_module_override="rv64_top")
    context.selection_family = "family"
    context.selection_catalog = {"parameters": [{"name": "RV64", "type": "bool", "default": None}]}
    context.selected_projection = {"top_module": "rv64_top", "verilog_params": {"RV64": "1"}}
    context.selection_recipes = [{"family": "family", "language": "chisel", "argv": ["sbt", "run"]}]
    _attach_dis_proposals(report, context)
    data = json.loads(open(save_discovery_report(report, str(tmp_path / "out"), "core")).read())
    assert data["report_id"] == before
    assert data["catalog_proposals"]["declarations"][0]["default_status"] == "unknown"
    assert data["catalog_proposals"]["recipes"][0]["review_state"] == "unreviewed"
    assert {c["status"] for c in data["provisional_clues"] if c["clue_type"] == "top"} == {"conflicting"}
    assert next(c for c in data["provisional_clues"] if c["clue_type"] == "isa")["status"] == "unknown"
    assert next(c for c in data["provisional_clues"] if c["clue_type"] == "clock")["status"] == "unknown"


def test_unavailable_no_command_and_conflicting_claims(tmp_path):
    report = DiscoveryReport(repo_name="empty", provenance={"repository_revision": "rev2"},
                             provenance_records=[
                                 {"property": "isa", "value": "rv64", "origin": "user_claim", "status": "declared"},
                                 {"property": "isa", "value": "rv32e", "origin": "explicit_claim", "status": "declared"},
                                 {"property": "march", "value": "rv32i", "origin": "bootstrap_assumption", "status": "declared"}])
    _attach_dis_proposals(report, RunContext(repo_root=tmp_path))
    data = json.loads(open(save_discovery_report(report, str(tmp_path / "out"), "empty")).read())
    assert data["catalog_proposals"]["status"] == "unavailable"
    assert data["final_status"] == "no_success"
    assert data["candidates"] == [] and data["output_json"] is None
    assert {c["value"] for c in data["provisional_clues"] if c["clue_type"] == "isa"} == {"rv64", "rv32e"}
    assert {c["status"] for c in data["provisional_clues"] if c["clue_type"] == "isa"} == {"conflicting"}


def test_failed_unknown_top_and_invalid_optional_catalog_do_not_claim_a_fact(tmp_path):
    report = DiscoveryReport(repo_name="failed", provenance={"repository_revision": "rev3"},
                             candidates=[CandidateResult(top_module="Unknown", top_file=None,
                                                         files=[], status="failure")])
    context = RunContext(repo_root=tmp_path)
    context.selection_family = "family"
    context.selection_catalog = {"parameters": [{"name": "X"}, {"name": "X"}]}
    context.selected_projection = {"top_module": "Original", "bindings": {}}
    _attach_dis_proposals(report, context)
    data = json.loads(open(save_discovery_report(report, str(tmp_path / "out"), "failed")).read())
    assert data["catalog_proposals"]["status"] == "invalid"
    assert data["final_status"] == "no_success" and data["output_json"] is None
    assert [c for c in data["provisional_clues"] if c["clue_type"] == "top"] == [{
        "clue_type": "top", "value": None, "origin": "unknown", "status": "unknown",
        "evidence_reference": None, "source_revision": "rev3"}]


def test_reviewed_recipe_requires_matching_sandbox_launch(tmp_path):
    context = RunContext(repo_root=tmp_path)
    evidence = [{"argv": ["sbt", "runMain", "Cpu"]},
                {"argv": ["sbt", "runMain", "Other"]}]
    _record_recipe_proposals(context, "cpu", "chisel", ["Top.scala"], evidence,
                             [(["sbt", "runMain", "Cpu"], True)],
                             "chisel-reviewed-sbt-mill-v1")
    assert [item.get("review_reference") for item in context.selection_recipes] == [
        "chisel-reviewed-sbt-mill-v1", None]
