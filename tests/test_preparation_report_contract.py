"""report-level preparation invocation contract."""

import json
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport
from processor_discover.reporting.output import save_discovery_report


def _prep(cwd):
    return CandidateInvocationRecord(
        command="bender", argv=["bender", "checkout", "--dir", "."],
        input_files=["Bender.yml"], source_files=["Bender.yml"],
        raw_log="checked out\n", exit_code=0, outcome="success", cwd=cwd,
    )


def test_preparation_invocations_are_ordered_and_separate_from_candidates(tmp_path):
    candidate_invocation = CandidateInvocationRecord(
        command="verilator", argv=["verilator", "--lint-only", "CpuCore.sv"],
        input_files=["CpuCore.sv"], source_files=["CpuCore.sv"],
        outcome="failure", exit_code=1,
    )
    candidate = CandidateResult(
        top_module="CpuCore", files=["CpuCore.sv"],
        invocations=[candidate_invocation],
    )
    candidate_id = candidate.candidate_id
    candidate_invocation_id = candidate.invocations[0].invocation_id
    report = DiscoveryReport(
        repo_name="demo", repository_url="https://example.invalid/demo",
        candidates=[candidate],
        preparation_invocations=[_prep(str(tmp_path)), _prep(str(tmp_path))],
    )

    data = report.to_dict()
    records = data["preparation_invocations"]
    assert [r["invocation_index"] for r in records] == [1, 2]
    assert len({r["invocation_id"] for r in records}) == 2
    assert all(len(r["invocation_id"]) == 64 for r in records)
    assert data["candidates"][0]["candidate_id"] == candidate_id
    assert data["candidates"][0]["invocations"][0]["invocation_id"] == candidate_invocation_id
    assert data["candidates"][0]["invocations"][0]["invocation_index"] == 1

    saved = save_discovery_report(report, str(tmp_path / "out"), "demo")
    saved_data = json.loads((tmp_path / "out" / "report.json").read_text())
    assert {key: value for key, value in saved_data.items()
            if key != "wrapper_handoff"} == data
    assert saved_data["wrapper_handoff"]["path"].startswith("handoff-")
    assert saved == str(tmp_path / "out" / "report.json")


def test_preparation_ids_stable_across_checkout_roots(tmp_path):
    reports = [
        DiscoveryReport(
            repo_name="demo", repository_url="https://example.invalid/demo",
            preparation_invocations=[_prep(str(tmp_path / name))],
        )
        for name in ("first", "second")
    ]
    records = [r.to_dict()["preparation_invocations"][0] for r in reports]
    assert records[0]["invocation_id"] == records[1]["invocation_id"]
    assert records[0]["replay_fingerprint"] == records[1]["replay_fingerprint"]
    assert records[0]["cwd"] != records[1]["cwd"]
    assert records[0]["argv"] == records[1]["argv"] == ["bender", "checkout", "--dir", "."]


def test_optional_preparation_field_keeps_legacy_report_valid():
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report-schema-v1.json").read_text())
    assert schema["properties"]["preparation_invocations"]["items"]["$ref"] == "#/definitions/candidate_invocation_record"
    report = DiscoveryReport(repo_name="demo")
    data = report.to_dict()
    assert data["preparation_invocations"] == []
    jsonschema.validate(data, schema)
    del data["preparation_invocations"]
    jsonschema.validate(data, schema)
    data["preparation_invocations"] = [{"command": "bender"}]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, schema)


def test_successful_artifact_mapping_changes_report_identity_with_bytes():
    from hashlib import sha256

    def report_for(payload):
        invocation = CandidateInvocationRecord(
            command="bender", argv=["bender", "script", "flist"],
            input_files=["Bender.yml", "Bender.lock"], outcome="success", exit_code=0,
            artifact_digests={".bender_flist": sha256(payload).hexdigest()},
        )
        return DiscoveryReport(repo_name="demo", preparation_invocations=[invocation]).to_dict()

    first = report_for(b"Top.sv\n")
    same = report_for(b"Top.sv\n")
    changed = report_for(b"Other.sv\n")
    assert first["artifact_references"] == [{
        "invocation_id": first["preparation_invocations"][0]["invocation_id"],
        "path": ".bender_flist", "sha256": sha256(b"Top.sv\n").hexdigest(),
        "source_inputs": ["Bender.yml", "Bender.lock"],
    }]
    assert first["report_id"] == same["report_id"]
    assert first["report_id"] != changed["report_id"]
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(first, schema)
