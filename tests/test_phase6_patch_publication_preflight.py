"""Focused tests for Phase 6E patch-publication preflight.

Covers:
  - eligible build-only deterministic pass
  - reset/tie-off lint-only rejection
  - failed validation (rejected revalidation)
  - stale/tampered pin
"""

import hashlib
import json
import shutil
import subprocess

import pytest

from processor_ci_configuration_contracts import (
    compute_input_digest,
    make_repair_proposal,
)
from processor_discover.core.patch_workspace import source_tree_digest
from processor_discover.core.phase6_patch_publication_preflight import (
    PreflightBlocked,
    PreflightDecisionError,
    PreflightResult,
    run_preflight,
)


pytestmark = pytest.mark.skipif(
    shutil.which("verilator") is None, reason="Verilator unavailable"
)


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True,
        capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def case(tmp_path):
    """Create a minimal Verilator-failing RTL project with a valid report."""
    root = tmp_path / "core"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl/top.sv").write_text(
        '`include "defs.svh"\nmodule top; wire x = `VALUE; endmodule\n'
    )
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(
        root, "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "commit", "-qm", "pin",
    )
    revision = _git(root, "rev-parse", "HEAD")
    argv = [
        "verilator", "--lint-only", "--no-timing", "-Wno-fatal",
        "--top-module", "top", "-Irtl", "rtl/top.sv",
    ]
    parent = subprocess.run(argv, cwd=root, capture_output=True, text=True)
    assert parent.returncode != 0 and "defs.svh" in parent.stderr

    source_digests = {
        "rtl/top.sv": hashlib.sha256((root / "rtl/top.sv").read_bytes()).hexdigest(),
    }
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
                ["verilator", "--version"], capture_output=True,
                text=True, check=True,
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
                        "exit_code": parent.returncode,
                        "raw_log": parent.stderr,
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


def _make_diff(path: str, added: list[str]) -> str:
    """Build a minimal unified diff for *path*."""
    lines = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}"]
    lines.append(f"@@ -0,0 +1 @@")
    for line in added:
        lines.append(f"+{line}")
    return "\n".join(lines) + "\n"


def _make_proposal(case, diff_path: str, diff_body: str):
    """Create a RepairProposal from the case fixture."""
    root, _, report, _ = case
    diff = _make_diff(diff_path, [diff_body])
    proposal = make_repair_proposal(
        report_id=report["report_id"],
        candidate_id="failed-top",
        source_revision=report["source_revision"],
        source_input_digest=compute_input_digest(
            report["provenance"]["source_digests"]
        ),
        gate_stage="verilator_lint",
        action={"type": "patch", "diff": diff, "allowed_paths": [diff_path]},
    )
    path = root.parent / "proposal.json"
    path.write_text(json.dumps(proposal.raw))
    return path


def _write_revalidation(case, report, proposal_path, outcome: str, name: str):
    """Write a revalidation report matching the case structure.

    *outcome* is "validated" or "rejected".
    """
    root, _, _, scratch = case
    proposal_raw = json.loads(proposal_path.read_text())
    proposal_digest = hashlib.sha256(
        json.dumps(proposal_raw, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    parent_invocation_id = report["candidates"][0]["invocations"][0]["invocation_id"]
    before_map = {"Makefile": "a" * 64}
    after_map = {"Makefile": "b" * 64}
    stable = {
        "parent_report_id": report["report_id"],
        "parent_candidate_id": "failed-top",
        "proposal_digest": proposal_digest,
        "source_revision": report["source_revision"],
        "config_digest": None,
        "argv": report["candidates"][0]["invocations"][0]["argv"],
        "before_tree_digest": source_tree_digest(before_map),
        "after_tree_digest": source_tree_digest(after_map),
        "outcome": "success" if outcome == "validated" else "failure",
        "exit_code": 0 if outcome == "validated" else 1,
    }

    identity = hashlib.sha256(
        json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    stable_invocation_id = hashlib.sha256(
        (identity + ":verilator:1").encode()
    ).hexdigest()

    rr = {
        "kind": "repair-result",
        "schema_version": "1.0.0",
        "proposal_digest": proposal_digest,
        "report_id": report["report_id"],
        "candidate_id": "failed-top",
        "outcome": outcome,
        "risk_class": "build-only",
        "validation_level": "deterministic" if outcome == "validated" else "none",
    }

    revalidation = {
        "kind": "phase6-patch-revalidation",
        "schema_version": "1.0.0",
        "report_id": identity,
        "stable_identity": stable,
        "repair_result": rr,
        "usable_config": None,
        "touched_paths": ["Makefile"],
        "before_sha256": {"Makefile": "a" * 64},
        "after_sha256": {"Makefile": "b" * 64},
        "parent_invocation_id": parent_invocation_id,
        "stable_invocation_id": stable_invocation_id,
        "invocation": {
            "outcome": stable["outcome"],
            "exit_code": stable["exit_code"],
            "command": "verilator",
            "raw_log": "",
        },
        "raw_diagnostic": "",
    }

    out_path = root.parent / name
    out_path.write_text(json.dumps(revalidation, indent=2, sort_keys=True))
    return out_path


# ---------------------------------------------------------------------------
# (a) eligible build-only deterministic pass
# ---------------------------------------------------------------------------


def test_build_only_deterministic_pass(case):
    """A build-only patch with a validated revalidation passes preflight."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    # Write a validated revalidation report (outcome=validated, deterministic)
    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    result = run_preflight(
        report_path=case[1],
        proposal_path=proposal_path,
        revalidation_path=revalidation_path,
    )

    assert isinstance(result, PreflightResult)
    assert result.automatic_publish is True
    assert result.requires_review is False
    assert result.risk_class == "build-only"
    assert result.candidate_validation_level == "deterministic"
    assert "build-only" in result.policy_reason


# ---------------------------------------------------------------------------
# (b) reset/tie-off lint-only rejection
# ---------------------------------------------------------------------------


def test_reset_tieoff_lint_only_rejection(case):
    """A reset/tie-off source patch blocked by lint-only (syntax) gate."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    # Write a revalidation report with syntax-level validation (not deterministic)
    # and build-only risk — this should be blocked because syntax gate
    # cannot satisfy deterministic parent gate.
    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated_syntax.json"
    )

    # Modify the revalidation to use syntax-level validation
    rr = json.loads(revalidation_path.read_text())
    rr["repair_result"]["validation_level"] = "syntax"
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightDecisionError, match="build-only patch without matching parent deterministic gate"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


# ---------------------------------------------------------------------------
# (c) failed validation (rejected revalidation)
# ---------------------------------------------------------------------------


def test_failed_validation_rejection(case):
    """A rejected revalidation (validation_failed=True) never publishes."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    # Write a rejected revalidation report
    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "rejected", "rejected.json"
    )

    with pytest.raises(PreflightDecisionError, match="validation failed or blocked"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


# ---------------------------------------------------------------------------
# (d) stale/tampered pin
# ---------------------------------------------------------------------------


def test_stale_report_id(case):
    """A revalidation with a mismatched parent_report_id is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: change the stable_identity parent_report_id
    rr = json.loads(revalidation_path.read_text())
    rr["stable_identity"]["parent_report_id"] = hashlib.sha256(b"tampered").hexdigest()
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="parent_report_id mismatch"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_stale_source_revision(case):
    """A revalidation with a mismatched source_revision is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: change the stable_identity source_revision
    rr = json.loads(revalidation_path.read_text())
    rr["stable_identity"]["source_revision"] = "0" * 64
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="source_revision mismatch"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_tampered_proposal_digest(case):
    """A revalidation with a mismatched proposal_digest is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: change the stable_identity proposal_digest
    rr = json.loads(revalidation_path.read_text())
    rr["stable_identity"]["proposal_digest"] = "f" * 64
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="proposal_digest mismatch"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_tampered_invocation_outcome(case):
    """A revalidation with mismatched invocation outcome is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: swap the invocation outcome
    rr = json.loads(revalidation_path.read_text())
    rr["invocation"]["outcome"] = "failure"
    rr["invocation"]["exit_code"] = 1
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="invocation outcome does not match"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_tampered_before_digests(case):
    """A revalidation with mismatched before digests is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: change before_sha256
    rr = json.loads(revalidation_path.read_text())
    rr["before_sha256"]["Makefile"] = "c" * 64
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="before tree digest mismatch"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_tampered_after_digests(case):
    """A revalidation with mismatched after digests is rejected."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    # Tamper: change after_sha256
    rr = json.loads(revalidation_path.read_text())
    rr["after_sha256"]["Makefile"] = "d" * 64
    revalidation_path.write_text(json.dumps(rr))

    with pytest.raises(PreflightBlocked, match="after tree digest mismatch"):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_missing_revalidation_report(case):
    """A missing revalidation file raises PreflightBlocked."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    with pytest.raises(PreflightBlocked):
        run_preflight(
            report_path=case[1],
            proposal_path=proposal_path,
            revalidation_path=case[0].parent / "nonexistent.json",
        )


def test_missing_parent_report(case):
    """A missing parent report raises PreflightBlocked."""
    diff_path = "Makefile"
    diff_body = "NEW_RULE:"
    proposal_path = _make_proposal(case, diff_path, diff_body)

    revalidation_path = _write_revalidation(
        case, case[2], proposal_path, "validated", "revalidated.json"
    )

    with pytest.raises(PreflightBlocked):
        run_preflight(
            report_path=case[0].parent / "nonexistent_report.json",
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )


def test_missing_proposal(case):
    """A missing proposal raises PreflightBlocked."""
    with pytest.raises(PreflightBlocked):
        run_preflight(
            report_path=case[1],
            proposal_path=case[0].parent / "nonexistent_proposal.json",
            revalidation_path=case[0].parent / "nonexistent.json",
        )
