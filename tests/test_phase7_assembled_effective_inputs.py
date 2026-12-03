"""Boundary checks for selected report-only compilation evidence."""

from types import SimpleNamespace

from processor_discover.core.api import DiscoveryReport
from processor_discover.core.phase7_effective_inputs import assemble_effective_inputs


def _report(argv, outcome="success"):
    invocation = SimpleNamespace(command="verilator", argv=argv, outcome=outcome,
                                 invocation_id="a" * 64)
    candidate = SimpleNamespace(candidate_id="b" * 64, invocations=[invocation],
                                build_context={})
    report = SimpleNamespace(successful_candidate=candidate,
                             source_plan={"effective_files": ["a.sv"],
                                          "ordered_include_dirs": ["inc"],
                                          "ordered_defines": ["X=1"]},
                             manifest_selection={"status": "supported"})
    return report


def test_conflict_and_failed_job_never_claim_equality():
    argv = ["verilator", "--lint-only", "--language", "1800-2023",
            "-Iother", "+define+X=2", "a.sv"]
    result = assemble_effective_inputs(_report(argv))
    assert result["status"] == "unsupported"
    assert "include order differs from authored plan" in result["issues"]
    assert "define order differs from authored plan" in result["issues"]
    assert result["jobs"][0]["argv"] == argv
    assert result["tool_defaults"] == []
    failed = assemble_effective_inputs(_report(argv, "failure"))
    assert failed["status"] == "unavailable"
    assert failed["jobs"][0]["outcome"] == "failure"


def test_optional_evidence_keeps_report_identity():
    report = DiscoveryReport(repo_name="demo", repository_url="https://example.invalid/demo")
    original = report.to_dict()
    report.effective_compilation_inputs = assemble_effective_inputs(report)
    enriched = report.to_dict()
    assert original["report_id"] == enriched["report_id"]
    assert "effective_compilation_inputs" not in original
    assert enriched["effective_compilation_inputs"]["status"] == "unavailable"
