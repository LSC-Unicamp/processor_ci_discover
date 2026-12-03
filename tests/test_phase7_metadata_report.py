"""Small source metadata fixtures and saved report compatibility."""

import json

import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import _save_report_with_context
from processor_discover.core.phase7_metadata import scan_source_metadata


def test_readme_license_and_file_spdx_are_scoped(tmp_path):
    (tmp_path / "README.md").write_text("Description:  Small core\nNotes: Needs review\nISA: rv32imc\n")
    (tmp_path / "LICENSE").write_text("SPDX-License-Identifier: Apache-2.0\n")
    (tmp_path / "core.sv").write_text("// SPDX-License-Identifier: MIT\nmodule core; endmodule\n")
    proposal = scan_source_metadata(tmp_path, ["core.sv"], source_revision="abc")
    assert proposal.description == "Small core"
    assert proposal.notes == ("Needs review",)
    assert proposal.license == "Apache-2.0"
    assert proposal.license_source == "LICENSE:1"
    assert proposal.isa_hints[0].value == "rv32imc"
    assert [(claim.value, claim.scope) for claim in proposal.text_claims if claim.kind == "license"] == [
        ("Apache-2.0", "repository"), ("MIT", "file")]


def test_conflicting_isa_and_repository_license_claims_remain_unresolved(tmp_path):
    (tmp_path / "README.md").write_text("License: MIT\nISA: rv32i\nISA: rv64i\n")
    (tmp_path / "LICENSE").write_text("SPDX-License-Identifier: Apache-2.0\n")
    proposal = scan_source_metadata(tmp_path, [], source_revision="abc")
    assert proposal.license is None
    assert {claim.value for claim in proposal.text_claims if claim.kind == "license"} == {
        "MIT", "Apache-2.0"}
    assert [hint.status for hint in proposal.isa_hints] == ["conflicting", "conflicting"]


def test_source_claims_follow_selected_file_order_and_missing_root_is_unavailable(tmp_path):
    (tmp_path / "b.sv").write_text("// SPDX-License-Identifier: MIT\n")
    (tmp_path / "a.sv").write_text("// SPDX-License-Identifier: Apache-2.0\n")
    proposal = scan_source_metadata(tmp_path, ["b.sv", "a.sv", "b.sv"], source_revision="abc")
    assert [(claim.value, claim.source_ref) for claim in proposal.text_claims] == [
        ("MIT", "b.sv:1"), ("Apache-2.0", "a.sv:1")]
    with pytest.raises(ValueError, match="root is unavailable"):
        scan_source_metadata(tmp_path / "missing", [], source_revision="abc")


@pytest.mark.parametrize("dirty,state", [(False, "clean"), (True, "dirty"), (None, "unavailable")])
def test_saved_report_proposals_validate_without_changing_identity_or_core(tmp_path, dirty, state):
    (tmp_path / "README.md").write_text("Description: Exact text\n")
    (tmp_path / "core.sv").write_text("// SPDX-License-Identifier: MIT\n")
    candidate = CandidateResult(top_module="core", files=["core.sv"])
    report = DiscoveryReport(repo_name="core", candidates=[candidate],
                             provenance={"repository_revision": "a" * 40,
                                         "repository_dirty": dirty})
    before = report.to_dict()["report_id"]
    context = RunContext(repo_root=tmp_path)
    path = _save_report_with_context(report, str(tmp_path / "out"), "core", context)
    assert report.metadata_proposals["provenance_state"] == state
    assert report.metadata_proposals["license"] is None
    assert report.metadata_proposals["isa_hints"][0]["status"] == "unknown"
    assert report.to_dict()["report_id"] == before
    assert report.output_json is None
    saved = json.loads(open(path, encoding="utf-8").read())
    assert saved["report_id"] == before
    assert saved["field_evidence"][0]["status"] == "proposed"
    assert saved["field_evidence"][1]["status"] == "unknown"
