"""Focused Phase 6A boundary checks with a local pinned failed report."""
import hashlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from processor_discover import repair_cli, repair_mcp

contracts = pytest.importorskip("processor_ci_configuration_contracts")


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    _git("init", "-q", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", ".", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "pin", cwd=root)
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report = {"report_id": "report1", "final_status": "no_success", "source_revision": revision,
              "source_pin_reusable": True, "core_input_digest": None, "repo_name": "core",
              "provenance": {"source_digests": {"rtl/top.sv": digest}},
              "candidates": [{"candidate_id": "candidate1", "status": "failed",
                              "diagnostics": [{"message": "compile failed"}],
                              "invocations": [{"invocation_id": "inv1", "stage": "lint",
                                               "outcome": "failed", "stderr_excerpt": "bad module"}]}]}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    proposal = contracts.make_repair_proposal(
        report_id="report1", candidate_id="candidate1", source_revision=revision,
        source_input_digest=contracts.compute_input_digest(report["provenance"]["source_digests"]),
        gate_stage="lint", action={"type": "no_proposal", "reason": "insufficient evidence"})
    proposal_path = tmp_path / "proposal.json"
    proposal_path.write_text(json.dumps(proposal.raw))
    return root, report_path, state, proposal_path


def _call(case, operation, capsys, *extra):
    root, report, state, _ = case
    code = repair_cli.main([operation, "--report", str(report), "--source-root", str(root),
                            "--state-dir", str(state), *extra])
    return code, json.loads(capsys.readouterr().out)


def test_reads_and_submission(case, capsys):
    *_, proposal = case
    assert _call(case, "report", capsys)[1]["candidate_ids"] == ["candidate1"]
    assert _call(case, "candidate", capsys, "--candidate-id", "candidate1")[1]["invocation_ids"] == ["inv1"]
    assert _call(case, "invocation", capsys, "--candidate-id", "candidate1", "--invocation-id", "inv1")[1]["outcome"] == "failed"
    assert "module top" in _call(case, "source", capsys, "--path", "rtl/top.sv")[1]["text"]
    assert _call(case, "validate", capsys, "--proposal", str(proposal))[1]["status"] == "valid"
    assert _call(case, "propose", capsys, "--proposal", str(proposal))[1]["status"] == "accepted"
    assert _call(case, "result", capsys, "--proposal", str(proposal))[1]["status"] == "pending_runner_integration"


def test_symlink_and_stale_pin_fail(case, capsys, tmp_path):
    root, report, _, proposal = case
    (root / "rtl" / "outside").symlink_to(tmp_path / "outside")
    with pytest.raises(OSError):
        repair_cli._source_bytes(root, "rtl/outside")
    assert _call(case, "source", capsys, "--path", "rtl/outside")[0] == 2
    assert _call(case, "source", capsys, "--path", "../report.json")[0] == 2
    (root / "rtl" / "large.txt").write_text("x" * (repair_cli.MAX_SOURCE + 1))
    with pytest.raises(repair_cli.RepairInputError):
        repair_cli._source_bytes(root, "rtl/large.txt")
    (root / "rtl" / "large.txt").unlink()
    (root / "rtl" / "outside").unlink()
    (root / "rtl" / "top.sv").write_text("changed")
    assert _call(case, "validate", capsys, "--proposal", str(proposal))[0] == 2


def test_bad_proposal_and_rv_text_redacted(case, capsys):
    root, report_path, _, proposal = case
    bad = json.loads(proposal.read_text())
    bad["action"] = {"type": "patch", "diff": "bad", "allowed_paths": ["../escape"]}
    proposal.write_text(json.dumps(bad))
    assert _call(case, "validate", capsys, "--proposal", str(proposal))[0] == 2
    report = json.loads(report_path.read_text())
    report["candidates"][0]["diagnostics"][0]["message"] = "RV-Bench secret"
    report_path.write_text(json.dumps(report))
    result = _call(case, "candidate", capsys, "--candidate-id", "candidate1")[1]
    assert "RV-Bench" not in json.dumps(result)


def test_mcp_invokes_only_cli(monkeypatch, case):
    class FakeMCP:
        def __init__(self, name):
            self.tools = {}
        def tool(self, fn):
            self.tools[fn.__name__] = fn
            return fn
    monkeypatch.setitem(sys.modules, "fastmcp", types.SimpleNamespace(FastMCP=FakeMCP))
    calls = []
    def fake_run(argv, **kwargs):
        calls.append(argv)
        return types.SimpleNamespace(returncode=0, stdout=b'{"status":"ok"}\n')
    monkeypatch.setattr(repair_mcp.subprocess, "run", fake_run)
    root, report, state, _ = case
    server = repair_mcp.create_server(report=str(report), source_root=str(root),
                                      state_dir=str(state), cli_argv=["fake-discover"])
    assert server.tools["read_core_file"]("rtl/top.sv") == '{"status":"ok"}\n'
    assert calls[0][:3] == ["fake-discover", "repair", "source"]
    assert "--source-root" in calls[0] and "--report" in calls[0]


def test_real_cli_process_smoke(case):
    root, report, state, proposal = case
    command = [sys.executable, "-m", "processor_discover.cli", "repair", "report",
               "--report", str(report), "--source-root", str(root), "--state-dir", str(state)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout)["report_id"] == "report1"
    command[4] = "validate"
    command.extend(("--proposal", str(proposal)))
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout)["execution"] == "pending_runner_integration"
