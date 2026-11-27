"""Phase 2A report provenance for authored and generated source bytes."""

from hashlib import sha256

import pytest

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.output import build_discovery_report, save_discovery_report


def _report(root, candidate_files, authored_files):
    invocation = CandidateInvocationRecord(
        command="bsc", source_files=authored_files, outcome="success", exit_code=0,
    )
    candidate = CandidateResult(
        top_module="CpuCore", files=candidate_files, invocations=[invocation],
        repo_root=str(root),
    )
    return build_discovery_report(
        repo_name="demo", repository_url="https://example.invalid/demo",
        candidates=[candidate], repo_root=str(root),
    )


def test_source_digests_stable_across_roots_and_sensitive_to_bytes(tmp_path):
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        (root / "rtl").mkdir(parents=True)
        (root / "src").mkdir()
        (root / "rtl" / "CpuCore.v").write_bytes(b"module CpuCore; endmodule\n")
        (root / "src" / "CpuCore.bsv").write_bytes(b"module mkCpuCore(); endmodule\n")

    reports = [_report(root, ["rtl/CpuCore.v"], ["src/CpuCore.bsv"]) for root in roots]
    expected = {
        "rtl/CpuCore.v": sha256(b"module CpuCore; endmodule\n").hexdigest(),
        "src/CpuCore.bsv": sha256(b"module mkCpuCore(); endmodule\n").hexdigest(),
    }
    assert reports[0].provenance["source_digests"] == expected
    assert reports[1].provenance["source_digests"] == expected
    assert reports[0].to_dict()["report_id"] == reports[1].to_dict()["report_id"]

    alias = tmp_path / "checkout_alias"
    alias.symlink_to(roots[0], target_is_directory=True)
    aliased = _report(
        alias, [str(alias / "rtl" / "CpuCore.v")],
        [str(alias / "src" / "CpuCore.bsv")],
    )
    assert aliased.provenance["source_digests"] == expected

    (roots[1] / "src" / "CpuCore.bsv").write_bytes(b"module mkChanged(); endmodule\n")
    changed = _report(roots[1], ["rtl/CpuCore.v"], ["src/CpuCore.bsv"])
    assert changed.provenance["source_digests"]["rtl/CpuCore.v"] == expected["rtl/CpuCore.v"]
    assert changed.provenance["source_digests"]["src/CpuCore.bsv"] != expected["src/CpuCore.bsv"]
    assert changed.to_dict()["report_id"] != reports[0].to_dict()["report_id"]


def test_report_identity_evidence_status_and_core_input(tmp_path):
    import json

    root = tmp_path / "repo"
    root.mkdir()
    (root / "design.core").write_text("CAPI=2:\n")
    first = CandidateInvocationRecord(
        command="ghdl", argv=["ghdl", "--workdir=/tmp/ghdl_work_a"],
        outcome="unavailable", reason="ghdl executable missing", cwd="/tmp/ghdl_work_a",
        artifact_digests={"generated.v": "a" * 64},
    )
    candidate = CandidateResult(top_module="Top", invocations=[first], status="inconclusive", repo_root=str(root))
    report = build_discovery_report("demo", "", [candidate], repo_root=str(root), core_input_path="design.core")
    data = report.to_dict()
    saved = json.loads(open(save_discovery_report(report, str(tmp_path / "out"), "demo")).read())
    assert saved["report_id"] == data["report_id"]
    assert data["final_status"] == "blocked"
    assert data["core_input_digest"] == sha256(b"CAPI=2:\n").hexdigest()
    assert data["artifact_references"][0]["path"] == "generated.v"
    inv = data["candidates"][0]["invocations"][0]
    assert inv["argv"][-1] == "--workdir=/tmp/ghdl_work_a"
    assert inv["replay_argv"][-1] == "--workdir=__WORKDIR__"
    assert inv["not_run_reason"] == "ghdl executable missing"
    first.argv[-1] = "--workdir=/tmp/ghdl_work_b"
    first.cwd = "/tmp/ghdl_work_b"
    assert report.to_dict()["report_id"] == data["report_id"]
    assert build_discovery_report("demo", "", [], repo_root=str(root)).to_dict()["final_status"] == "no_success"

    persistent = CandidateInvocationRecord(command="ghdl", argv=["ghdl", "--workdir=/usr/local/hdl_cache"])
    assert persistent.replay_argv[-1] == "--workdir=/usr/local/hdl_cache"


def test_report_id_masks_disposable_generator_stage_in_reason(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    def report(stage_name, detail):
        stage = tmp_path / stage_name / "source"
        invocation = CandidateInvocationRecord(
            command="sbt", argv=["sbt", "runMain Cpu"],
            input_files=["Top.scala"], outcome="blocked",
            reason=f"{detail}: {stage}/Cpu.v",
        )
        candidate = CandidateResult(top_module=None, status="inconclusive",
                                    invocations=[invocation], repo_root=str(root))
        return build_discovery_report("demo", "", [candidate], repo_root=str(root)).to_dict()

    first = report("discover-chisel-one", "artifact rejected")
    second = report("discover-chisel-two", "artifact rejected")
    changed = report("discover-chisel-two", "sandbox blocked")
    assert first["report_id"] == second["report_id"]
    assert first["candidates"][0]["invocations"][0]["reason"] != second["candidates"][0]["invocations"][0]["reason"]
    assert changed["report_id"] != first["report_id"]

    def ghdl_failure(workdir):
        invocation = CandidateInvocationRecord(
            command="ghdl", argv=["ghdl", "-a", f"--workdir={root / workdir}", "Top.vhd"],
            input_files=["Top.vhd"], outcome="failure",
            reason=f"analysis failed in {root / workdir}",
        )
        candidate = CandidateResult(top_module="Top", status="failure",
                                    invocations=[invocation], repo_root=str(root))
        return build_discovery_report("demo", "", [candidate], repo_root=str(root)).to_dict()

    assert ghdl_failure("ghdl_work_a")["report_id"] == ghdl_failure("ghdl_work_b")["report_id"]


def test_missing_and_escaping_sources_are_not_hashed(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.sv"
    outside.write_text("private outside source\n")
    (root / "escape.sv").symlink_to(outside)
    outside_dir = tmp_path / "external"
    outside_dir.mkdir()
    (outside_dir / "nested.sv").write_text("private nested source\n")
    (root / "linked_dir").symlink_to(outside_dir, target_is_directory=True)

    report = _report(root, ["missing.sv", "escape.sv", "linked_dir/nested.sv"], [str(outside)])
    assert report.provenance["source_digests"] == {
        "escape.sv": "unavailable",
        "linked_dir/nested.sv": "unavailable",
        "missing.sv": "unavailable",
    }


def test_report_without_repo_root_keeps_empty_provenance():
    report = build_discovery_report(
        repo_name="demo", repository_url="https://example.invalid/demo",
        candidates=[CandidateResult(top_module="CpuCore", files=["rtl/CpuCore.sv"])],
    )
    assert report.provenance == {}


def test_source_digest_schema_rejects_invalid_value(tmp_path):
    report = _report(tmp_path, [], [])
    report.provenance["source_digests"] = {"rtl/CpuCore.sv": "not-a-digest"}
    with pytest.raises(ValueError, match="Could not save discovery report"):
        save_discovery_report(report, str(tmp_path / "out"), "demo")
