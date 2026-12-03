"""Pinned generator evidence used by the bounded Phase 7 assembled checkpoint."""

import json
from pathlib import Path

import jsonschema


ROOT = Path(__file__).resolve().parents[1]


def test_selected_generator_report_links_projection_and_real_output():
    report = json.loads((ROOT / "docs/evidence/phase7d-generator-selected/report.json").read_text())
    schema = json.loads((ROOT / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    candidate = report["successful_candidate"]
    assert report["final_status"] == "success"
    assert candidate["build_context"]["selected_binding"]["generator_inputs"] == {
        "branch_prediction": "STATIC"}
    assert [(inv["command"], inv["outcome"]) for inv in candidate["invocations"]] == [
        ("sbt", "success"), ("verilator", "success")]
    recipe = report["generator_recipes"][0]
    assert recipe["actual_argv"] == candidate["invocations"][0]["argv"]
    assert recipe["review_state"] == "reviewed"
    links = recipe["source_to_output"]
    assert len(links) == 11
    assert len({link["output_sha256"] for link in links}) == 1
    assert links[0]["output_sha256"] == candidate["invocations"][0]["artifact_digests"]["VexRiscv.v"]
