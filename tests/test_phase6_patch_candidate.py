"""Focused publication tests with synthetic lint evidence and real patch application."""

import hashlib
import json
import stat
import subprocess

import pytest

from processor_ci_configuration_contracts import (
    compute_input_digest,
    load_core,
    make_repair_proposal,
    make_repair_result,
    resolve_core_sources,
)
from processor_discover.core import phase6_patch_candidate as publisher
from processor_discover.core.patch_workspace import apply_pinned_patch, source_tree_digest


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def saved_case(tmp_path):
    root = tmp_path / "source"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl/top.sv").write_text("module top; wire x = 1'b1; endmodule\n")
    (root / "Makefile").write_text("RTL_DIR := old\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
         "commit", "-qm", "source pin")
    revision = _git(root, "rev-parse", "HEAD")
    source_digests = {path: _digest((root / path).read_bytes()) for path in ("Makefile", "rtl/top.sv")}
    argv = ["verilator", "--lint-only", "--no-timing", "--top-module", "top",
            "-Irtl", "-DEXAMPLE=1", "rtl/top.sv"]
    invocation_id = _digest(b"parent invocation")
    report_path = tmp_path / "parent.json"
    proposal_path = tmp_path / "proposal.json"
    revalidation_path = tmp_path / "revalidation.json"
    output = tmp_path / "candidates"
    output.mkdir()

    def save(*, path="Makefile", replacement="RTL_DIR := rtl\n", success=True,
             config_digest=None, full_replay_manifest=False, complete_parent_manifest=True,
             replay_output=None):
        parent_digests = source_digests if complete_parent_manifest else {
            "rtl/top.sv": source_digests["rtl/top.sv"],
        }
        parent = {
            "report_id": _digest(b"parent report"),
            "report_schema_version": "1.0",
            "final_status": "no_success",
            "source_revision": revision,
            "source_pin_reusable": True,
            "source_dirty": False,
            "core_input_digest": config_digest,
            "repo_name": "core",
            "repository_url": "https://example.org/core.git",
            "tool_versions": {"verilator": "Verilator test fixture"},
            "provenance": {"source_digests": parent_digests},
            "candidates": [{
                "candidate_id": "parent-top",
                "status": "failure",
                "top_module": "top",
                "invocations": [{
                    "invocation_id": invocation_id,
                    "command": "verilator",
                    "argv": argv,
                    "source_files": ["rtl/top.sv"],
                    "outcome": "failure",
                }],
            }],
        }
        diff = (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                f"@@ -1 +1 @@\n-{(root / path).read_text()}+{replacement}")
        proposal = make_repair_proposal(
            report_id=parent["report_id"], candidate_id="parent-top",
            source_revision=revision, source_input_digest=compute_input_digest(parent_digests),
            config_digest=config_digest, gate_stage="verilator_lint",
            action={"type": "patch", "diff": diff, "allowed_paths": [path]},
        )
        before = dict(source_digests) if full_replay_manifest else {path: source_digests[path]}
        after = {**before, path: _digest((replay_output or replacement).encode())}
        outcome = "success" if success else "failure"
        exit_code = 0 if success else 1
        stable = {
            "parent_report_id": parent["report_id"],
            "parent_candidate_id": "parent-top",
            "proposal_digest": proposal.proposal_digest,
            "source_revision": revision,
            "config_digest": config_digest,
            "argv": argv,
            "before_tree_digest": source_tree_digest(before),
            "after_tree_digest": source_tree_digest(after),
            "outcome": outcome,
            "exit_code": exit_code,
        }
        replay_id = _digest(_json_bytes(stable))
        replay = {
            "kind": "phase6-patch-revalidation",
            "schema_version": "1.0.0",
            "report_id": replay_id,
            "stable_identity": stable,
            "repair_result": make_repair_result(
                proposal, outcome="validated" if success else "rejected", risk_class="unknown",
                validation_level="deterministic" if success else "none", new_report_id=replay_id,
            ).raw,
            "usable_config": None,
            "touched_paths": [path],
            "before_sha256": before,
            "after_sha256": after,
            "parent_invocation_id": invocation_id,
            "stable_invocation_id": _digest(f"{replay_id}:verilator:1".encode()),
            "invocation": {"command": "verilator", "argv": argv, "outcome": outcome, "exit_code": exit_code},
        }
        for evidence_path, document in (
            (report_path, parent), (proposal_path, proposal.raw), (revalidation_path, replay),
        ):
            evidence_path.write_bytes(_json_bytes(document))
        return {
            "report_path": report_path, "proposal_path": proposal_path, "revalidation_path": revalidation_path,
            "output_dir": output, "source_root": root,
        }

    return save


def test_publishes_rematerializable_build_only_candidate_once(saved_case, tmp_path):
    paths = saved_case()
    released = paths["output_dir"] / "core.json"
    released.write_bytes(b"released input")
    evidence = {label: paths[param].read_bytes() for label, param in (
        ("parent", "report_path"), ("proposal", "proposal_path"), ("revalidation", "revalidation_path"),
    )}

    result = publisher.publish_patch_candidate(**paths)
    assert result.published and result.preflight.automatic_publish
    payload = result.path.read_bytes()
    assert result.sha256 == _digest(payload)
    candidate = json.loads(payload)
    assert candidate["kind"] == "phase6-patch-candidate"
    assert candidate["risk_class"] == "build-only"
    assert candidate["validation_level"] == "deterministic"
    assert candidate["parent_config_digest"] is None
    assert candidate["references"] == {
        "parent": {"sha256": _digest(evidence["parent"]),
                   "report_id": json.loads(evidence["parent"])["report_id"], "candidate_id": "parent-top"},
        "proposal": {"sha256": _digest(evidence["proposal"]),
                     "proposal_digest": result.preflight.proposal_digest},
        "revalidation": {"sha256": _digest(evidence["revalidation"]),
                         "report_id": json.loads(evidence["revalidation"])["report_id"]},
    }
    replay = json.loads(evidence["revalidation"])
    assert candidate["validation"]["argv"] == replay["stable_identity"]["argv"]
    assert candidate["validation"]["replay_invocation_id"] == replay["stable_invocation_id"]
    assert candidate["validation"]["parent_invocation_id"] == replay["parent_invocation_id"]

    source = candidate["source"]
    scratch = tmp_path / "materialized"
    scratch.mkdir()
    applied = apply_pinned_patch(
        paths["source_root"], f"git:{source['base_revision']}", source["diff"], set(source["allowed_paths"]),
        scratch, max_patch_bytes=262144, max_source_bytes=1024,
        max_source_files=10, max_changed_files=1,
    )
    assert applied.workspace is not None, applied.blocked_reason
    assert source_tree_digest(applied.before_sha256) == source["before_tree_digest"]
    assert source_tree_digest(applied.after_sha256) == source["after_tree_digest"]
    config = load_core(candidate["config"]).raw
    resolved = resolve_core_sources(config, stage="validation", source_root=applied.workspace)
    assert resolved["rtl_files"] == ["rtl/top.sv"]
    assert resolved["include_dirs"] == ["rtl"]
    assert config["elaboration"]["top"] == "top"
    assert config["tool_options"]["simulation"]["defines"] == ["EXAMPLE=1"]

    duplicate = publisher.publish_patch_candidate(**paths)
    assert not duplicate.published
    assert "already exists" in duplicate.reason
    assert result.path.read_bytes() == payload
    assert released.read_bytes() == b"released input"
    assert paths["report_path"].read_bytes() == evidence["parent"]
    assert paths["proposal_path"].read_bytes() == evidence["proposal"]
    assert paths["revalidation_path"].read_bytes() == evidence["revalidation"]
    assert not _git(paths["source_root"], "status", "--porcelain", "--untracked-files=all")
    assert set(paths["output_dir"].iterdir()) == {released, result.path}


@pytest.mark.parametrize(("changes", "reason"), [
    ({"path": "rtl/top.sv", "replacement": "module top; wire x = 1'b0; endmodule\n"},
     "missing reviewer approval"),
    ({"success": False}, "validation failed or blocked"),
    ({"config_digest": "a" * 64}, "exact pinned input config"),
    ({"complete_parent_manifest": False}, "complete parent source manifest"),
    ({"replay_output": "RTL_DIR := other\n"}, "differs from the validated replay output"),
    ({"full_replay_manifest": True}, "touched_paths key mismatch"),
])
def test_refuses_unapproved_or_irreproducible_candidates(saved_case, changes, reason):
    paths = saved_case(**changes)
    result = publisher.publish_patch_candidate(**paths)
    assert not result.published and result.sha256 is None
    assert reason in result.reason
    assert list(paths["output_dir"].iterdir()) == []


def test_refuses_missing_checkout_and_output_inside_checkout(saved_case):
    paths = saved_case()
    result = publisher.publish_patch_candidate(**(paths | {"source_root": None}))
    assert not result.published
    assert "clean source checkout is required" in result.reason

    result = publisher.publish_patch_candidate(**(paths | {"output_dir": paths["source_root"] / "rtl"}))
    assert not result.published
    assert "outside the source checkout" in result.reason
    assert not _git(paths["source_root"], "status", "--porcelain", "--untracked-files=all")


@pytest.mark.parametrize("failure", ["file fsync", "commit link", "directory fsync"])
def test_atomic_failure_leaves_no_candidate_or_temporary_file(saved_case, monkeypatch, failure):
    paths = saved_case()
    real_fsync = publisher.os.fsync

    def fsync(fd):
        kind = "directory fsync" if stat.S_ISDIR(publisher.os.fstat(fd).st_mode) else "file fsync"
        if failure == kind:
            raise OSError(f"injected {failure} failure")
        return real_fsync(fd)

    def link(*args, **kwargs):
        raise OSError("injected commit link failure")

    monkeypatch.setattr(publisher.os, "fsync", fsync)
    if failure == "commit link":
        monkeypatch.setattr(publisher.os, "link", link)
    result = publisher.publish_patch_candidate(**paths)
    assert not result.published and result.sha256 is None
    assert f"injected {failure} failure" in result.reason
    assert list(paths["output_dir"].iterdir()) == []
