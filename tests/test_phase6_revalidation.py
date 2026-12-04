"""Real one-gate Verilator replay for a pinned patch proposal."""

import hashlib
import json
import shutil
import subprocess

import pytest

from processor_ci_configuration_contracts import compute_input_digest, make_repair_proposal
from processor_discover.core.phase6_revalidation import RevalidationBlocked, revalidate_patch


pytestmark = pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "core"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl/top.sv").write_text('`include "defs.svh"\nmodule top; wire x = `VALUE; endmodule\n')
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "pin")
    revision = _git(root, "rev-parse", "HEAD")
    argv = ["verilator", "--lint-only", "--no-timing", "-Wno-fatal", "--top-module", "top", "-Irtl", "rtl/top.sv"]
    parent = subprocess.run(argv, cwd=root, capture_output=True, text=True)
    assert parent.returncode != 0 and "defs.svh" in parent.stderr
    source_digests = {"rtl/top.sv": hashlib.sha256((root / "rtl/top.sv").read_bytes()).hexdigest()}
    report = {
        "report_id": hashlib.sha256(b"failed-parent").hexdigest(),
        "report_schema_version": "1.0", "final_status": "no_success", "source_revision": revision,
        "source_pin_reusable": True, "core_input_digest": None, "repo_name": "core",
        "tool_versions": {"verilator": subprocess.run(["verilator", "--version"], capture_output=True,
                                                   text=True, check=True).stdout.strip()},
        "provenance": {"source_digests": source_digests},
        "candidates": [{"candidate_id": "failed-top", "status": "failure", "top_module": "top",
                        "invocations": [{"invocation_id": hashlib.sha256(b"parent-gate").hexdigest(),
                                         "command": "verilator", "argv": argv, "source_files": ["rtl/top.sv"],
                                         "outcome": "failure", "exit_code": parent.returncode,
                                         "raw_log": parent.stderr}]}],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, report_path, report, scratch


def _proposal(case, body):
    root, _, report, _ = case
    diff = ("diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
            "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
            "@@ -0,0 +1 @@\n+" + body + "\n")
    proposal = make_repair_proposal(
        report_id=report["report_id"], candidate_id="failed-top",
        source_revision=report["source_revision"],
        source_input_digest=compute_input_digest(report["provenance"]["source_digests"]),
        gate_stage="verilator_lint", action={"type": "patch", "diff": diff,
                                              "allowed_paths": ["rtl/defs.svh"]})
    path = root.parent / "proposal.json"
    path.write_text(json.dumps(proposal.raw))
    return path


def _run(case, proposal, name):
    root, report, _, scratch = case
    return revalidate_patch(report_path=report, proposal_path=proposal, source_root=root,
                            scratch_root=scratch, output_path=root.parent / name, timeout=15)


def test_correct_include_fix_and_repeat_identity(case):
    proposal = _proposal(case, "`define VALUE 1'b1")
    first = _run(case, proposal, "first.json")
    second = _run(case, proposal, "second.json")
    assert first["repair_result"]["outcome"] == "validated"
    assert first["invocation"]["argv"] == case[2]["candidates"][0]["invocations"][0]["argv"]
    assert first["report_id"] == second["report_id"]
    assert first["before_sha256"] == second["before_sha256"]
    assert first["after_sha256"] == second["after_sha256"]
    assert first["usable_config"] is None
    assert not (case[0] / "rtl/defs.svh").exists()
    assert not list(case[3].iterdir())


def test_unavailable_required_verilator_blocks_before_replay(case, monkeypatch):
    proposal = _proposal(case, "`define VALUE 1'b1")
    monkeypatch.setattr("processor_discover.core.phase6_revalidation.shutil.which", lambda name: None)
    with pytest.raises(RevalidationBlocked, match="validation gate unavailable: verilator"):
        _run(case, proposal, "unavailable.json")
    assert not (case[0].parent / "unavailable.json").exists()
    assert not list(case[3].iterdir())


def test_bad_fix_remains_failed_and_stale_source_blocks(case):
    proposal = _proposal(case, "`define VALUE missing_symbol")
    result = _run(case, proposal, "bad.json")
    assert result["repair_result"]["outcome"] == "rejected"
    assert result["usable_config"] is None
    assert result["invocation"]["outcome"] == "failure"
    (case[0] / "rtl/top.sv").write_text("module changed; endmodule\n")
    with pytest.raises((RevalidationBlocked, ValueError)):
        _run(case, proposal, "stale.json")


def test_missing_or_multiple_gate_blocks(case):
    proposal = _proposal(case, "`define VALUE 1'b1")
    report = case[2]
    report["candidates"][0]["invocations"].append(dict(report["candidates"][0]["invocations"][0]))
    case[1].write_text(json.dumps(report))
    with pytest.raises(RevalidationBlocked, match="exactly one"):
        _run(case, proposal, "ambiguous.json")


def test_unreviewed_filelist_gate_blocks_before_patch(case):
    proposal = _proposal(case, "`define VALUE 1'b1")
    report = case[2]
    report["candidates"][0]["invocations"][0]["argv"].extend(["-f", "sources.f"])
    case[1].write_text(json.dumps(report))
    with pytest.raises(RevalidationBlocked, match="unreviewed"):
        _run(case, proposal, "filelist.json")
    assert not list(case[3].iterdir())


def test_output_cannot_replace_pinned_source(case):
    proposal = _proposal(case, "`define VALUE 1'b1")
    root, report, _, scratch = case
    before = (root / "rtl/top.sv").read_bytes()
    with pytest.raises(RevalidationBlocked, match="outside pinned source"):
        revalidate_patch(report_path=report, proposal_path=proposal, source_root=root,
                         scratch_root=scratch, output_path=root / "rtl/top.sv", timeout=15)
    assert (root / "rtl/top.sv").read_bytes() == before
