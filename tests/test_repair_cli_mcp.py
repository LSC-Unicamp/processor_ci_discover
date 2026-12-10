"""Focused boundary checks with a local pinned failed report."""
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
    state.chmod(0o700)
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


def _call_with_scratch(root, report, state, scratch, proposal, operation, capsys):
    """Run repair_cli.main with scratch-root for patch validation tests."""
    code = repair_cli.main([operation, "--report", str(report),
                            "--source-root", str(root),
                            "--state-dir", str(state),
                            "--scratch-root", str(scratch),
                            "--proposal", str(proposal)])
    return code, json.loads(capsys.readouterr().out)


def test_reads_and_submission(case, capsys):
    *_, proposal = case
    report_reply = _call(case, "report", capsys)[1]
    assert report_reply["candidate_ids"] == [CANDIDATE_ID]
    source_digests = json.loads(case[1].read_text())["provenance"]["source_digests"]
    assert report_reply["source_input_digest"] == contracts.compute_input_digest(source_digests)
    assert _call(case, "candidate", capsys, "--candidate-id", CANDIDATE_ID)[1]["invocation_ids"] == [INVOCATION_ID]
    assert _call(case, "invocation", capsys, "--candidate-id", CANDIDATE_ID, "--invocation-id", INVOCATION_ID)[1]["outcome"] == "failure"
    assert "module top" in _call(case, "source", capsys, "--path", "rtl/top.sv")[1]["text"]
    assert len(_call(case, "source", capsys, "--path", "README.md")[1]["text"]) == 5000
    assert _call(case, "validate", capsys, "--proposal", str(proposal))[1]["status"] == "valid"
    assert _call(case, "propose", capsys, "--proposal", str(proposal))[1]["status"] == "accepted"
    assert _call(case, "result", capsys, "--proposal", str(proposal))[1]["status"] == "pending_runner_integration"


def test_preparation_recipe_has_no_core_specific_execution(case, capsys, tmp_path):
    root, report_path, state, _ = case
    report = json.loads(report_path.read_text())
    report["repo_name"] = "Cores-VeeR-EH1"
    report_path.write_text(json.dumps(report))
    proposal = contracts.make_repair_proposal(
        report_id=report["report_id"], candidate_id=CANDIDATE_ID,
        source_revision=report["source_revision"],
        source_input_digest=contracts.compute_input_digest(
            report["provenance"]["source_digests"]),
        gate_stage="lint",
        action={"type": "preparation_recipe", "argv": ["make", "prepare"],
                "workdir": ".", "env": {}},
    )
    proposal_path = tmp_path / "recipe.json"
    proposal_path.write_text(json.dumps(proposal.raw))
    selected = (root, report_path, state, proposal_path)
    assert _call(selected, "propose", capsys, "--proposal", str(proposal_path))[1]["status"] == "accepted"
    assert _call(selected, "validate", capsys, "--proposal", str(proposal_path))[1]["execution"] == "pending_runner_integration"
    assert _call(selected, "result", capsys, "--proposal", str(proposal_path))[1]["status"] == "pending_runner_integration"
    assert not list(state.glob("*-recipe"))


def test_invocation_exposes_bounded_raw_diagnostic_when_excerpts_are_absent(case, capsys):
    report_path = case[1]
    report = json.loads(report_path.read_text())
    invocation = report["candidates"][0]["invocations"][0]
    invocation.pop("stderr_excerpt")
    invocation["raw_log"] = "%Error: streaming concatenation\nSuggest use a cast\n" + "x" * 5000
    report_path.write_text(json.dumps(report))
    code, reply = _call(case, "invocation", capsys, "--candidate-id", CANDIDATE_ID,
                        "--invocation-id", INVOCATION_ID)
    assert code == 0
    assert reply["raw_log"].startswith("%Error: streaming concatenation\nSuggest use a cast")
    assert len(reply["raw_log"]) == 4096

    invocation["raw_log"] = "RV-Bench secret"
    report_path.write_text(json.dumps(report))
    assert _call(case, "invocation", capsys, "--candidate-id", CANDIDATE_ID,
                 "--invocation-id", INVOCATION_ID)[1]["raw_log"] == "[redacted]"


def test_bounded_prefix_exposes_large_repository_script_without_full_digest(case, capsys):
    root, report_path, _, _ = case
    script = root / "configs" / "veer.config"
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env perl\n" + "# source clue\n" * 6000)
    _git("add", "configs/veer.config", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "script pin", cwd=root)
    report = json.loads(report_path.read_text())
    report["source_revision"] = _git("rev-parse", "HEAD", cwd=root)
    report_path.write_text(json.dumps(report))
    code, reply = _call(case, "source", capsys, "--path", "configs/veer.config")
    assert code == 0
    assert reply["truncated"] is True and reply["sha256"] is None
    assert reply["text"].startswith("#!/usr/bin/env perl\n")
    assert len(reply["text"].encode()) <= 16 * 1024
    assert reply["excerpt_sha256"] == hashlib.sha256(reply["text"].encode()).hexdigest()


def test_proposal_cannot_omit_pinned_parent_config_digest(case, capsys):
    root, report_path, state, proposal = case
    report = json.loads(report_path.read_text())
    report["core_input_digest"] = hashlib.sha256(b"pinned config").hexdigest()
    report_path.write_text(json.dumps(report))
    code, reply = _call(case, "validate", capsys, "--proposal", str(proposal))
    assert code == 2
    assert reply["status"] == "input_error"
    assert "config digest mismatch" in reply["error"]
    assert not list(state.iterdir())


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
    scratch = state.parent / "scratch"
    scratch.mkdir()
    server = repair_mcp.create_server(report=str(report), source_root=str(root),
                                      state_dir=str(state), scratch_root=str(scratch),
                                      cli_argv=["fake-discover"])
    assert server.tools["read_core_file"]("rtl/top.sv") == '{"status":"ok"}\n'
    assert calls[0][:3] == ["fake-discover", "repair", "source"]
    assert "--source-root" in calls[0] and "--report" in calls[0]
    assert server.tools["validate_repair"]("{}") == '{"status":"ok"}\n'
    assert calls[1][calls[1].index("--scratch-root") + 1] == str(scratch)
    assert "--scratch-root" not in calls[0]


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
    with pytest.raises(ValueError):
        repair_mcp.create_server(report=str(report), source_root=str(root),
                                 state_dir=str(state), scratch_root=str(nested))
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


# ---------------------------------------------------------------------------
# Phase 6A/6D: patch validate -> result bounded revalidation
# ---------------------------------------------------------------------------

_verilator = pytest.importorskip("shutil")
_verilator_bin = _verilator.which("verilator")
_verilator_unavailable = pytest.mark.skipif(_verilator_bin is None,
                                            reason="Verilator unavailable")


def _git(*argv, cwd):
    return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True,
                          check=True).stdout.strip()


def _make_verilator_case(tmp_path):
    """Create a real pinned repo with a Verilator failed lint invocation."""
    root = tmp_path / "core"
    (root / "rtl").mkdir(parents=True)
    # Include a missing header so Verilator lint fails.
    (root / "rtl/top.sv").write_text(
        '`include "defs.svh"\nmodule top; wire x = `VALUE; endmodule\n')
    _git("init", "-q", cwd=root)
    _git("add", ".", cwd=root)
    _git("-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "-qm", "pin", cwd=root)
    revision = _git("rev-parse", "HEAD", cwd=root)
    # Run Verilator to capture the exact failing argv.
    argv = ["verilator", "--lint-only", "--no-timing", "-Wno-fatal",
            "--top-module", "top", "-Irtl", "rtl/top.sv"]
    parent = subprocess.run(argv, cwd=root, capture_output=True, text=True)
    assert parent.returncode != 0 and "defs.svh" in parent.stderr
    source_digests = {"rtl/top.sv": hashlib.sha256(
        (root / "rtl/top.sv").read_bytes()).hexdigest()}
    report_id = hashlib.sha256(b"pinned failed report").hexdigest()
    report = {
        "report_id": report_id,
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "tool_versions": {
            "verilator": subprocess.run(
                ["verilator", "--version"], capture_output=True,
                text=True, check=True).stdout.strip(),
        },
        "provenance": {"source_digests": source_digests},
        "candidates": [{
            "candidate_id": CANDIDATE_ID,
            "status": "failure",
            "top_module": "top",
            "invocations": [{
                "invocation_id": INVOCATION_ID,
                "command": "verilator",
                "argv": argv,
                "source_files": ["rtl/top.sv"],
                "outcome": "failure",
                "exit_code": parent.returncode,
                "raw_log": parent.stderr,
            }],
        }],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o700)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    # Patch proposal that adds the missing header.
    diff = ("diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
            "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
            "@@ -0,0 +1 @@\n+" + "`define VALUE 1'b1\n")
    proposal = contracts.make_repair_proposal(
        report_id=report_id, candidate_id=CANDIDATE_ID,
        source_revision=revision,
        source_input_digest=contracts.compute_input_digest(source_digests),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": diff, "allowed_paths": ["rtl/defs.svh"]})
    proposal_path = tmp_path / "proposal.json"
    proposal_path.write_text(json.dumps(proposal.raw))
    return root, report_path, state, scratch, proposal_path


@_verilator_unavailable
def test_patch_validate_result_full_flow(tmp_path, capsys):
    """propose -> validate -> result: a real Verilator fix that passes."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    # 1. propose stores the canonical proposal.
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "propose", capsys)
    assert code == 0 and resp["status"] == "accepted"
    digest = resp["proposal_digest"]
    # 2. validate executes the bounded revalidation.
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0 and resp["status"] == "validated"
    assert resp["outcome"] == "validated"
    assert "report_id" in resp
    assert "invocation_id" in resp
    assert "report_path" in resp
    # Successful patch replay automatically creates a neutral candidate that
    # rematerializes from the original clean checkout.
    from processor_discover.repair.patch_config import materialize_patch_config
    import shutil
    candidate_path = Path(resp["candidate_config_path"])
    candidate = json.loads(candidate_path.read_text())
    assert candidate["elaboration"]["top"] == "top"
    assert candidate["source_sets"]["files"] == ["rtl/top.sv"]
    assert candidate["preparation"]["reviewed_patches"][0]["review_status"] == "pending"
    materialized = materialize_patch_config(candidate, root, scratch)
    assert (materialized / "rtl/defs.svh").exists()
    shutil.rmtree(materialized)
    assert not (root / "rtl/defs.svh").exists()
    candidate["preparation"]["reviewed_patches"][0]["diff"] += "\n"
    with pytest.raises(ValueError, match="embedded patch digest mismatch"):
        materialize_patch_config(candidate, root, scratch)
    # 3. result reads the saved bounded result without executing.
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "result", capsys)
    assert code == 0 and resp["status"] == "validated"
    assert resp["outcome"] == "validated"
    # Verify the saved report exists and matches.
    report_path = Path(resp["report_path"])
    assert report_path.is_file()
    saved = json.loads(report_path.read_text())
    assert saved["report_id"] == resp["report_id"]


@_verilator_unavailable
def test_repeated_validate_no_rerun(tmp_path, capsys):
    """Second validate returns the saved result, never reruns."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    code1, resp1 = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code1 == 0 and resp1["status"] == "validated"
    report_id_1 = resp1["report_id"]
    invocation_id_1 = resp1["invocation_id"]
    report_path_1 = resp1["report_path"]
    # Second validate returns the saved result.
    code2, resp2 = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code2 == 0 and resp2["status"] == "validated"
    assert resp2["report_id"] == report_id_1
    assert resp2["invocation_id"] == invocation_id_1
    assert resp2["report_path"] == report_path_1
    # result also returns the saved result.
    code3, resp3 = _call_with_scratch(
        root, report, state, scratch, proposal, "result", capsys)
    assert code3 == 0 and resp3["status"] == "validated"
    assert resp3["report_id"] == report_id_1


@_verilator_unavailable
def test_result_refuses_tampered_automatic_candidate(tmp_path, capsys):
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    code, reply = _call_with_scratch(root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0 and reply["status"] == "validated"
    path = Path(reply["candidate_config_path"])
    candidate = json.loads(path.read_text())
    candidate["preparation"]["reviewed_patches"][0]["diff"] += "\n"
    path.write_text(json.dumps(candidate))
    code, reply = _call_with_scratch(root, report, state, scratch, proposal, "result", capsys)
    assert code == 2 and reply["status"] == "input_error"


@_verilator_unavailable
def test_normal_discover_consumes_patch_config_from_pristine_checkout(tmp_path, capsys):
    from processor_discover import cli

    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    code, reply = _call_with_scratch(root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0 and reply["status"] == "validated"
    patch_config = json.loads(Path(reply["candidate_config_path"]).read_text())

    output = tmp_path / "ordinary-output"
    code = cli.main([
        "--processor-url", patch_config["repository"],
        "--local-repo", str(root), "--core-config", reply["candidate_config_path"],
        "--scratch-root", str(scratch), "--config-path", str(output),
        "--output-mode", "json", "--max-candidates", "3", "--run-timeout", "30",
    ])
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and result["status"] == "validated"
    produced_path = Path(result["canonical_config_path"])
    produced = json.loads(produced_path.read_text())
    assert produced["elaboration"]["top"] == "top"
    assert produced["source_sets"]["files"] == ["rtl/top.sv"]
    assert produced["preparation"] == patch_config["preparation"]
    assert produced["source_revision"] == patch_config["source_revision"]
    saved_report = json.loads(Path(result["report_path"]).read_text())
    assert saved_report["core_input_digest"] == hashlib.sha256(
        Path(reply["candidate_config_path"]).read_bytes()).hexdigest()
    assert saved_report["canonical_config_artifact"]["sha256"] == hashlib.sha256(
        produced_path.read_bytes()).hexdigest()
    assert not (root / "rtl/defs.svh").exists()
    assert not list(scratch.iterdir())

    damaged = json.loads(json.dumps(patch_config))
    damaged["preparation"]["reviewed_patches"][0]["diff"] += "\n"
    damaged_path = tmp_path / "damaged-config.json"
    damaged_path.write_text(json.dumps(damaged))
    blocked_output = tmp_path / "blocked-output"
    code = cli.main([
        "--processor-url", patch_config["repository"],
        "--local-repo", str(root), "--core-config", str(damaged_path),
        "--scratch-root", str(scratch), "--config-path", str(blocked_output),
        "--output-mode", "json",
    ])
    blocked = json.loads(capsys.readouterr().out)
    assert code != 0 and blocked["status"] == "blocked"
    assert not blocked_output.exists()
    assert not (root / "rtl/defs.svh").exists()

    wrong_top = json.loads(json.dumps(patch_config))
    wrong_top["elaboration"]["top"] = "other_top"
    wrong_top_path = tmp_path / "wrong-top.json"
    wrong_top_path.write_text(json.dumps(wrong_top))
    wrong_output = tmp_path / "wrong-top-output"
    code = cli.main([
        "--processor-url", patch_config["repository"],
        "--local-repo", str(root), "--core-config", str(wrong_top_path),
        "--scratch-root", str(scratch), "--config-path", str(wrong_output),
        "--output-mode", "json", "--run-timeout", "30",
    ])
    mismatched = json.loads(capsys.readouterr().out)
    assert code != 0 and mismatched["status"] == "no_success"
    assert not (wrong_output / "core.json").exists()
    assert not (root / "rtl/defs.svh").exists()


@_verilator_unavailable
def test_patch_validate_bad_fix(tmp_path, capsys):
    """A bad patch that still fails Verilator returns rejected."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    # Create a bad diff that does NOT fix the include.
    bad_diff = ("diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
                "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
                "@@ -0,0 +1 @@\n+" + "`define VALUE missing_symbol\n")
    bad_proposal = contracts.make_repair_proposal(
        report_id=report.read_text().split('"report_id": "')[1].split('"')[0],
        candidate_id=CANDIDATE_ID,
        source_revision=_git("rev-parse", "HEAD", cwd=root),
        source_input_digest=contracts.compute_input_digest(
            {"rtl/top.sv": hashlib.sha256(
                (root / "rtl/top.sv").read_bytes()).hexdigest()}),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": bad_diff,
                "allowed_paths": ["rtl/defs.svh"]})
    bad_path = tmp_path / "bad_proposal.json"
    bad_path.write_text(json.dumps(bad_proposal.raw))
    _call_with_scratch(root, report, state, scratch, bad_path, "propose", capsys)
    code, resp = _call_with_scratch(
        root, report, state, scratch, bad_path, "validate", capsys)
    assert code == 0 and resp["status"] == "rejected"
    assert resp["outcome"] == "rejected"


@_verilator_unavailable
def test_in_source_state_rejected(tmp_path, capsys):
    """state_dir inside source_root must be rejected before any write."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    nested = root / "state"
    nested.mkdir()
    code, resp = _call_with_scratch(
        root, report, nested, scratch, proposal, "propose", capsys)
    assert code == 2 and resp["status"] == "input_error"
    assert list(nested.iterdir()) == []


@_verilator_unavailable
def test_in_source_scratch_rejected(tmp_path, capsys):
    """scratch_root inside source_root must be rejected."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    nested = root / "scratch"
    nested.mkdir()
    code, resp = _call_with_scratch(
        root, report, state, nested, proposal, "validate", capsys)
    assert code == 2 and resp["status"] == "input_error"


@_verilator_unavailable
def test_scratch_inside_state_rejected(tmp_path, capsys):
    """scratch_root inside state_dir must be rejected."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    nested = state / "scratch"
    nested.mkdir()
    code, resp = _call_with_scratch(
        root, report, state, nested, proposal, "validate", capsys)
    assert code == 2 and resp["status"] == "input_error"


@_verilator_unavailable
def test_result_pending_before_validate(tmp_path, capsys):
    """result returns pending if proposal submitted but validate never called."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "result", capsys)
    assert code == 0 and resp["status"] == "pending"


@_verilator_unavailable
def test_result_unsubmitted_digest(tmp_path, capsys):
    """result rejects an arbitrary proposal digest not submitted to state_dir."""
    root, report, state, scratch, _ = _make_verilator_case(tmp_path)
    fake_digest = hashlib.sha256(b"fake").hexdigest()
    fake_proposal = tmp_path / "fake.json"
    fake_proposal.write_text(json.dumps({
        "kind": "repair-proposal", "schema_version": "1.0.0",
        "report_id": report.read_text().split('"report_id": "')[1].split('"')[0],
        "candidate_id": CANDIDATE_ID,
        "source_revision": _git("rev-parse", "HEAD", cwd=root),
        "input_digests": {"source_input": "d" * 64},
        "gate": {"stage": "lint"},
        "action": {"type": "patch", "diff": "", "allowed_paths": []},
    }))
    code, resp = _call_with_scratch(
        root, report, state, scratch, fake_proposal, "result", capsys)
    assert code == 2 and resp["status"] == "input_error"


# ---------------------------------------------------------------------------
# Defect-specific focused tests
# ---------------------------------------------------------------------------


@_verilator_unavailable
def test_validate_without_propose_fails(tmp_path, capsys):
    """Validate on a patch proposal that was never submitted to state_dir fails."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    # Do NOT call propose — just call validate directly.
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code == 2 and resp["status"] == "input_error"
    # No marker should have been created — verify by checking state dir is empty.
    assert list(state.iterdir()) == []


@_verilator_unavailable
def test_invalid_scratch_no_marker(tmp_path, capsys):
    """An invalid scratch path does not consume the attempt marker."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    # Use an invalid scratch (inside source root).
    nested = root / "scratch_bad"
    nested.mkdir()
    code, resp = _call_with_scratch(
        root, report, state, nested, proposal, "validate", capsys)
    assert code == 2 and resp["status"] == "input_error"
    # No marker should have been created — only .json in state (no .attempt).
    files = [f.name for f in state.iterdir()]
    assert all(f.endswith(".json") for f in files)
    assert not any(f.endswith(".attempt") for f in files)


@_verilator_unavailable
def test_altered_stored_proposal(tmp_path, capsys):
    """Alter the stored proposal after propose; validate rejects it."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    # Read the stored proposal to get its digest.
    stored_files = list(state.iterdir())
    assert len(stored_files) == 1
    stored = stored_files[0]
    assert stored.suffix == ".json"
    digest = stored.name[:-5]  # strip .json
    # Corrupt the stored proposal.
    stored.write_text(json.dumps({"corrupted": True}) + "\n")
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code == 2 and resp["status"] == "input_error"
    # No marker created.
    assert not (state / (digest + ".attempt")).exists()


@_verilator_unavailable
def test_forged_saved_report_rejected(tmp_path, capsys):
    """A forged saved report (wrong kind) is rejected without executing."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    stored_files = list(state.iterdir())
    assert len(stored_files) == 1
    digest = stored_files[0].name[:-5]  # strip .json
    # Write a forged saved report with wrong kind.
    forged = state / (digest + "-revalidation.json")
    forged.write_text(json.dumps({
        "kind": "wrong-kind", "schema_version": "1.0.0",
        "report_id": "f" * 64, "stable_identity": {"proposal_digest": digest},
        "repair_result": {"proposal_digest": digest, "new_report_id": "f" * 64},
    }))
    # Create a marker so the forged report is paired.
    _try_marker = state / (digest + ".attempt")
    _try_marker.touch()
    code, resp = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0 and resp["status"] == "blocked"


@_verilator_unavailable
def test_result_read_unchanged_bytes(tmp_path, capsys):
    """result reads the saved report without modifying it."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    code, _ = _call_with_scratch(
        root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0
    # After propose+validate: proposal, attempt, replay, candidate config.
    stored_files = list(state.iterdir())
    assert len(stored_files) == 4
    digest = None
    for f in stored_files:
        if f.name.endswith("-revalidation.json"):
            digest = f.name[:-len("-revalidation.json")]
            break
    assert digest is not None
    saved_path = state / (digest + "-revalidation.json")
    mtime_before = saved_path.stat().st_mtime_ns
    # Call result multiple times.
    for _ in range(3):
        code, resp = _call_with_scratch(
            root, report, state, scratch, proposal, "result", capsys)
        assert code == 0 and resp["status"] == "validated"
    # File should not have been rewritten.
    assert saved_path.stat().st_mtime_ns == mtime_before


@_verilator_unavailable
def test_result_rejected_fix_status(tmp_path, capsys):
    """A rejected fix returns top-level status 'rejected' in result."""
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    bad_diff = ("diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
                "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
                "@@ -0,0 +1 @@\n+" + "`define VALUE missing_symbol\n")
    bad_proposal = contracts.make_repair_proposal(
        report_id=report.read_text().split('"report_id": "')[1].split('"')[0],
        candidate_id=CANDIDATE_ID,
        source_revision=_git("rev-parse", "HEAD", cwd=root),
        source_input_digest=contracts.compute_input_digest(
            {"rtl/top.sv": hashlib.sha256(
                (root / "rtl/top.sv").read_bytes()).hexdigest()}),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": bad_diff,
                "allowed_paths": ["rtl/defs.svh"]})
    bad_path = tmp_path / "bad_proposal.json"
    bad_path.write_text(json.dumps(bad_proposal.raw))
    _call_with_scratch(root, report, state, scratch, bad_path, "propose", capsys)
    _call_with_scratch(root, report, state, scratch, bad_path, "validate", capsys)
    code, resp = _call_with_scratch(
        root, report, state, scratch, bad_path, "result", capsys)
    assert code == 0 and resp["status"] == "rejected"
    assert resp["outcome"] == "rejected"


@_verilator_unavailable
def test_submitted_symlink_and_saved_result_symlink_are_rejected(tmp_path, capsys):
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _, accepted = _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    digest = accepted["proposal_digest"]
    canonical = state / (digest + ".json")
    canonical.unlink()
    canonical.symlink_to(proposal)
    code, response = _call_with_scratch(root, report, state, scratch, proposal, "validate", capsys)
    assert code == 2 and response["status"] == "input_error"
    assert not (state / (digest + ".attempt")).exists()

    canonical.unlink()
    canonical.write_text(json.dumps(json.loads(proposal.read_text()), sort_keys=True,
                                    separators=(",", ":")))
    code, response = _call_with_scratch(root, report, state, scratch, proposal, "validate", capsys)
    assert code == 0 and response["status"] == "validated"
    saved = state / (digest + "-revalidation.json")
    original = tmp_path / "saved-copy.json"
    saved.rename(original)
    saved.symlink_to(original)
    code, response = _call_with_scratch(root, report, state, scratch, proposal, "result", capsys)
    assert code == 0 and response["status"] == "blocked"


@_verilator_unavailable
def test_revalidator_receives_canonical_submission(tmp_path, capsys, monkeypatch):
    root, report, state, scratch, proposal = _make_verilator_case(tmp_path)
    _, accepted = _call_with_scratch(root, report, state, scratch, proposal, "propose", capsys)
    digest = accepted["proposal_digest"]
    import processor_discover.repair.revalidation as revalidation

    def capture(**kwargs):
        assert kwargs["proposal_path"] == state / (digest + ".json")
        raise revalidation.RevalidationBlocked("stopped after canonical-path check")

    monkeypatch.setattr(revalidation, "revalidate_patch", capture)
    code, response = _call_with_scratch(root, report, state, scratch, proposal, "validate", capsys)
    assert code == 2 and response["status"] == "input_error"


def test_private_state_and_single_submitted_proposal(case, capsys):
    root, report, state, proposal = case
    state.chmod(0o755)
    assert _call(case, "propose", capsys, "--proposal", str(proposal))[0] == 2
    assert not list(state.iterdir())
    state.chmod(0o700)
    assert _call(case, "propose", capsys, "--proposal", str(proposal))[0] == 0
    first = contracts.load_repair_proposal(json.loads(proposal.read_text()))
    second = contracts.make_repair_proposal(
        report_id=first.report_id, candidate_id=first.candidate_id,
        source_revision=first.source_revision,
        source_input_digest=first.input_digests["source_input"],
        gate_stage="lint", action={"type": "no_proposal", "reason": "different reason"})
    second_path = state.parent / "second.json"
    second_path.write_text(json.dumps(second.raw))
    code, response = _call(case, "propose", capsys, "--proposal", str(second_path))
    assert code == 2 and response["status"] == "input_error"
    assert len(list(state.iterdir())) == 1
