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
CANDIDATE_ID = hashlib.sha256(b"failed candidate").hexdigest()
INVOCATION_ID = hashlib.sha256(b"failed lint invocation").hexdigest()


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    (root / "README.md").write_text("A" * 5000)
    _git("init", "-q", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", ".", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "pin", cwd=root)
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report_id = hashlib.sha256(b"pinned failed Discover report").hexdigest()
    report = {"report_id": report_id, "report_schema_version": "1.0",
              "final_status": "no_success", "source_revision": revision,
              "source_pin_reusable": True, "core_input_digest": None, "repo_name": "core",
              "provenance": {"source_digests": {"rtl/top.sv": digest}},
              "candidates": [{"candidate_id": CANDIDATE_ID, "top_module": "top",
                              "status": "failure",
                              "diagnostics": [{"category": "compile", "raw_message": "compile failed",
                                               "recovery_class": "unknown"}],
                              "invocations": [{"invocation_id": INVOCATION_ID, "stage": "lint",
                                               "command": "verilator", "exit_code": 1,
                                               "reason": "compile failed", "outcome": "failure",
                                               "stderr_excerpt": "bad module"}]}]}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    proposal = contracts.make_repair_proposal(
        report_id=report_id, candidate_id=CANDIDATE_ID, source_revision=revision,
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
    assert _call(case, "report", capsys)[1]["candidate_ids"] == [CANDIDATE_ID]
    assert _call(case, "candidate", capsys, "--candidate-id", CANDIDATE_ID)[1]["invocation_ids"] == [INVOCATION_ID]
    assert _call(case, "invocation", capsys, "--candidate-id", CANDIDATE_ID, "--invocation-id", INVOCATION_ID)[1]["outcome"] == "failure"
    assert "module top" in _call(case, "source", capsys, "--path", "rtl/top.sv")[1]["text"]
    assert len(_call(case, "source", capsys, "--path", "README.md")[1]["text"]) == 5000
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


def test_git_environment_cannot_redirect_pin(case, capsys, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    _git("init", "-q", cwd=other)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    code, response = _call(case, "source", capsys, "--path", "rtl/top.sv")
    assert code == 0
    assert "module top" in response["text"]


def test_clean_but_different_revision_rejected(case, capsys):
    root, report_path, _, _ = case
    (root / "rtl" / "top.sv").write_text("module changed; endmodule\n")
    _git("add", ".", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "new revision", cwd=root)
    code, response = _call(case, "source", capsys, "--path", "rtl/top.sv")
    assert code == 2 and response["error"] == "source revision changed"


def test_state_below_source_rejected_before_write(case, capsys):
    root, _, _, proposal = case
    (root / ".git" / "info" / "exclude").write_text("state/\n")
    nested = root / "state"
    nested.mkdir()
    before = _git("status", "--porcelain", cwd=root)
    assert before == ""
    for state in (root, nested):
        code, response = _call(case, "propose", capsys, "--proposal", str(proposal),
                               "--state-dir", str(state))
        assert code == 2 and response["error"] == "invalid state directory"
    assert list(nested.iterdir()) == []
    assert _git("status", "--porcelain", cwd=root) == before


def test_symlinked_root_arguments_rejected(case, capsys, tmp_path):
    root, report, state, proposal = case
    source_link = tmp_path / "source-link"
    state_link = tmp_path / "state-link"
    source_link.symlink_to(root, target_is_directory=True)
    state_link.symlink_to(state, target_is_directory=True)
    args = ["propose", "--report", str(report), "--proposal", str(proposal),
            "--source-root", str(source_link), "--state-dir", str(state)]
    assert repair_cli.main(args) == 2
    capsys.readouterr()
    args[-1] = str(state_link)
    args[-3] = str(root)
    assert repair_cli.main(args) == 2
    capsys.readouterr()
    assert list(state.iterdir()) == []


@pytest.mark.parametrize("status, report_id", [
    ("failed", hashlib.sha256(b"report").hexdigest()),
    (None, hashlib.sha256(b"report").hexdigest()),
    ("success", hashlib.sha256(b"report").hexdigest()),
    ("no_success", "short-id"),
    ("blocked", "g" * 64),
])
def test_malformed_report_rejected_before_projection(case, capsys, status, report_id):
    _, report_path, _, _ = case
    report = json.loads(report_path.read_text())
    report["final_status"] = status
    report["report_id"] = report_id
    report_path.write_text(json.dumps(report))
    code, response = _call(case, "report", capsys)
    assert code == 2 and response["status"] == "input_error"
    assert "candidate_ids" not in response


def test_bad_proposal_and_rv_text_redacted(case, capsys):
    root, report_path, _, proposal = case
    bad = json.loads(proposal.read_text())
    bad["action"] = {"type": "patch", "diff": "bad", "allowed_paths": ["../escape"]}
    proposal.write_text(json.dumps(bad))
    assert _call(case, "validate", capsys, "--proposal", str(proposal))[0] == 2
    report = json.loads(report_path.read_text())
    report["candidates"][0]["diagnostics"][0]["raw_message"] = "RV-Bench secret"
    report_path.write_text(json.dumps(report))
    result = _call(case, "candidate", capsys, "--candidate-id", CANDIDATE_ID)[1]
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


def test_mcp_rejects_unsafe_roots_before_proposal_tempfile(monkeypatch, case, tmp_path):
    monkeypatch.setitem(sys.modules, "fastmcp", types.SimpleNamespace(FastMCP=lambda name: object()))
    root, report, state, _ = case
    nested = root / "state"
    nested.mkdir()
    source_link = tmp_path / "source-link"
    state_link = tmp_path / "state-link"
    source_link.symlink_to(root, target_is_directory=True)
    state_link.symlink_to(state, target_is_directory=True)
    for source, state_dir in ((root, nested), (source_link, state), (root, state_link)):
        with pytest.raises(ValueError):
            repair_mcp.create_server(report=str(report), source_root=str(source),
                                     state_dir=str(state_dir))
    assert list(nested.iterdir()) == []


def test_real_cli_process_smoke(case):
    root, report, state, proposal = case
    command = [sys.executable, "-m", "processor_discover.cli", "repair", "report",
               "--report", str(report), "--source-root", str(root), "--state-dir", str(state)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout)["report_id"] == json.loads(report.read_text())["report_id"]
    command[4] = "validate"
    command.extend(("--proposal", str(proposal)))
    result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(result.stdout)["execution"] == "pending_runner_integration"
