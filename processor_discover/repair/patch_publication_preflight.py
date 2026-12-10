"""Pure patch-publication preflight.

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

from processor_ci_configuration_contracts import (
    ContractError,
    RepairProposal,
    compute_input_digest,
    load_repair_proposal,
)

from processor_discover.repair.patch_workspace import source_tree_digest
from processor_discover.repair.patch_risk import (
    PatchRiskError,
    PatchRiskResult,
    classify_patch_risk,
)
from processor_discover.repair.publication_policy import (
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


def _read_json(path: Path, label: str, limit: int) -> dict:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError as exc:
        raise PreflightBlocked(f"cannot read {label}: {exc}") from exc
    if len(data) > limit:
        raise PreflightBlocked(f"{label} exceeds size limit")
    try:
        document = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise PreflightBlocked(f"invalid JSON in {label}") from exc
    if not isinstance(document, dict):
        raise PreflightBlocked(f"{label} is not a mapping")
    return document


def _validate_sha256(value: object, label: str) -> None:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise PreflightBlocked(f"{label} is not a valid SHA-256 hex digest")


def _validate_parent_report(report: dict, proposal: RepairProposal) -> None:
    """Validate the failed parent report and its proposal pins."""
    report_id = report.get("report_id")
    _validate_sha256(report_id, "report_id")

    if report.get("final_status") not in ("no_success", "blocked"):
        raise PreflightBlocked("parent report is not a failed report")

    if not isinstance(report.get("report_schema_version"), str):
        raise PreflightBlocked("parent report schema version missing")

    if not isinstance(report.get("candidates"), list) or not report["candidates"]:
        raise PreflightBlocked("parent report has no candidates")

    if proposal.report_id != report_id:
        raise PreflightBlocked("proposal report_id does not match parent report")
    if proposal.source_revision != report.get("source_revision"):
        raise PreflightBlocked("proposal source_revision does not match parent report")

    provenance = report.get("provenance")
    source_digests = provenance.get("source_digests") if isinstance(provenance, dict) else None
    if not isinstance(source_digests, dict) or not source_digests:
        raise PreflightBlocked("parent source digests missing")
    for path, digest in source_digests.items():
        if not path:
            raise PreflightBlocked("parent source digest path is empty")
        _validate_sha256(digest, "parent source digest")
    input_digests = proposal.input_digests
    try:
        source_input_digest = compute_input_digest(source_digests)
    except ContractError as exc:
        raise PreflightBlocked("invalid parent source digests") from exc
    if input_digests["source_input"] != source_input_digest:
        raise PreflightBlocked("source input digest mismatch")
    if input_digests.get("config") != report.get("core_input_digest"):
        raise PreflightBlocked("config digest pin mismatch")


def _parent_invocation(report: dict, proposal: RepairProposal) -> dict:
    """Find the exact failed Verilator invocation for the proposal candidate."""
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
    argv = invocation.get("argv")
    if (not isinstance(argv, list) or not argv or argv[0] != "verilator"
            or "--lint-only" not in argv
            or any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in argv)):
        raise PreflightBlocked("parent Verilator argv unavailable or incompatible")
    _validate_sha256(invocation.get("invocation_id"), "parent invocation_id")

    return invocation


def _validate_revalidation_report(
    report: dict, proposal: RepairProposal, parent_invocation: dict
) -> None:
    """Validate the saved Phase 6D revalidation report structure."""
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
    if stable.get("argv") != parent_invocation["argv"]:
        raise PreflightBlocked("stable identity argv does not match parent invocation")
    if ("config_digest" not in stable
            or stable["config_digest"] != proposal.input_digests.get("config")):
        raise PreflightBlocked("stable identity config_digest mismatch")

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
    if report.get("parent_invocation_id") != parent_invocation["invocation_id"]:
        raise PreflightBlocked("revalidation parent_invocation_id mismatch")


def _validate_touched_digests(report: dict) -> None:
    """Extract and validate touched paths and before/after SHA-256 maps."""
    touched = report.get("touched_paths")
    if not isinstance(touched, list) or not touched or any(not isinstance(path, str) for path in touched):
        raise PreflightBlocked("touched_paths missing or invalid")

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

    stable = report["stable_identity"]
    for label, digests in (("before", before), ("after", after)):
        try:
            actual_digest = source_tree_digest(digests)
        except UnicodeError as exc:
            raise PreflightBlocked(f"{label} tree has an invalid path") from exc
        if stable.get(f"{label}_tree_digest") != actual_digest:
            raise PreflightBlocked(f"{label} tree digest mismatch")


def _validate_invocation_outcome(report: dict) -> bool:
    """Verify the saved invocation matches the replay identity."""
    invocation = report.get("invocation")
    if not isinstance(invocation, dict):
        raise PreflightBlocked("invocation missing")

    stable = report["stable_identity"]
    if invocation.get("command") != "verilator" or invocation.get("argv") != stable["argv"]:
        raise PreflightBlocked("saved invocation does not match replay command")
    outcome = invocation.get("outcome")
    exit_code = invocation.get("exit_code")
    if outcome not in ("success", "failure", "timeout", "interrupted", "output_limit",
                       "resource_limit", "unavailable"):
        raise PreflightBlocked("saved invocation outcome is invalid")
    if outcome != stable.get("outcome"):
        raise PreflightBlocked("invocation outcome does not match stable identity")
    if ("exit_code" not in invocation or "exit_code" not in stable
            or type(exit_code) is not type(stable["exit_code"])
            or exit_code != stable["exit_code"]):
        raise PreflightBlocked("invocation exit_code does not match stable identity")
    if type(exit_code) is not int and not (outcome == "unavailable" and exit_code is None):
        raise PreflightBlocked("saved invocation exit_code is invalid")
    if (outcome == "success") != (exit_code == 0):
        raise PreflightBlocked("invocation outcome and exit_code are inconsistent")

    return outcome == "success"


def _validate_repair_result(
    report: dict, proposal: RepairProposal, validation_passed: bool
) -> str:
    """Verify the repair result and return its supported validation level."""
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
    if rr.get("new_report_id") != report["report_id"]:
        raise PreflightBlocked("repair_result new_report_id mismatch")
    if rr.get("outcome") != ("validated" if validation_passed else "rejected"):
        raise PreflightBlocked("repair_result outcome does not match saved invocation")

    expected_level = "deterministic" if validation_passed else "none"
    if rr.get("validation_level") != expected_level:
        raise PreflightBlocked("repair_result validation_level does not match saved invocation")
    return expected_level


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
    report = _read_json(report_path, "parent report", 4 * 1024 * 1024)
    proposal_doc = _read_json(proposal_path, "proposal", 512 * 1024)
    revalidation = _read_json(revalidation_path, "revalidation report", 4 * 1024 * 1024)
    try:
        proposal = load_repair_proposal(proposal_doc)
    except ContractError as exc:
        raise PreflightBlocked(f"invalid proposal: {exc}") from exc

    _validate_parent_report(report, proposal)
    parent_invocation = _parent_invocation(report, proposal)
    _validate_revalidation_report(revalidation, proposal, parent_invocation)
    _validate_touched_digests(revalidation)
    validation_passed = _validate_invocation_outcome(revalidation)
    validation_level = _validate_repair_result(revalidation, proposal, validation_passed)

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
    evidence = {"matching_parent_deterministic_gate": validation_passed}

    try:
        policy_decision: PublicationDecision = evaluate_publication_policy(
            action_type=proposal.action_type,
            risk_class=risk_result.risk_class,
            evidence=evidence,
            validation_level=validation_level,
            validation_failed=not validation_passed,
        )
    except ValueError as exc:
        raise PreflightBlocked(f"publication policy evaluation failed: {exc}") from exc

    # --- Check if policy rejects (no auto-publish and no review) ---
    if not policy_decision.automatic_publish and not policy_decision.requires_review:
        raise PreflightDecisionError(policy_decision.reason)

    return PreflightResult(
        proposal_digest=proposal.proposal_digest,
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
