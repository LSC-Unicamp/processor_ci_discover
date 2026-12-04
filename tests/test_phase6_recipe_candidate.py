"""Exercise the VeeR exception with a small pinned source tree and real lint."""

import base64
import json
import shutil
import stat
import subprocess
from dataclasses import replace
from hashlib import sha256

import pytest
from processor_ci_configuration_contracts import compute_input_digest, make_repair_proposal

from processor_discover.core import phase6_recipe_candidate as candidate
from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport
from processor_discover.core.phase6_agent_isolation import AgentCommandResult
from processor_discover.core.phase6_publication_policy import PublicationDecision
from processor_discover.core.phase6_recipe_producer import OUTPUTS, produce_veer_eh1_recipe


def digest(data):
    return sha256(data).hexdigest()


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def save_inputs(work, root, authored_files, invocation, tool_version, *, config_digest=None):
    """Save a real Discover report-model document and one canonical proposal."""
    revision = git(root, "rev-parse", "HEAD")
    files = {path: digest((root / path).read_bytes()) for path in authored_files}
    parent = DiscoveryReport(
        repo_name="VeeR", repository_url="https://example.org/veer.git",
        core_input_digest=config_digest,
        provenance={"repository_revision": revision, "repository_dirty": False,
                    "source_digests": files, "tool_versions": {"verilator": tool_version}},
        candidates=[CandidateResult(top_module="veer_wrapper", files=invocation.source_files,
                                    include_dirs=invocation.include_dirs, invocations=[invocation])],
    ).to_dict()
    proposal = make_repair_proposal(
        report_id=parent["report_id"], candidate_id=parent["candidates"][0]["candidate_id"],
        source_revision=revision, source_input_digest=compute_input_digest(files),
        config_digest=config_digest, gate_stage="verilator_lint",
        action={"type": "preparation_recipe",
                "argv": ["/usr/bin/perl", "/source/configs/veer.config", "-target=default"],
                "env": {"RV_ROOT": "/source", "BUILD_PATH": "/scratch/generated"}, "workdir": "."},
    )
    report_path, proposal_path = work / "parent.json", work / "proposal.json"
    report_path.write_text(json.dumps(parent))
    proposal_path.write_text(json.dumps(proposal.raw))
    return {"report_path": report_path, "parent_sha256": digest(report_path.read_bytes()),
            "proposal_path": proposal_path, "proposal_digest": proposal.proposal_digest,
            "source_root": root}


@pytest.fixture
def recipe_case(tmp_path, monkeypatch):
    root = tmp_path / "source"
    contents = {
        "README.md": "Use $RV_ROOT/configs/veer.config with -target=name or `default`.\n",
        "tools/Makefile": "VEER_CONFIG = ${RV_ROOT}/configs/veer.config\ntarget = default\n",
        "configs/veer.config": 'my $target = "default";\nGetOptions("target=s" => \\$target);\n',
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
    for relative, text in contents.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "pin")
    authored = ["veer.core", "design/top.sv", "design/include/global.h"]
    rtl = ["design/top.sv"]
    includes = ["design/include"]
    argv = ["verilator", "--lint-only", "--no-timing", "-Wno-fatal", "--top-module",
            "veer_wrapper", "-Idesign/include", *rtl]
    version = (subprocess.check_output(["verilator", "--version"], text=True).strip()
               if shutil.which("verilator") else "Verilator fixture")
    invocation = CandidateInvocationRecord(
        command="verilator", argv=argv, input_files=rtl, source_files=rtl, include_dirs=includes,
        outcome="failure", exit_code=1, raw_log="%Error: missing generated config",
    )
    inputs = save_inputs(tmp_path, root, authored, invocation, version)
    producer_root = tmp_path / "producer"
    producer_root.mkdir()

    def fake_perl(args, source, output, **kwargs):
        for name in OUTPUTS:
            data = {"common_defines.vh": "`define CONFIG_TEST 1'b1\n",
                    "pic_map_auto.h": "`define PIC_TEST 1'b1\n"}.get(name, name)
            (output / "generated" / name).write_text(data)
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap", "--", *args))

    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_perl)
    report = json.loads(inputs["report_path"].read_bytes())
    inputs["produced"] = produce_veer_eh1_recipe(
        json.loads(inputs["proposal_path"].read_bytes()), root, producer_root,
        runtime_files=[], runtime_dirs=[], parent_source_digests=report["provenance"]["source_digests"],
    )
    assert inputs["produced"].outcome == "success", inputs["produced"].reason
    inputs["output_dir"] = tmp_path / "candidates"
    inputs["output_dir"].mkdir()
    return inputs


def rewrite_parent(inputs, edit):
    report = json.loads(inputs["report_path"].read_bytes())
    edit(report)
    inputs["report_path"].write_text(json.dumps(report))
    inputs["parent_sha256"] = digest(inputs["report_path"].read_bytes())


def replace_generated(inputs, name, data, *, update_pin=False):
    produced = inputs["produced"]
    relative = f"generated/{name}"
    (produced.stage / "output" / relative).write_bytes(data)
    if update_pin:
        inputs["produced"] = replace(produced, artifact_digests={
            **produced.artifact_digests, relative: digest(data),
        })


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_lint_and_publish_once(recipe_case):
    inputs = recipe_case
    parent_bytes = inputs["report_path"].read_bytes()
    released = inputs["output_dir"] / "core.json"
    released.write_bytes(b"released")
    result = candidate.publish_recipe_candidate(**inputs)
    assert result.published, result.reason
    assert digest(result.path.read_bytes()) == result.sha256
    document = json.loads(result.path.read_bytes())
    validation = document["validation"]
    assert document["kind"] == "phase6-recipe-candidate"
    assert document["risk_class"] == "unknown" and document["validation_level"] == "deterministic"
    assert validation["scope"] == "RTL-only" and "behavior" in validation["unresolved"]
    assert validation["outcome"] == "success" and validation["exit_code"] == 0
    assert validation["source_files"] == ["generated/common_defines.vh", "design/top.sv"]
    assert validation["replay_argv"][6:] == [
        "-Igenerated", "-Idesign/include", "generated/common_defines.vh", "design/top.sv",
    ]
    assert set(validation["input_digests"]) == {
        "generated/common_defines.vh", "generated/pic_map_auto.h",
        "design/top.sv", "design/include/global.h",
    }
    assert document["config"]["source_sets"]["files"] == validation["source_files"]
    for path, encoded in document["production"]["artifacts_base64"].items():
        assert digest(base64.b64decode(encoded)) == inputs["produced"].artifact_digests[path]
    assert document["references"]["parent"]["sha256"] == digest(parent_bytes)
    assert document["references"]["proposal"]["proposal_digest"] == inputs["proposal_digest"]
    again = candidate.publish_recipe_candidate(**inputs)
    assert not again.published and "already exists" in again.reason
    assert released.read_bytes() == b"released"
    assert inputs["report_path"].read_bytes() == parent_bytes
    assert git(inputs["source_root"], "status", "--porcelain") == ""


@pytest.mark.parametrize("change, message", [
    ("parent", "parent report digest"),
    ("proposal", "canonical proposal digest"),
    ("source", "checkout is dirty"),
    ("revision", "source_revision does not match"),
    ("source-pin", "source input digest mismatch"),
    ("artifact", "generated artifact digest"),
    ("symlink", "artifact"),
    ("extra", "extra entries"),
    ("wide-include", "unsupported include directive"),
    ("missing-include", "unsupported or ambiguous include closure"),
    ("argv", "matching source-only"),
    ("top", "matching source-only"),
    ("input-files", "matching source-only"),
    ("isolated", "successful isolated"),
    ("recipe-argv", "isolated invocation differ"),
    ("missing-tool", "Verilator is unavailable"),
    ("duplicate", "already exists"),
    ("inside-source", "overlaps source"),
    ("output-link", "must not be a symlink"),
])
def test_refuses_before_lint(recipe_case, monkeypatch, change, message):
    inputs = recipe_case
    produced = inputs["produced"]
    if change == "parent":
        inputs["report_path"].write_bytes(inputs["report_path"].read_bytes() + b"\n")
    elif change == "proposal":
        proposal = json.loads(inputs["proposal_path"].read_bytes())
        proposal["evidence"]["references"] = ["README.md"]
        inputs["proposal_path"].write_text(json.dumps(proposal))
    elif change == "source":
        (inputs["source_root"] / "design/top.sv").write_text("changed")
    elif change == "revision":
        rewrite_parent(inputs, lambda report: report.update(source_revision="1" * 40))
    elif change == "source-pin":
        rewrite_parent(inputs, lambda report: report["provenance"]["source_digests"].update(
            {"design/top.sv": "1" * 64}))
    elif change == "artifact":
        replace_generated(inputs, "pic_map_auto.h", b"changed")
    elif change == "symlink":
        header = produced.stage / "output/generated/common_defines.vh"
        header.unlink()
        header.symlink_to(inputs["report_path"])
    elif change == "extra":
        (produced.stage / "output/generated/extra.svh").touch()
    elif change in {"wide-include", "missing-include"}:
        include = b'"/etc/passwd"' if change == "wide-include" else b'"missing.svh"'
        replace_generated(inputs, "common_defines.vh", b"`include " + include + b"\n", update_pin=True)
    elif change == "argv":
        rewrite_parent(inputs, lambda report: report["candidates"][0]["invocations"][0]["argv"].append("--sv"))
    elif change == "top":
        rewrite_parent(inputs, lambda report: report["candidates"][0].update(top_module="veer"))
    elif change == "input-files":
        rewrite_parent(inputs, lambda report: report["candidates"][0]["invocations"][0]["source_files"].clear())
    elif change == "isolated":
        inputs["produced"] = replace(produced, command=replace(produced.command, sandbox_started=False))
    elif change == "recipe-argv":
        inputs["produced"] = replace(produced, argv=("perl",))
    elif change == "missing-tool":
        monkeypatch.setattr(candidate.shutil, "which", lambda name: None)
    elif change == "duplicate":
        target = inputs["output_dir"] / f"recipe-candidate-{inputs['proposal_digest']}.json"
        target.symlink_to("missing")
    elif change == "inside-source":
        inputs["output_dir"] = inputs["source_root"] / "design"
    elif change == "output-link":
        target = inputs["output_dir"].with_name("link")
        target.symlink_to(inputs["output_dir"], target_is_directory=True)
        inputs["output_dir"] = target
    initial_names = set(inputs["output_dir"].iterdir())
    monkeypatch.setattr(candidate, "run_verilator", lambda *a, **kw: pytest.fail("launched lint"))
    result = candidate.publish_recipe_candidate(**inputs)
    assert not result.published and message in result.reason
    assert set(inputs["output_dir"].iterdir()) == initial_names


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
@pytest.mark.parametrize("change, message", [
    ("failed-gate", "matching Verilator lint failed"),
    ("version", "version differs"),
    ("policy", "exception refused"),
    ("write", "injected directory fsync failure"),
])
def test_no_candidate_after_failed_validation_or_commit(recipe_case, monkeypatch, change, message):
    if change == "failed-gate":
        replace_generated(recipe_case, "common_defines.vh", b"`define WRONG 1'b0\n", update_pin=True)
    elif change == "version":
        rewrite_parent(recipe_case, lambda report: report["tool_versions"].update(verilator="Verilator 0.0"))
    elif change == "policy":
        def refuse(**kwargs):
            assert kwargs["action_type"] == "preparation_recipe" and all(kwargs["evidence"].values())
            return PublicationDecision(False, False, "exception refused", "deterministic")
        monkeypatch.setattr(candidate, "evaluate_publication_policy", refuse)
    elif change == "write":
        real_fsync = candidate.os.fsync

        def fail_directory_fsync(fd):
            if stat.S_ISDIR(candidate.os.fstat(fd).st_mode):
                raise OSError("injected directory fsync failure")
            real_fsync(fd)

        monkeypatch.setattr(candidate.os, "fsync", fail_directory_fsync)
    result = candidate.publish_recipe_candidate(**recipe_case)
    assert not result.published and message in result.reason
    assert not list(recipe_case["output_dir"].iterdir())
