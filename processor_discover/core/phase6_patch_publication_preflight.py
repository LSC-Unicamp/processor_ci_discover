"""Phase 6E — Pure patch-publication preflight.

This module implements a deterministic preflight gate that verifies a saved
Phase 6D revalidation report against its parent Discover failed report and
the RepairProposal, then delegates to the accepted risk classifier and
publication-policy function.

No patch application, command execution, config write, reviewer approval,
CLI/MCP wiring, or checklist edits.  Fail closed on missing/mismatched
evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from processor_ci_configuration_contracts import (
    load_repair_proposal,
)

from .phase6_patch_risk import (
    PatchRiskError,
    PatchRiskResult,
    classify_patch_risk,
)
from .phase6_publication_policy import (
    PublicationDecision,
    evaluate_publication_policy,
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PreflightBlocked(ValueError):
    """Preflight evidence is missing, stale, or tampered."""


class PreflightDecisionError(ValueError):
    """Publication policy rejected the candidate."""


@dataclass(frozen=True, slots=True)
class PreflightResult:
    """Immutable preflight outcome.

    Attributes
    ----------
    proposal_digest : str
        SHA-256 of the canonical proposal bytes.
    risk_class : str
        One of ``build-only``, ``interface``, ``behavior``, ``unknown``.
    risk_reason : str
        Human-readable risk explanation.
    automatic_publish : bool
        Whether the candidate may be published automatically.
    requires_review : bool
        Whether human review is required before publication.
    policy_reason : str
        Human-readable policy explanation.
    candidate_validation_level : str
        The validation level attributed to the candidate.
    """

    proposal_digest: str
    risk_class: str
    risk_reason: str
    automatic_publish: bool
    requires_review: bool
    policy_reason: str
    candidate_validation_level: str


# ---------------------------------------------------------------------------
# Internal helpers — evidence extraction and validation
# ---------------------------------------------------------------------------


def _sha256_hex(value: str) -> str:
    """Return a lowercase 64-hex SHA-256 digest."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _validate_sha256(value: str, label: str) -> None:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise PreflightBlocked(f"{label} is not a valid SHA-256 hex digest")


def _validate_parent_report(report: dict) -> dict:
    """Validate the parent Discover failed report structure."""
    if not isinstance(report, dict):
        raise PreflightBlocked("parent report is not a mapping")

    report_id = report.get("report_id")
    _validate_sha256(report_id, "report_id")

    if report.get("final_status") not in ("no_success", "blocked"):
        raise PreflightBlocked("parent report is not a failed report")

    if not isinstance(report.get("report_schema_version"), str):
        raise PreflightBlocked("parent report schema version missing")

    if not isinstance(report.get("candidates"), list) or not report["candidates"]:
        raise PreflightBlocked("parent report has no candidates")

    return report


def _validate_parent_candidate(report: dict, proposal) -> dict:
    """Find and validate the candidate referenced by the proposal."""
    candidates = [
        c for c in report.get("candidates", [])
        if isinstance(c, dict) and c.get("candidate_id") == proposal.candidate_id
    ]
    if len(candidates) != 1:
        raise PreflightBlocked("candidate not found or ambiguous")
    candidate = candidates[0]

    if candidate.get("status") != "failure":
        raise PreflightBlocked("parent candidate is not failed")

    invocations = candidate.get("invocations")
    if not isinstance(invocations, list) or len(invocations) != 1:
        raise PreflightBlocked("parent needs exactly one recorded invocation")

    invocation = invocations[0]
    if (not isinstance(invocation, dict)
            or invocation.get("command") != "verilator"
            or invocation.get("outcome") != "failure"):
        raise PreflightBlocked("parent invocation is not a failed Verilator gate")

    return candidate


def _validate_revalidation_report(report: dict, proposal) -> dict:
    """Validate the saved Phase 6D revalidation report structure."""
    if not isinstance(report, dict):
        raise PreflightBlocked("revalidation report is not a mapping")

    if report.get("kind") != "phase6-patch-revalidation":
        raise PreflightBlocked("revalidation report has wrong kind")

    if report.get("schema_version") != "1.0.0":
        raise PreflightBlocked("revalidation report schema version mismatch")

    report_id = report.get("report_id")
    _validate_sha256(report_id, "revalidation report_id")

    stable = report.get("stable_identity")
    if not isinstance(stable, dict):
        raise PreflightBlocked("revalidation stable_identity missing")

    # Verify stable identity fields match proposal
    if stable.get("proposal_digest") != proposal.proposal_digest:
        raise PreflightBlocked("stable identity proposal_digest mismatch")
    if stable.get("parent_report_id") != proposal.report_id:
        raise PreflightBlocked("stable identity parent_report_id mismatch")
    if stable.get("parent_candidate_id") != proposal.candidate_id:
        raise PreflightBlocked("stable identity parent_candidate_id mismatch")
    if stable.get("source_revision") != proposal.source_revision:
        raise PreflightBlocked("stable identity source_revision mismatch")

    # Verify stable identity digest matches report_id
    expected_id = hashlib.sha256(
        json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if report_id != expected_id:
        raise PreflightBlocked("stable identity digest does not match report_id")

    # Verify stable_invocation_id
    expected_invocation_id = hashlib.sha256(
        (report_id + ":verilator:1").encode()
    ).hexdigest()
    if report.get("stable_invocation_id") != expected_invocation_id:
        raise PreflightBlocked("stable_invocation_id mismatch")

    return report


def _validate_touched_digests(report: dict, proposal) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Extract and validate touched paths and before/after SHA-256 maps."""
    touched = report.get("touched_paths")
    if not isinstance(touched, list) or not touched:
        raise PreflightBlocked("touched_paths missing or empty")

    before = report.get("before_sha256")
    after = report.get("after_sha256")

    if not isinstance(before, dict) or not isinstance(after, dict):
        raise PreflightBlocked("before_sha256/after_sha256 missing")

    touched_set = set(touched)
    before_keys = set(before.keys())
    after_keys = set(after.keys())

    if before_keys != touched_set or after_keys != touched_set:
        raise PreflightBlocked("touched_paths key mismatch with SHA-256 maps")

    for path in touched:
        if not isinstance(before.get(path), str) or not _SHA256_RE.fullmatch(before[path]):
            raise PreflightBlocked(f"before_sha256[{path}] is invalid")
        if not isinstance(after.get(path), str) or not _SHA256_RE.fullmatch(after[path]):
            raise PreflightBlocked(f"after_sha256[{path}] is invalid")
        if before[path] == after[path]:
            raise PreflightBlocked(f"path {path} has identical before/after digests")

    return touched, before, after


def _validate_invocation_outcome(report: dict, proposal) -> tuple[str, int]:
    """Validate the invocation outcome matches the stable identity."""
    invocation = report.get("invocation")
    if not isinstance(invocation, dict):
        raise PreflightBlocked("invocation missing")

    stable = report.get("stable_identity", {})
    expected_outcome = stable.get("outcome")
    expected_exit_code = stable.get("exit_code")

    if invocation.get("outcome") != expected_outcome:
        raise PreflightBlocked("invocation outcome does not match stable identity")
    if invocation.get("exit_code") != expected_exit_code:
        raise PreflightBlocked("invocation exit_code does not match stable identity")

    return invocation["outcome"], invocation["exit_code"]


def _validate_repair_result(report: dict, proposal) -> dict:
    """Validate the repair_result embedded in the revalidation report."""
    rr = report.get("repair_result")
    if not isinstance(rr, dict):
        raise PreflightBlocked("repair_result missing")

    if rr.get("kind") != "repair-result":
        raise PreflightBlocked("repair_result kind mismatch")
    if rr.get("schema_version") != "1.0.0":
        raise PreflightBlocked("repair_result schema version mismatch")
    if rr.get("proposal_digest") != proposal.proposal_digest:
        raise PreflightBlocked("repair_result proposal_digest mismatch")
    if rr.get("report_id") != proposal.report_id:
        raise PreflightBlocked("repair_result report_id mismatch")
    if rr.get("candidate_id") != proposal.candidate_id:
        raise PreflightBlocked("repair_result candidate_id mismatch")

    return rr


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def run_preflight(
    *,
    report_path: Path,
    proposal_path: Path,
    revalidation_path: Path,
) -> PreflightResult:
    """Run the Phase 6E patch-publication preflight gate.

    Parameters
    ----------
    report_path : Path
        Path to the saved parent Discover failed report JSON.
    proposal_path : Path
        Path to the saved RepairProposal JSON (raw, no proposal_digest member).
    revalidation_path : Path
        Path to the saved Phase 6D revalidation report JSON.

    Returns
    -------
    PreflightResult
        Immutable preflight outcome with risk classification and policy decision.

    Raises
    ------
    PreflightBlocked
        On missing, stale, or tampered evidence.
    PreflightDecisionError
        When the publication policy rejects the candidate.
    """
    # --- Load documents ---
    try:
        report_bytes = report_path.read_bytes()
    except OSError as exc:
        raise PreflightBlocked(f"cannot read parent report: {exc}") from exc
    if len(report_bytes) > 4 * 1024 * 1024:
        raise PreflightBlocked("parent report exceeds size limit")
    report = json.loads(report_bytes)

    try:
        proposal_bytes = proposal_path.read_bytes()
    except OSError as exc:
        raise PreflightBlocked(f"cannot read proposal: {exc}") from exc
    if len(proposal_bytes) > 512 * 1024:
        raise PreflightBlocked("proposal exceeds size limit")
    proposal_doc = json.loads(proposal_bytes)

    try:
        revalidation_bytes = revalidation_path.read_bytes()
    except OSError as exc:
        raise PreflightBlocked(f"cannot read revalidation report: {exc}") from exc
    if len(revalidation_bytes) > 4 * 1024 * 1024:
        raise PreflightBlocked("revalidation report exceeds size limit")
    revalidation = json.loads(revalidation_bytes)

    # --- Load and validate proposal (computed digest, no proposal_digest in raw) ---
    proposal = load_repair_proposal(proposal_doc)
    proposal_digest = proposal.proposal_digest  # computed from raw bytes

    # --- Validate parent report ---
    report = _validate_parent_report(report)

    # --- Validate parent candidate and invocation ---
    candidate = _validate_parent_candidate(report, proposal)

    # --- Validate revalidation report structure ---
    revalidation = _validate_revalidation_report(revalidation, proposal)

    # --- Validate touched paths and digests ---
    touched, before, after = _validate_touched_digests(revalidation, proposal)

    # --- Validate invocation outcome ---
    outcome, exit_code = _validate_invocation_outcome(revalidation, proposal)

    # --- Validate repair_result ---
    rr = _validate_repair_result(revalidation, proposal)

    # --- Verify proposal digest matches repair_result ---
    if rr.get("proposal_digest") != proposal_digest:
        raise PreflightBlocked("proposal digest does not match repair_result")

    # --- Verify parent report/candidate/revision/config pins ---
    if proposal.report_id != report["report_id"]:
        raise PreflightBlocked("proposal report_id does not match parent report")
    if proposal.candidate_id != candidate["candidate_id"]:
        raise PreflightBlocked("proposal candidate_id does not match parent candidate")
    if proposal.source_revision != report.get("source_revision"):
        raise PreflightBlocked("proposal source_revision does not match parent report")

    config_digest = proposal.input_digests.get("config")
    if config_digest is not None:
        if config_digest != report.get("core_input_digest"):
            raise PreflightBlocked("config digest pin mismatch")

    # --- Verify revalidation stable identity ---
    stable = revalidation["stable_identity"]
    if stable.get("proposal_digest") != proposal_digest:
        raise PreflightBlocked("stable identity proposal_digest mismatch")
    if stable.get("parent_report_id") != proposal.report_id:
        raise PreflightBlocked("stable identity parent_report_id mismatch")
    if stable.get("parent_candidate_id") != proposal.candidate_id:
        raise PreflightBlocked("stable identity parent_candidate_id mismatch")
    if stable.get("source_revision") != proposal.source_revision:
        raise PreflightBlocked("stable identity source_revision mismatch")

    # --- Verify proposal digest in stable identity ---
    if stable.get("proposal_digest") != proposal_digest:
        raise PreflightBlocked("stable identity proposal_digest mismatch")

    # --- Verify parent invocation matches ---
    parent_invocation_id = candidate["invocations"][0].get("invocation_id")
    if revalidation.get("parent_invocation_id") != parent_invocation_id:
        raise PreflightBlocked("revalidation parent_invocation_id mismatch")

    # --- Verify actual invocation outcome/exit_code ---
    if outcome != stable.get("outcome"):
        raise PreflightBlocked("actual invocation outcome mismatch")
    if exit_code != stable.get("exit_code"):
        raise PreflightBlocked("actual invocation exit_code mismatch")

    # --- Verify before/after digests match stable identity ---
    # stable_identity stores tree digests (single hex), not per-path maps.
    # The per-path before/after maps are at the top level of the report.
    stable_before_tree = stable.get("before_tree_digest")
    stable_after_tree = stable.get("after_tree_digest")
    if stable_before_tree:
        from .patch_workspace import source_tree_digest
        actual_before_tree = source_tree_digest(before)
        if actual_before_tree != stable_before_tree:
            raise PreflightBlocked("before tree digest mismatch")
    if stable_after_tree:
        from .patch_workspace import source_tree_digest
        actual_after_tree = source_tree_digest(after)
        if actual_after_tree != stable_after_tree:
            raise PreflightBlocked("after tree digest mismatch")

    # --- Delegate to risk classifier ---
    diff = proposal.action.get("diff", "")
    allowed_paths = set(proposal.action.get("allowed_paths", []))
    try:
        risk_result: PatchRiskResult = classify_patch_risk(
            proposal_diff=diff,
            allowed_paths=allowed_paths,
            trusted_report=revalidation,
        )
    except PatchRiskError as exc:
        raise PreflightBlocked(f"risk classification failed: {exc}") from exc

    # --- Delegate to publication policy ---
    validation_failed = outcome != "success" or exit_code != 0
    validation_level = rr.get("validation_level", "none")

    # Derive evidence flags from the revalidation report.
    # A deterministic/full validation implies a matching parent gate.
    evidence: dict[str, bool] = {}
    if validation_level in ("deterministic", "full"):
        evidence["matching_parent_deterministic_gate"] = True

    try:
        policy_decision: PublicationDecision = evaluate_publication_policy(
            action_type=proposal.action_type,
            risk_class=risk_result.risk_class,
            evidence=evidence,
            validation_level=validation_level,
            validation_failed=validation_failed,
        )
    except ValueError as exc:
        raise PreflightBlocked(f"publication policy evaluation failed: {exc}") from exc

    # --- Check if policy rejects (no auto-publish and no review) ---
    if not policy_decision.automatic_publish and not policy_decision.requires_review:
        raise PreflightDecisionError(policy_decision.reason)

    return PreflightResult(
        proposal_digest=proposal_digest,
        risk_class=risk_result.risk_class,
        risk_reason=risk_result.reason,
        automatic_publish=policy_decision.automatic_publish,
        requires_review=policy_decision.requires_review,
        policy_reason=policy_decision.reason,
        candidate_validation_level=policy_decision.candidate_validation_level,
    )


__all__ = [
    "PreflightBlocked",
    "PreflightDecisionError",
    "PreflightResult",
    "run_preflight",
]
