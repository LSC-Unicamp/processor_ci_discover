"""A submitted VeeR recipe yields a saved, consumable neutral lint config."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from processor_ci_configuration_contracts import compute_input_digest, load_core, make_repair_proposal, resolve_core_sources

from processor_discover import repair_cli
from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport
from processor_discover.core.phase6_agent_isolation import AgentCommandResult
from processor_discover.core.phase6_recipe_producer import OUTPUTS, produce_veer_eh1_recipe


def _git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def _case(tmp_path):
    root = tmp_path / "core"
    contents = {
        "README.md": "Run $RV_ROOT/configs/veer.config with -target=name; `default` is available.\n",
        "tools/Makefile": ("VEER_CONFIG = ${RV_ROOT}/configs/veer.config\n"
                           "target = default\nCONF_PARAMS = -set iccm_enable\n"),
        "configs/veer.config": ('my $target = "default";\nGetOptions("target=s" => \\$target, '
                                 '"set=s@" => \\@sets, "iccm_enable=s" => \\$iccm_enable);\n'),
        "tools/JSON.pm": "package JSON;\n",
        "tools/picmap": "#!/usr/bin/perl\n",
        "tools/unrollforverilator": "#!/usr/bin/perl\n",
        "veer.core": (
            "CAPI=2:\nfilesets:\n  rtl:\n    files: [design/top.sv]\n  includes:\n"
            "    files:\n      - design/include/global.h: {is_include_file: true}\n"
            "targets:\n  lint:\n    toplevel: veer_wrapper\n    filesets: [includes, rtl]\n"
        ),
        "design/include/global.h": "`define GLOBAL_TEST 1'b1\n",
        "design/top.sv": (
            'module veer_wrapper(output wire test);\n`include "global.h"\n'
            '`include "pic_map_auto.h"\nassign test = `CONFIG_TEST & `GLOBAL_TEST & `PIC_TEST;\nendmodule\n'
        ),
    }
    for name, value in contents.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test",
                    "-c", "user.email=test@example.invalid", "commit", "-qm", "pin"], check=True)
    revision = _git(root, "rev-parse", "HEAD")
    parent_digests = {"design/top.sv": hashlib.sha256((root / "design/top.sv").read_bytes()).hexdigest()}
    invocation = CandidateInvocationRecord(
        command="verilator", argv=["verilator", "--lint-only", "design/top.sv"],
        input_files=["design/top.sv"], source_files=["design/top.sv"],
        include_dirs=[], outcome="failure", exit_code=1, raw_log="missing generated header",
    )
    version = subprocess.check_output(["verilator", "--version"], text=True).strip()
    report = DiscoveryReport(
        repo_name="Cores-VeeR-EH1", repository_url="https://example.org/veer.git",
        provenance={"repository_revision": revision, "repository_dirty": False,
                    "source_digests": parent_digests, "tool_versions": {"verilator": version}},
        candidates=[CandidateResult(top_module="veer", files=["design/top.sv"],
                                    invocations=[invocation])],
    ).to_dict()
    proposal = make_repair_proposal(
        report_id=report["report_id"], candidate_id=report["candidates"][0]["candidate_id"],
        source_revision=revision, source_input_digest=compute_input_digest(parent_digests),
        gate_stage="lint", action={
            "type": "preparation_recipe",
            "argv": ["configs/veer.config", "-target=default", "-set", "iccm_enable"],
            "workdir": ".", "env": {"RV_ROOT": ".", "BUILD_PATH": "snapshots/default"},
        },
    )
    report_path, proposal_path = tmp_path / "report.json", tmp_path / "proposal.json"
    report_path.write_text(json.dumps(report))
    proposal_path.write_text(json.dumps(proposal.raw))
    state, scratch = tmp_path / "state", tmp_path / "scratch"
    state.mkdir(mode=0o700)
    scratch.mkdir()
    return root, report_path, proposal_path, state, scratch, proposal


def _call(case, operation, capsys):
    root, report, proposal, state, scratch, _ = case
    args = [operation, "--report", str(report), "--source-root", str(root),
            "--state-dir", str(state), "--scratch-root", str(scratch),
            "--proposal", str(proposal)]
    code = repair_cli.main(args)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_mcp_recipe_validates_neutral_config_and_result_is_read_only(tmp_path, monkeypatch, capsys):
    case = _case(tmp_path)
    def fake_perl(argv, source, output, **kwargs):
        assert argv == ("/usr/bin/perl", "/source/configs/veer.config", "-target=default",
                        "-set", "iccm_enable")
        assert kwargs["trusted_env"]["BUILD_PATH"] == "/scratch/generated"
        for name in OUTPUTS:
            data = {"common_defines.vh": "`define CONFIG_TEST 1'b1\n",
                    "pic_map_auto.h": "`define PIC_TEST 1'b1\n"}.get(name, name)
            (output / "generated" / name).write_text(data)
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap", "--", *argv))

    monkeypatch.setattr("processor_discover.core.phase6_veer_mcp_runner._host_runtime",
                        lambda: ([], []))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_perl)
    assert _call(case, "propose", capsys)[1]["status"] == "accepted"
    code, result = _call(case, "validate", capsys)
    assert code == 0 and result["status"] == "validated"
    config = load_core(json.loads(open(result["config_path"]).read()))
    resolved = resolve_core_sources(config.raw, stage="validation",
                                    source_root=Path(result["prepared_root"]))
    assert config.raw["elaboration"]["top"] == "veer_wrapper"
    assert config.raw["design"]["selected_values"] == {"iccm_enable": True}
    assert resolved["rtl_files"] == ["generated/common_defines.vh", "design/top.sv"]
    assert resolved["include_dirs"] == ["generated", "design/include"]
    saved = json.loads(open(result["result_path"]).read())
    assert saved["validation"]["outcome"] == "success"
    assert saved["repair_result"]["outcome"] == "validated"
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("reran")))
    assert _call(case, "validate", capsys)[1] == result
    assert _call(case, "result", capsys)[1] == result
    assert _git(case[0], "status", "--porcelain") == ""


def test_unreviewed_recipe_selection_rejected_before_sandbox(tmp_path, monkeypatch):
    root, report_path, proposal_path, _, scratch, _ = _case(tmp_path)
    report = json.loads(report_path.read_text())
    proposal = json.loads(proposal_path.read_text())
    proposal["action"]["argv"][-1] = "unknown_option"
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched")))
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=report["provenance"]["source_digests"],
    )
    assert result.outcome == "blocked" and not result.artifact_digests


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_tampered_prepared_input_cannot_be_read_as_valid_result(tmp_path, monkeypatch, capsys):
    case = _case(tmp_path)
    def fake_perl(argv, source, output, **kwargs):
        for name in OUTPUTS:
            data = {"common_defines.vh": "`define CONFIG_TEST 1'b1\n",
                    "pic_map_auto.h": "`define PIC_TEST 1'b1\n"}.get(name, name)
            (output / "generated" / name).write_text(data)
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap", "--", *argv))
    monkeypatch.setattr("processor_discover.core.phase6_veer_mcp_runner._host_runtime",
                        lambda: ([], []))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_perl)
    _call(case, "propose", capsys)
    result = _call(case, "validate", capsys)[1]
    assert result["status"] == "validated"
    prepared = tmp_path / "state" / (case[-1].proposal_digest + "-recipe") / "prepared"
    (prepared / "design/top.sv").write_text("module changed; endmodule\n")
    code, reply = _call(case, "result", capsys)
    assert code == 2 and reply["status"] == "input_error"
