"""A real isolated Verilator lint repair through detached publication."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from jsonschema import validate
from processor_ci_configuration_contracts import (
    compute_input_digest,
    load_core,
    make_repair_proposal,
    resolve_core_sources,
)

from processor_discover.core import phase6_revalidation
from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport
from processor_discover.core.output import collect_provenance
from processor_discover.core.patch_workspace import apply_pinned_patch, source_tree_digest
from processor_discover.core.phase6_patch_candidate import publish_patch_candidate
from processor_discover.core.phase6_patch_publication_preflight import run_preflight
from processor_discover.core.preparation_isolation import build_preparation_sandbox_argv


FILELIST = "build/lint.f"
SOURCES = ["rtl/helper.sv", "rtl/top.sv"]
PARENT_FILELIST = "\n".join(SOURCES) + "\n"
INCLUDE_FIX = "+incdir+headers\n"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture(scope="module")
def failed_parent(tmp_path_factory):
    if not shutil.which("verilator") or not shutil.which("bwrap"):
        pytest.skip("Verilator and Bubblewrap are required")
    base = tmp_path_factory.mktemp("filelist-parent")
    source = base / "source"
    files = {
        FILELIST: PARENT_FILELIST,
        "headers/defs.svh": "`define VALUE 1'b1\n",
        "rtl/helper.sv": "module helper; endmodule\n",
        "rtl/top.sv": '`include "defs.svh"\nmodule top; wire x = `VALUE; helper h(); endmodule\n',
    }
    for path, contents in files.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)
    _git(source, "init", "-q")
    _git(source, "add", ".")
    _git(source, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "source pin")

    parent_workspace = base / "parent-gate"
    shutil.copytree(source, parent_workspace, ignore=shutil.ignore_patterns(".git"))

    def isolated(args):
        argv = build_preparation_sandbox_argv(args, source, source, parent_workspace)
        return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)

    sandbox_probe = isolated(["/bin/true"])
    if sandbox_probe.returncode:
        pytest.skip(f"Bubblewrap sandbox unavailable: {sandbox_probe.stderr.strip()}")
    version = isolated(["verilator", "--version"])
    version.check_returncode()
    argv = ["verilator", "--lint-only", "--no-timing", "--top-module", "top",
            "-Irtl", "-DEXAMPLE=1", "-f", FILELIST]
    result = isolated(argv)
    assert result.returncode != 0
    assert "Cannot find include file" in result.stderr and "defs.svh" in result.stderr
    invocation = CandidateInvocationRecord(
        command="verilator", argv=argv, input_files=[FILELIST], source_files=SOURCES,
        include_dirs=["rtl"], isolation_mode="bubblewrap",
        outcome="failure", exit_code=result.returncode, raw_log=result.stdout + result.stderr,
    )
    candidate = CandidateResult(top_module="top", top_file=SOURCES[-1], files=SOURCES,
                                invocations=[invocation], exit_code=result.returncode)
    provenance = collect_provenance(str(source), source_files=list(files))
    provenance["tool_versions"]["verilator"] = version.stdout.strip()
    report = DiscoveryReport(
        repo_name="filelist-core", repository_url="https://example.org/filelist-core.git",
        candidates=[candidate], provenance=provenance, repo_root=str(source),
    ).to_dict()
    schema_path = Path(__file__).resolve().parents[1] / "schemas/report-schema-v1.json"
    validate(report, json.loads(schema_path.read_text()))
    assert report["final_status"] == "no_success"
    return source, files, report


def _save_case(failed_parent, tmp_path, *, replacement=PARENT_FILELIST + INCLUDE_FIX, extra_patch="", mutate=None):
    source, _, report = failed_parent
    report = json.loads(json.dumps(report))
    if mutate is not None:
        mutate(report)
    hunk = "".join("-" + line for line in PARENT_FILELIST.splitlines(keepends=True))
    hunk += "".join("+" + line for line in replacement.splitlines(keepends=True))
    diff = (f"diff --git a/{FILELIST} b/{FILELIST}\n--- a/{FILELIST}\n+++ b/{FILELIST}\n"
            f"@@ -1,2 +1,{len(replacement.splitlines())} @@\n{hunk}{extra_patch}")
    proposal = make_repair_proposal(
        report_id=report["report_id"], candidate_id=report["candidates"][0]["candidate_id"],
        source_revision=report["source_revision"],
        source_input_digest=compute_input_digest(report["provenance"]["source_digests"]),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": diff, "allowed_paths": [FILELIST, *([SOURCES[0]] if extra_patch else [])]},
    )
    report_path, proposal_path = tmp_path / "parent.json", tmp_path / "proposal.json"
    report_path.write_text(json.dumps(report))
    proposal_path.write_text(json.dumps(proposal.raw))
    return {"report_path": report_path, "proposal_path": proposal_path, "source_root": source}


def test_real_filelist_include_repair_publishes_resolvable_candidate(failed_parent, tmp_path):
    inputs = _save_case(failed_parent, tmp_path)
    source, files, parent = failed_parent
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    replay_path = tmp_path / "revalidation.json"
    replay = phase6_revalidation.revalidate_patch(**inputs, scratch_root=scratch, output_path=replay_path)
    parent_invocation = parent["candidates"][0]["invocations"][0]
    assert replay["invocation"]["argv"] == parent_invocation["argv"]
    assert replay["invocation"]["exit_code"] == 0
    assert replay["invocation"]["outcome"] == "success"
    assert replay["before_sha256"] == {FILELIST: parent["provenance"]["source_digests"][FILELIST]}
    assert replay["after_sha256"] == {
        FILELIST: hashlib.sha256((PARENT_FILELIST + INCLUDE_FIX).encode()).hexdigest(),
    }
    assert replay["usable_config"] is None
    evidence = {
        "filelist": FILELIST, "source_files": SOURCES,
        "parent_include_dirs": ["rtl"], "include_dirs": ["rtl", "headers"],
    }
    assert replay["stable_identity"]["effective_inputs"] == evidence
    assert list(scratch.iterdir()) == []
    evidence_paths = {key: inputs[key] for key in ("report_path", "proposal_path")}
    evidence_paths["revalidation_path"] = replay_path
    original_evidence = {path: path.read_bytes() for path in evidence_paths.values()}
    preflight = run_preflight(**evidence_paths)
    assert preflight.automatic_publish and preflight.risk_class == "build-only"
    assert preflight.candidate_validation_level == "deterministic"

    output = tmp_path / "candidates"
    output.mkdir()
    released = output / "released.json"
    released.write_bytes(b'{"original": true}\n')
    published = publish_patch_candidate(**evidence_paths, source_root=source, output_dir=output)
    assert published.published, published.reason
    document = json.loads(published.path.read_bytes())
    assert document["validation"]["effective_inputs"] == evidence
    assert document["validation"]["argv"] == parent_invocation["argv"]
    assert document["validation"]["parent_invocation_id"] == parent_invocation["invocation_id"]
    assert document["validation"]["replay_invocation_id"] == replay["stable_invocation_id"]

    pin = document["source"]
    applied = apply_pinned_patch(
        source, "git:" + pin["base_revision"], pin["diff"], set(pin["allowed_paths"]), scratch,
        max_patch_bytes=4096, max_source_bytes=4096, max_source_files=8, max_changed_files=1,
    )
    assert applied.workspace is not None, applied.blocked_reason
    assert source_tree_digest(applied.before_sha256) == pin["before_tree_digest"]
    assert source_tree_digest(applied.after_sha256) == pin["after_tree_digest"]
    core = load_core(document["config"]).raw
    resolved = resolve_core_sources(core, stage="validation", source_root=applied.workspace)
    assert resolved["rtl_files"] == SOURCES
    assert resolved["include_dirs"] == ["rtl", "headers"]
    assert core["elaboration"]["top"] == "top"
    assert core["tool_options"]["simulation"]["defines"] == ["EXAMPLE=1"]
    assert set(output.iterdir()) == {released, published.path}
    assert released.read_bytes() == b'{"original": true}\n'
    assert all(path.read_bytes() == original for path, original in original_evidence.items())
    assert {path: (source / path).read_text() for path in files} == files
    assert not _git(source, "status", "--porcelain", "--untracked-files=all")


@pytest.mark.parametrize(("replacement", "reason"), [
    (PARENT_FILELIST + "-f nested.f\n", "unreviewed options"),
    (PARENT_FILELIST + "+incdir+../headers\n", "unreviewed options"),
    (PARENT_FILELIST + "+incdir+${HEADERS}\n", "unreviewed options"),
    (PARENT_FILELIST + "+incdir+headers --exe\n", "unreviewed options"),
    (PARENT_FILELIST + "-CFLAGS\n", "unreviewed options"),
    (PARENT_FILELIST + "rtl/unrecorded.sv\n", "unpinned source"),
    (PARENT_FILELIST + "+incdir+absent\n", "absent from the pinned tree"),
    (SOURCES[1] + "\n" + SOURCES[0] + "\n" + INCLUDE_FIX, "changes the ordered HDL sources"),
    (PARENT_FILELIST + "\n" * 1025 + INCLUDE_FIX, "line limit"),
])
def test_rejects_unsafe_filelist_edits_before_lint(failed_parent, tmp_path, monkeypatch, replacement, reason):
    inputs = _save_case(failed_parent, tmp_path, replacement=replacement)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    output = tmp_path / "revalidation.json"
    monkeypatch.setattr(phase6_revalidation, "_filelist_sandbox", lambda *args: pytest.fail("unexpected launch"))
    with pytest.raises(phase6_revalidation.RevalidationBlocked, match=reason):
        phase6_revalidation.revalidate_patch(**inputs, scratch_root=scratch, output_path=output)
    assert not output.exists()
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(("change", "reason"), [
    ("manifest", "complete parent source manifest"),
    ("effective-includes", "differ from the parent invocation evidence"),
    ("escaping-argv", "unreviewed filelist path"),
    ("additional-patch", "patch to the pinned filelist only"),
    ("no-isolation", "lacks isolated lint evidence"),
])
def test_requires_pinned_isolated_parent_and_filelist_only_patch(failed_parent, tmp_path, monkeypatch, change, reason):
    def mutate(report):
        invocation = report["candidates"][0]["invocations"][0]
        if change == "manifest":
            del report["provenance"]["source_digests"]["headers/defs.svh"]
        elif change == "effective-includes":
            invocation["include_dirs"] = []
        elif change == "escaping-argv":
            invocation["argv"][-1] = "../lint.f"
        elif change == "no-isolation":
            del invocation["isolation_mode"]

    extra_patch = ""
    if change == "additional-patch":
        extra_patch = ("diff --git a/rtl/helper.sv b/rtl/helper.sv\n--- a/rtl/helper.sv\n+++ b/rtl/helper.sv\n"
                       "@@ -1 +1 @@\n-module helper; endmodule\n+module helper; wire z; endmodule\n")
    inputs = _save_case(failed_parent, tmp_path, mutate=mutate, extra_patch=extra_patch)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(phase6_revalidation, "_filelist_sandbox", lambda *args: pytest.fail("unexpected launch"))
    with pytest.raises(phase6_revalidation.RevalidationBlocked, match=reason):
        phase6_revalidation.revalidate_patch(**inputs, scratch_root=scratch, output_path=tmp_path / "revalidation.json")
    assert list(scratch.iterdir()) == []


def test_publisher_requires_matching_effective_replay_inputs(failed_parent, tmp_path):
    inputs = _save_case(failed_parent, tmp_path)
    scratch, output = tmp_path / "scratch", tmp_path / "candidates"
    scratch.mkdir()
    output.mkdir()
    replay_path = tmp_path / "revalidation.json"
    replay = phase6_revalidation.revalidate_patch(**inputs, scratch_root=scratch, output_path=replay_path)
    replay["invocation"]["include_dirs"] = ["rtl"]
    replay_path.write_text(json.dumps(replay))
    result = publish_patch_candidate(**inputs, revalidation_path=replay_path, output_dir=output)
    assert result.preflight.automatic_publish
    assert not result.published
    assert "matching effective filelist input evidence" in result.reason
    assert list(output.iterdir()) == []
