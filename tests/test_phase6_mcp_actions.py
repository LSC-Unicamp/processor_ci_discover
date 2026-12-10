"""Real bounded MCP action replays from a clean pinned checkout."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_discover import repair_cli

contracts = pytest.importorskip("processor_ci_configuration_contracts")


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "source"
    (root / "rtl").mkdir(parents=True)
    (root / "project").mkdir()
    (root / "rtl/top.sv").write_text(
        "module top #(parameter int WIDTH = 0) ();\n"
        "  if (WIDTH == 0) begin : invalid_default\n"
        "    missing_core u();\n  end\nendmodule\n")
    (root / "project/build.properties").write_text("sbt.version=1.9.6\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "pin")
    hashes = {path: hashlib.sha256((root / path).read_bytes()).hexdigest()
              for path in ("rtl/top.sv", "project/build.properties")}
    report = {"report_id": hashlib.sha256(b"failed parent").hexdigest(),
              "report_schema_version": "1.0", "final_status": "no_success",
              "source_revision": _git(root, "rev-parse", "HEAD"),
              "source_pin_reusable": True, "core_input_digest": None,
              "repo_name": "param-demo",
              "repository_url": "https://example.invalid/param-demo",
              "provenance": {"source_digests": hashes},
              "candidates": [{
                  "candidate_id": hashlib.sha256(b"failed candidate").hexdigest(),
                  "top_module": "top", "top_file": "rtl/top.sv", "status": "failure",
                  "invocations": [{
                      "invocation_id": hashlib.sha256(b"failed invocation").hexdigest(),
                      "stage": "lint", "command": "sbt compile",
                      "argv": ["sbt", "compile"], "outcome": "failure",
                      "exit_code": 127, "stderr_excerpt": "sbt: command not found",
                  }],
              }]}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, report, report_path, scratch


def _proposal(case, action, tmp_path):
    root, report, report_path, scratch = case
    state = tmp_path / ("state-" + action["type"])
    state.mkdir(mode=0o700)
    proposal = contracts.make_repair_proposal(
        report_id=report["report_id"],
        candidate_id=report["candidates"][0]["candidate_id"],
        source_revision=report["source_revision"],
        source_input_digest=contracts.compute_input_digest(
            report["provenance"]["source_digests"]),
        gate_stage="lint", action=action)
    path = tmp_path / (action["type"] + ".json")
    path.write_text(json.dumps(proposal.raw))
    return state, path


def _call(case, state, proposal_path, operation, capsys):
    root, _, report_path, scratch = case
    code = repair_cli.main([operation, "--report", str(report_path),
                            "--source-root", str(root), "--state-dir", str(state),
                            "--scratch-root", str(scratch),
                            "--proposal", str(proposal_path)])
    raw = capsys.readouterr().out
    return code, json.loads(raw), raw


@pytest.mark.skipif(shutil.which("verilator") is None, reason="real Verilator required")
def test_parameter_selection_replays_real_lint_and_reads_saved_result(case, tmp_path, capsys):
    state, proposal = _proposal(case, {"type": "parameter_selection", "parameters": {
        "WIDTH": {"value": 1, "provenance": {"kind": "source", "ref": "rtl/top.sv"}}}}, tmp_path)
    assert _call(case, state, proposal, "propose", capsys)[1]["status"] == "accepted"
    code, result, raw = _call(case, state, proposal, "validate", capsys)
    assert code == 0 and raw.startswith("{") and raw.count("\n") == 1
    assert result["status"] == "validated" and result["selected_values"] == {"WIDTH": 1}
    assert result["invocation_ids"] and Path(result["config_path"]).is_file()
    assert Path(result["report_path"]).is_file()
    assert _call(case, state, proposal, "result", capsys)[1] == result
    assert _call(case, state, proposal, "validate", capsys)[1] == result
    assert _git(case[0], "status", "--porcelain") == ""
    assert Path(result["config_path"]).parent == state
    assert Path(result["report_path"]).parent == state
    shutil.rmtree(case[3])
    assert _call(case, state, proposal, "result", capsys)[1] == result

    # A schema-valid but modified config is not a saved validated result.
    config = Path(result["config_path"])
    config.write_bytes(config.read_bytes() + b" ")
    blocked = _call(case, state, proposal, "result", capsys)[1]
    assert blocked["status"] == "blocked"


def test_tool_requirement_records_pinned_host_observation(case, tmp_path, capsys):
    state, proposal = _proposal(case, {
        "type": "tool_requirement", "tool": "sbt", "version": "1.9.6",
        "evidence_ref": "project/build.properties"}, tmp_path)
    assert _call(case, state, proposal, "propose", capsys)[1]["status"] == "accepted"
    code = repair_cli.main(["validate", "--report", str(case[2]),
                            "--source-root", str(case[0]), "--state-dir", str(state),
                            "--proposal", str(proposal)])
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert code == 0 and raw.startswith("{") and raw.count("\n") == 1
    assert result["tool"] == "sbt" and result["evidenced_versions"] == ["1.9.6"]
    assert result["host_probe"]["disposition"] == "unprobed"
    assert result["status"] == "unknown" and result["config_path"] is None
    assert _call(case, state, proposal, "result", capsys)[1] == result


def test_unsubmitted_parameter_action_cannot_execute(case, tmp_path, capsys):
    state, proposal = _proposal(case, {"type": "parameter_selection", "parameters": {
        "WIDTH": {"value": 1, "provenance": {"kind": "source", "ref": "rtl/top.sv"}}}}, tmp_path)
    code, result, _ = _call(case, state, proposal, "validate", capsys)
    assert code == 2 and result["status"] == "input_error"
    assert not list(state.iterdir())


def test_tool_version_must_be_proved_by_cited_evidence(case, tmp_path, capsys):
    state, proposal = _proposal(case, {
        "type": "tool_requirement", "tool": "sbt", "version": "2.0.0",
        "evidence_ref": "project/build.properties"}, tmp_path)
    assert _call(case, state, proposal, "propose", capsys)[1]["status"] == "accepted"
    result = _call(case, state, proposal, "validate", capsys)[1]
    assert result["status"] == "blocked"
    assert result["evidenced_versions"] == ["1.9.6"]
    assert _call(case, state, proposal, "result", capsys)[1] == result


def test_invalid_typed_parameter_is_saved_blocked_without_a_tool_job(case, tmp_path, capsys):
    state, proposal = _proposal(case, {"type": "parameter_selection", "parameters": {
        "WIDTH": {"value": "not an integer", "provenance": {
            "kind": "source", "ref": "rtl/top.sv"}}}}, tmp_path)
    assert _call(case, state, proposal, "propose", capsys)[1]["status"] == "accepted"
    code, result, _ = _call(case, state, proposal, "validate", capsys)
    assert code == 0 and result["status"] == "blocked"
    assert "type_conflict" in result["reason"]
    assert _call(case, state, proposal, "result", capsys)[1] == result
    assert not list(case[3].iterdir())
