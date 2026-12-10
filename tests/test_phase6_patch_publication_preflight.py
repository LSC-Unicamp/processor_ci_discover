"""Focused tests for Phase 6E patch-publication preflight.

Covers:
  - build-only policy handoff with synthetic evidence
  - real lint replay of a tie-off blocked without review
  - failed validation, stale or tampered evidence, and bounded input reads
"""

import hashlib
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_ci_configuration_contracts import (
    compute_input_digest,
    load_repair_proposal,
    make_repair_proposal,
    make_repair_result,
)
from processor_discover.core.patch_workspace import source_tree_digest
from processor_discover.core.phase6_patch_candidate import publish_patch_candidate
from processor_discover.core.phase6_patch_publication_preflight import (
    PreflightBlocked,
    PreflightDecisionError,
    PreflightResult,
    run_preflight,
)
from processor_discover.core.phase6_revalidation import revalidate_patch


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
        "module top;\nwire x;\nassign x = missing_signal;\nendmodule\n"
    )
    (root / "rtl/unused.sv").write_text("module unused; endmodule\n")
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
    assert parent.returncode != 0 and "missing_signal" in parent.stderr

    source_digests = {
        "rtl/top.sv": hashlib.sha256((root / "rtl/top.sv").read_bytes()).hexdigest(),
        "rtl/unused.sv": hashlib.sha256((root / "rtl/unused.sv").read_bytes()).hexdigest(),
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


def _make_proposal(case, diff_path: str, diff_body="NEW_RULE:", *, config_digest=None, diff=None):
    """Create a RepairProposal from the case fixture."""
    root, _, report, _ = case
    proposal = make_repair_proposal(
        report_id=report["report_id"],
        candidate_id="failed-top",
        source_revision=report["source_revision"],
        source_input_digest=compute_input_digest(
            report["provenance"]["source_digests"]
        ),
        config_digest=config_digest,
        gate_stage="verilator_lint",
        action={
            "type": "patch",
            "diff": diff if diff is not None else _make_diff(diff_path, [diff_body]),
            "allowed_paths": [diff_path],
        },
    )
    path = root.parent / "proposal.json"
    path.write_text(json.dumps(proposal.raw))
    return path


def _write_revalidation(case, report, proposal_path, outcome: str, name: str):
    """Write a revalidation report matching the case structure.

    *outcome* is "validated" or "rejected".
    """
    root, _, _, scratch = case
    proposal = load_repair_proposal(json.loads(proposal_path.read_text()))

    parent_invocation_id = report["candidates"][0]["invocations"][0]["invocation_id"]
    before_map = {"Makefile": "a" * 64}
    after_map = {"Makefile": "b" * 64}
    stable = {
        "parent_report_id": report["report_id"],
        "parent_candidate_id": "failed-top",
        "proposal_digest": proposal.proposal_digest,
        "source_revision": report["source_revision"],
        "config_digest": proposal.input_digests.get("config"),
        "argv": report["candidates"][0]["invocations"][0]["argv"],
        "before_tree_digest": source_tree_digest(before_map),
        "after_tree_digest": source_tree_digest(after_map),
        "outcome": "success" if outcome == "validated" else "failure",
        "exit_code": 0 if outcome == "validated" else 1,
    }

    revalidation = {
        "kind": "phase6-patch-revalidation",
        "schema_version": "1.0.0",
        "stable_identity": stable,
        "repair_result": make_repair_result(
            proposal, outcome=outcome, risk_class="unknown",
            validation_level="deterministic" if outcome == "validated" else "none",
        ).raw,
        "usable_config": None,
        "touched_paths": ["Makefile"],
        "before_sha256": before_map,
        "after_sha256": after_map,
        "parent_invocation_id": parent_invocation_id,
        "invocation": {
            "outcome": stable["outcome"],
            "exit_code": stable["exit_code"],
            "command": "verilator",
            "argv": stable["argv"],
            "raw_log": "",
        },
        "raw_diagnostic": "",
    }

    _refresh_revalidation_ids(revalidation)
    out_path = root.parent / name
    out_path.write_text(json.dumps(revalidation, indent=2, sort_keys=True))
    return out_path


def _refresh_revalidation_ids(revalidation):
    stable = revalidation["stable_identity"]
    identity = hashlib.sha256(
        json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    revalidation["report_id"] = identity
    revalidation["stable_invocation_id"] = hashlib.sha256(
        (identity + ":verilator:1").encode()
    ).hexdigest()
    revalidation["repair_result"]["new_report_id"] = identity


# ---------------------------------------------------------------------------
# (a) eligible build-only deterministic pass
# ---------------------------------------------------------------------------


def test_synthetic_build_only_evidence_reaches_policy(case):
    """Exercise the build-only policy handoff with synthetic report fields."""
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


def test_real_revalidation_blocks_tieoff_without_review(case):
    root, report_path, report, scratch = case
    config_digest = hashlib.sha256(b"parent config").hexdigest()
    report["core_input_digest"] = config_digest
    report_path.write_text(json.dumps(report))
    diff = (
        "diff --git a/rtl/top.sv b/rtl/top.sv\n"
        "--- a/rtl/top.sv\n+++ b/rtl/top.sv\n"
        "@@ -1,4 +1,4 @@\n"
        " module top;\n wire x;\n"
        "-assign x = missing_signal;\n+assign x = 1'b0;\n"
        " endmodule\n"
    )
    proposal_path = _make_proposal(case, "rtl/top.sv", config_digest=config_digest, diff=diff)
    revalidation_path = root.parent / "tieoff.json"
    saved = revalidate_patch(
        report_path=report_path, proposal_path=proposal_path, source_root=root,
        scratch_root=scratch, output_path=revalidation_path, timeout=15,
    )
    assert saved["repair_result"]["outcome"] == "validated"
    assert saved["invocation"]["exit_code"] == 0
    assert saved["usable_config"] is None
    assert saved["touched_paths"] == ["rtl/top.sv"]
    assert set(saved["before_sha256"]) == set(saved["after_sha256"]) == {"rtl/top.sv"}
    assert saved["stable_identity"]["before_tree_digest"] == source_tree_digest(saved["before_sha256"])
    assert saved["stable_identity"]["after_tree_digest"] == source_tree_digest(saved["after_sha256"])

    with pytest.raises(PreflightDecisionError, match="behavior patch blocked: missing reviewer approval"):
        run_preflight(
            report_path=report_path,
            proposal_path=proposal_path,
            revalidation_path=revalidation_path,
        )

    output_dir = root.parent / "tieoff-candidates"
    output_dir.mkdir()
    publication = publish_patch_candidate(
        report_path=report_path,
        proposal_path=proposal_path,
        revalidation_path=revalidation_path,
        source_root=root,
        output_dir=output_dir,
    )
    assert not publication.published
    assert "behavior patch blocked: missing reviewer approval" in publication.reason
    assert list(output_dir.iterdir()) == []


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


@pytest.mark.parametrize("source_digests", [None, {"rtl/top.sv": "3" * 64}])
def test_parent_source_map_must_match_proposal(case, source_digests):
    _, report_path, report, _ = case
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:")
    revalidation_path = _write_revalidation(case, report, proposal_path, "validated", "revalidated.json")
    report["provenance"]["source_digests"] = source_digests
    report_path.write_text(json.dumps(report))

    with pytest.raises(PreflightBlocked, match="parent source digests missing|source input digest mismatch"):
        run_preflight(
            report_path=report_path, proposal_path=proposal_path, revalidation_path=revalidation_path,
        )


@pytest.mark.parametrize(
    ("parent_config", "proposal_config"),
    [(None, "a" * 64), ("a" * 64, None), ("a" * 64, "b" * 64)],
)
def test_config_pin_must_match_parent_including_absence(case, parent_config, proposal_config):
    _, report_path, report, _ = case
    report["core_input_digest"] = parent_config
    report_path.write_text(json.dumps(report))
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:", config_digest=proposal_config)
    revalidation_path = _write_revalidation(case, report, proposal_path, "validated", "revalidated.json")

    with pytest.raises(PreflightBlocked, match="config digest pin mismatch"):
        run_preflight(
            report_path=report_path, proposal_path=proposal_path, revalidation_path=revalidation_path,
        )


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        ("argv", ["verilator", "--lint-only", "rtl/top.sv"], "argv does not match parent invocation"),
        ("config_digest", "c" * 64, "config_digest mismatch"),
        ("config_digest", None, "config_digest mismatch"),
        ("before_tree_digest", None, "before tree digest mismatch"),
        ("after_tree_digest", None, "after tree digest mismatch"),
        ("before_tree_digest", "", "before tree digest mismatch"),
        ("after_tree_digest", "", "after tree digest mismatch"),
    ],
)
def test_rehashed_stable_identity_must_match_evidence(case, field, replacement, message):
    _, report_path, report, _ = case
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:")
    revalidation_path = _write_revalidation(case, report, proposal_path, "validated", "revalidated.json")
    saved = json.loads(revalidation_path.read_text())
    if replacement is None:
        del saved["stable_identity"][field]
    else:
        saved["stable_identity"][field] = replacement
    if field == "argv":
        saved["invocation"]["argv"] = replacement
    _refresh_revalidation_ids(saved)
    revalidation_path.write_text(json.dumps(saved))

    with pytest.raises(PreflightBlocked, match=message):
        run_preflight(
            report_path=report_path, proposal_path=proposal_path, revalidation_path=revalidation_path,
        )


@pytest.mark.parametrize(
    ("outcome", "field", "replacement"),
    [
        ("validated", "outcome", "rejected"),
        ("rejected", "outcome", "validated"),
        ("validated", "new_report_id", None),
        ("validated", "new_report_id", "c" * 64),
        ("validated", "validation_level", "full"),
        ("validated", "validation_level", "syntax"),
        ("rejected", "validation_level", "deterministic"),
    ],
)
def test_repair_result_must_match_saved_invocation(case, outcome, field, replacement):
    _, report_path, report, _ = case
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:")
    revalidation_path = _write_revalidation(case, report, proposal_path, outcome, "revalidated.json")
    saved = json.loads(revalidation_path.read_text())
    if replacement is None:
        del saved["repair_result"][field]
    else:
        saved["repair_result"][field] = replacement
    revalidation_path.write_text(json.dumps(saved))

    with pytest.raises(PreflightBlocked, match=f"repair_result {field}"):
        run_preflight(
            report_path=report_path, proposal_path=proposal_path, revalidation_path=revalidation_path,
        )


@pytest.mark.parametrize(
    ("field", "replacement", "message"),
    [
        ("argv", ["verilator", "--lint-only", "rtl/other.sv"], "does not match replay command"),
        ("exit_code", 1, "outcome and exit_code are inconsistent"),
        ("exit_code", False, "exit_code is invalid"),
    ],
)
def test_saved_invocation_must_record_the_successful_replay(case, field, replacement, message):
    _, report_path, report, _ = case
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:")
    revalidation_path = _write_revalidation(case, report, proposal_path, "validated", "revalidated.json")
    saved = json.loads(revalidation_path.read_text())
    saved["invocation"][field] = replacement
    if field == "exit_code":
        saved["stable_identity"][field] = replacement
        _refresh_revalidation_ids(saved)
    revalidation_path.write_text(json.dumps(saved))

    with pytest.raises(PreflightBlocked, match=message):
        run_preflight(
            report_path=report_path, proposal_path=proposal_path, revalidation_path=revalidation_path,
        )


@pytest.mark.parametrize(
    ("input_key", "label", "limit"),
    [
        ("report_path", "parent report", 4 * 1024 * 1024),
        ("proposal_path", "proposal", 512 * 1024),
        ("revalidation_path", "revalidation report", 4 * 1024 * 1024),
    ],
)
def test_evidence_read_is_bounded_before_parsing(case, monkeypatch, input_key, label, limit):
    _, report_path, report, _ = case
    proposal_path = _make_proposal(case, "Makefile", "NEW_RULE:")
    paths = dict(
        report_path=report_path, proposal_path=proposal_path,
        revalidation_path=_write_revalidation(case, report, proposal_path, "validated", "revalidated.json"),
    )
    oversized = paths[input_key]
    original_open = Path.open
    limits = []

    class OversizedStream(io.BytesIO):
        def read(self, size=-1):
            limits.append(size)
            assert size == limit + 1
            return b" " * size

    def open_path(path, *args, **kwargs):
        if path == oversized:
            return OversizedStream()
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    with pytest.raises(PreflightBlocked, match=f"{label} exceeds size limit"):
        run_preflight(**paths)
    assert limits == [limit + 1]
