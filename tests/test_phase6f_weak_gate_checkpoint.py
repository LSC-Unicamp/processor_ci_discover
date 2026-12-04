"""Phase 6F.2 — Weak-gate checkpoint: fake-agent patch passes weak check but parent lint still fails.

This test exercises the full chain without touching production modules:
  1. A fake-agent proposes a patch whose diff syntax is valid and the patch
     applies cleanly (the "weak check" passes).
  2. The exact required parent lint gate (Verilator) still fails after
     application (the weak check is insufficient).
  3. Phase 6D revalidation records rejection with no usable config.
  4. Phase 6E publication policy records rejection — no auto-publish,
     no review, and no usable config.
  5. When the required parent gate (Verilator) is unavailable, the
     entire pipeline is blocked rather than passed.

Only changed-path checks are exercised; no broad suite is run.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_ci_configuration_contracts import compute_input_digest, make_repair_proposal
from processor_discover.core.phase6_publication_policy import (
    PublicationDecision,
    evaluate_publication_policy,
)
from processor_discover.core.phase6_revalidation import RevalidationBlocked, revalidate_patch


pytestmark = pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _git(root, *args):
    """Run a git command inside *root* and return stdout."""
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_case(tmp_path):
    """Create a minimal Verilator-failing RTL repo and return (root, report_path, report, scratch)."""
    root = tmp_path / "core"
    (root / "rtl").mkdir(parents=True)
    # A design that references an undefined macro — Verilator lint will fail.
    (root / "rtl/top.sv").write_text(
        '`include "defs.svh"\nmodule top; wire x = `VALUE; endmodule\n'
    )
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "pin")
    revision = _git(root, "rev-parse", "HEAD")

    # Run Verilator to capture the real failure.
    argv = [
        "verilator", "--lint-only", "--no-timing", "-Wno-fatal",
        "--top-module", "top", "-Irtl", "rtl/top.sv",
    ]
    parent_result = subprocess.run(argv, cwd=root, capture_output=True, text=True)
    assert parent_result.returncode != 0 and "defs.svh" in parent_result.stderr

    source_digests = {"rtl/top.sv": hashlib.sha256((root / "rtl/top.sv").read_bytes()).hexdigest()}
    report = {
        "report_id": hashlib.sha256(b"failed-parent").hexdigest(),
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "tool_versions": {
            "verilator": subprocess.run(
                ["verilator", "--version"], capture_output=True, text=True, check=True
            ).stdout.strip(),
        },
        "provenance": {"source_digests": source_digests},
        "candidates": [
            {
                "candidate_id": "failed-top",
                "status": "failure",
                "top_module": "top",
                "invocations": [
                    {
                        "invocation_id": hashlib.sha256(b"parent-gate").hexdigest(),
                        "command": "verilator",
                        "argv": argv,
                        "source_files": ["rtl/top.sv"],
                        "outcome": "failure",
                        "exit_code": parent_result.returncode,
                        "raw_log": parent_result.stderr,
                    }
                ],
            }
        ],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, report_path, report, scratch


def _make_proposal(root, report, body):
    """Create a fake-agent repair proposal that defines *body* as defs.svh."""
    diff = (
        "diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
        "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
        "@@ -0,0 +1 @@\n+" + body + "\n"
    )
    proposal = make_repair_proposal(
        report_id=report["report_id"],
        candidate_id="failed-top",
        source_revision=report["source_revision"],
        source_input_digest=compute_input_digest(report["provenance"]["source_digests"]),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": diff, "allowed_paths": ["rtl/defs.svh"]},
    )
    path = root.parent / "proposal.json"
    path.write_text(json.dumps(proposal.raw))
    return path


def _run_revalidation(case, proposal, name):
    """Run revalidate_patch and write the output report."""
    root, report, _, scratch = case
    return revalidate_patch(
        report_path=report,
        proposal_path=proposal,
        source_root=root,
        scratch_root=scratch,
        output_path=root.parent / name,
        timeout=15,
    )


# ---------------------------------------------------------------------------
# (a) Weak check passes: diff is valid and patch applies cleanly
# ---------------------------------------------------------------------------


def test_fake_agent_patch_weak_check_passes(tmp_path):
    """A fake-agent patch with valid diff syntax and clean application is accepted by the weak check."""
    root, report_path, report, scratch = _make_case(tmp_path)

    # The weak check: validate diff syntax and apply it.
    proposal_path = _make_proposal(root, report, "`define VALUE 1'b1")

    # The diff is well-formed (checked by make_repair_proposal contract).
    # The patch applies cleanly to the scratch workspace.
    from processor_discover.core.patch_workspace import apply_pinned_patch
    from processor_ci_configuration_contracts import load_repair_proposal

    proposal = load_repair_proposal(json.loads((root.parent / "proposal.json").read_text()))

    applied = apply_pinned_patch(
        root,
        "git:" + report["source_revision"],
        proposal.action["diff"],
        set(proposal.action["allowed_paths"]),
        Path(scratch),
        max_patch_bytes=262144,
        max_source_bytes=64 * 1024 * 1024,
        max_source_files=10000,
        max_changed_files=32,
    )
    assert applied.blocked_reason is None
    assert applied.workspace is not None
    # The new file should exist in the scratch workspace.
    assert (applied.workspace / "rtl/defs.svh").exists()
    assert "`define VALUE 1'b1" in (applied.workspace / "rtl/defs.svh").read_text()


# ---------------------------------------------------------------------------
# (b) Parent lint gate still fails: weak check is insufficient
# ---------------------------------------------------------------------------


def test_weak_check_passes_but_parent_lint_gate_fails(tmp_path):
    """A fake-agent patch passes the weak check (valid diff, clean apply) but the exact required parent lint gate still fails."""
    root, report_path, report, scratch = _make_case(tmp_path)

    # The fake-agent proposes a patch that defines VALUE but with an invalid
    # SystemVerilog value — the weak check (diff syntax + apply) passes,
    # but Verilator lint rejects it.
    proposal_path = _make_proposal(root, report, "`define VALUE missing_symbol")

    # Verify the weak check passes: diff is valid and patch applies cleanly.
    from processor_discover.core.patch_workspace import apply_pinned_patch
    from processor_ci_configuration_contracts import load_repair_proposal

    proposal = load_repair_proposal(json.loads((root.parent / "proposal.json").read_text()))

    weak_scratch = tmp_path / "weak_scratch"
    weak_scratch.mkdir()
    applied = apply_pinned_patch(
        root,
        "git:" + report["source_revision"],
        proposal.action["diff"],
        set(proposal.action["allowed_paths"]),
        weak_scratch,
        max_patch_bytes=262144,
        max_source_bytes=64 * 1024 * 1024,
        max_source_files=10000,
        max_changed_files=32,
    )
    assert applied.blocked_reason is None
    assert applied.workspace is not None

    # Now run the exact required parent lint gate.
    result = _run_revalidation((root, report_path, report, scratch), proposal_path, "weak_gate.json")

    # Phase 6D revalidation records rejection — the lint gate failed.
    assert result["repair_result"]["outcome"] == "rejected"
    assert result["usable_config"] is None
    assert result["invocation"]["outcome"] == "failure"

    # The scratch workspace is cleaned up (revalidate_patch removes it).
    assert not list(scratch.iterdir())


# ---------------------------------------------------------------------------
# (c) Phase 6D revalidation: bad fix remains rejected with no usable config
# ---------------------------------------------------------------------------


def test_phase6d_revalidation_records_rejection_no_usable_config(tmp_path):
    """Phase 6D revalidation records rejection and no usable config for a bad fix."""
    root, report_path, report, scratch = _make_case(tmp_path)

    # A patch that introduces an invalid symbol — Verilator lint will fail.
    proposal = _make_proposal(root, report, "`define VALUE broken_value_xyz")

    result = _run_revalidation((root, report_path, report, scratch), proposal, "rejection.json")

    # The revalidation report must contain:
    assert result["repair_result"]["outcome"] == "rejected"
    assert result["usable_config"] is None
    assert result["invocation"]["outcome"] == "failure"

    # The report kind identifies this as a Phase 6D revalidation.
    assert result["kind"] == "phase6-patch-revalidation"

    # The parent report ID is preserved.
    assert result["stable_identity"]["parent_report_id"] == report["report_id"]
    assert result["stable_identity"]["parent_candidate_id"] == "failed-top"


# ---------------------------------------------------------------------------
# (d) Phase 6E policy: rejection propagates — no auto-publish, no review
# ---------------------------------------------------------------------------


def test_phase6e_policy_blocks_rejected_patch():
    """Phase 6E publication policy blocks a rejected patch — no auto-publish, no review."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence={
            "matching_parent_deterministic_gate": False,  # lint gate failed
        },
        validation_level="none",  # no valid gate
        validation_failed=True,  # revalidation rejected
    )

    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="validation failed or blocked",
    )


def test_phase6e_policy_syntax_gate_cannot_publish():
    """A syntax-level gate alone cannot publish a build-only patch."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence={
            "matching_parent_deterministic_gate": False,  # no deterministic gate
        },
        validation_level="syntax",  # weak gate only
        validation_failed=False,
    )

    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


def test_phase6e_policy_build_only_no_gate_blocked():
    """A build-only patch without a matching parent deterministic gate is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence={
            "matching_parent_deterministic_gate": False,
        },
        validation_level="deterministic",
        validation_failed=False,
    )

    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


# ---------------------------------------------------------------------------
# (e) Unavailable required gate is blocked rather than passed
# ---------------------------------------------------------------------------


def test_unavailable_verilator_gate_blocks_revalidation(tmp_path):
    """When Verilator is unavailable, revalidation is blocked — not silently passed."""
    root, report_path, report, scratch = _make_case(tmp_path)
    _make_proposal(root, report, "`define VALUE 1'b1")

    # Patch the report to claim an unavailable Verilator version.
    report["tool_versions"]["verilator"] = "unavailable"
    report_path.write_text(json.dumps(report))

    with pytest.raises(RevalidationBlocked, match="parent Verilator version unavailable"):
        _run_revalidation((root, report_path, report, scratch), Path(root.parent / "proposal.json"), "blocked.json")

    # Scratch is clean.
    assert not list(scratch.iterdir())


def test_unavailable_gate_policy_blocked():
    """Phase 6E policy blocks when the required parent gate is unavailable."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence={
            "matching_parent_deterministic_gate": False,  # gate unavailable
        },
        validation_level="none",
        validation_failed=True,  # blocked counts as failed
    )

    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="validation failed or blocked",
    )


# ---------------------------------------------------------------------------
# (f) Source integrity: stale source blocks revalidation
# ---------------------------------------------------------------------------


def test_stale_source_blocks_revalidation(tmp_path):
    """If the pinned source is modified, revalidation is blocked before the gate runs."""
    root, report_path, report, scratch = _make_case(tmp_path)
    _make_proposal(root, report, "`define VALUE 1'b1")

    # Capture original content before modification.
    original_content = (root / "rtl/top.sv").read_bytes()
    # Tamper with the pinned source.
    (root / "rtl/top.sv").write_text("module changed; endmodule\n")

    # The revalidation should raise RevalidationBlocked (or RepairInputError,
    # which is a ValueError subclass) because the source revision changed
    # or the repo is dirty.
    with pytest.raises((RevalidationBlocked, ValueError)):
        _run_revalidation((root, report_path, report, scratch), Path(root.parent / "proposal.json"), "stale.json")

    # The revalidation does not modify the original source — it remains
    # tampered (the source itself was never restored).
    assert (root / "rtl/top.sv").read_bytes() != original_content


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_decision(
    decision: PublicationDecision,
    *,
    automatic_publish: bool,
    requires_review: bool,
    reason_contains: str,
) -> None:
    """Assert key decision fields and that *reason_contains* is in reason."""
    assert decision.automatic_publish is automatic_publish
    assert decision.requires_review is requires_review
    assert reason_contains in decision.reason
