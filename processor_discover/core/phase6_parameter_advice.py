"""Phase 6C parameter-advice adapter.

A pure adapter that turns an authored typed parameter choice into honest
pre-tool or saved Phase 8 evidence.  It delegates selection validation to
``preflight_seed`` and, when a trusted host-loaded Phase 8 report is
available, cross-checks the saved attempt against it.

This module never runs tools or publishes configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .phase8_domain import DomainEvidence, Scalar
from .phase8_seed_preflight import SeedPreflight, preflight_seed


@dataclass(frozen=True)
class ParameterAdviceResult:
    """Immutable structured result from the parameter-advice adapter.

    Attributes
        status: one of ``"blocked"``, ``"proposed"``, ``"validated"``, ``"rejected"``.
        selected_values: the exact values that were preflighted (``None`` when blocked).
        provenance: per-name evidence reference from preflight.
        report_id: 64-hex report identifier present only when a report is saved.
        invocation_ids: actual invocation identifiers present only when a report is saved.
        reason: human-readable explanation.
    """

    status: str
    selected_values: dict[str, Scalar] | None
    provenance: dict[str, str]
    report_id: str | None = None
    invocation_ids: tuple[str, ...] = ()
    reason: str | None = None


def _blocked(code: str, detail: str, selected: dict[str, Scalar] | None = None,
             provenance: dict[str, str] | None = None) -> ParameterAdviceResult:
    return ParameterAdviceResult(
        status="blocked",
        selected_values=selected,
        provenance=provenance or {},
        reason=f"{code}: {detail}",
    )


def parameter_advice(
    domains: Sequence[DomainEvidence],
    family: str,
    catalog: Mapping[str, Any],
    original_top: str,
    explicit_selected_values: Mapping[str, Scalar] | None = None,
    expected_source_revision: str = "",
    saved_report: Mapping[str, Any] | None = None,
) -> ParameterAdviceResult:
    """Evaluate a typed parameter choice against preflight and an optional saved report.

    Parameters
        domains: ordered ``DomainEvidence`` records.
        family: family name shared by all domains.
        catalog: neutral family catalog mapping.
        original_top: original top-module name.
        explicit_selected_values: authored typed parameter values (may be empty).
        expected_source_revision: the source revision the saved report must match.
        saved_report: optional mapping keyed by ``source_revision`` to a Phase 8
            report dict.  Only host-loaded reports are trusted; this function
            does not accept agent-supplied reports.

    Returns
        A compact immutable ``ParameterAdviceResult`` describing the outcome.

    Raises
        ValueError: when a provided saved report has structural mismatches
            (bad report ID, stale source revision, or selection mismatch).
    """
    preflight = preflight_seed(
        domains, family=family, catalog=catalog,
        original_top=original_top,
        explicit_selected_values=explicit_selected_values,
    )

    if preflight.status != "ready":
        return _blocked(
            preflight.blocked.code if preflight.blocked else "preflight_blocked",
            preflight.blocked.detail if preflight.blocked else "preflight blocked",
            selected=None,
            provenance={},
        )

    saved = saved_report.get(expected_source_revision) if saved_report else None

    if saved is None:
        return ParameterAdviceResult(
            status="proposed",
            selected_values=dict(preflight.selected_values),
            provenance=dict(preflight.provenance),
            reason="ready, no saved report",
        )

    report_id = saved.get("report_id")
    if not isinstance(report_id, str) or len(report_id) != 64 or not all(
            c in "0123456789abcdef" for c in report_id):
        raise ValueError("report_id must be a 64-hex string")

    if saved.get("source_revision") != expected_source_revision:
        raise ValueError(
            f"source_revision mismatch: expected {expected_source_revision!r}, "
            f"got {saved.get('source_revision')!r}"
        )

    param_search = saved.get("parameter_search")
    if param_search is None:
        raise ValueError("saved report lacks parameter_search")
    if not isinstance(param_search, Mapping):
        raise ValueError("parameter_search must be a mapping")

    attempt = param_search.get("attempt")
    if attempt is None:
        raise ValueError("parameter_search lacks attempt")
    if not isinstance(attempt, Mapping):
        raise ValueError("attempt must be a mapping")

    report_values = attempt.get("selected_values", {})
    if not isinstance(report_values, Mapping):
        raise ValueError("selected_values must be a mapping")
    if dict(report_values) != dict(preflight.selected_values):
        raise ValueError(
            f"selected_values mismatch: report has {dict(report_values)!r}, "
            f"preflight has {dict(preflight.selected_values)!r}"
        )

    attempt_invocation_ids = attempt.get("invocation_ids", ())
    if not isinstance(attempt_invocation_ids, (list, tuple)):
        attempt_invocation_ids = ()

    if not attempt_invocation_ids:
        raise ValueError("invocation_ids must not be empty for a saved attempt")

    candidates = saved.get("candidates")
    if not isinstance(candidates, (list, tuple)):
        raise ValueError("candidates must be a sequence")

    successful_candidate = saved.get("successful_candidate")
    if successful_candidate is None:
        raise ValueError("saved report lacks successful_candidate")
    if not isinstance(successful_candidate, Mapping):
        raise ValueError("successful_candidate must be a mapping")

    successful_candidate_id = successful_candidate.get("candidate_id")
    if not isinstance(successful_candidate_id, str) or not successful_candidate_id:
        raise ValueError("successful_candidate must have a candidate_id")

    # Build a lookup of invocation outcome/exit_code keyed by invocation_id
    # within the successful candidate only.
    successful_invocations: dict[str, dict[str, Any]] = {}
    for invocation in successful_candidate.get("invocations") or []:
        if isinstance(invocation, Mapping):
            inv_id = invocation.get("invocation_id")
            if isinstance(inv_id, str) and inv_id:
                successful_invocations[inv_id] = invocation

    outcome = attempt.get("outcome", "")
    final_status = saved.get("final_status", "")

    if outcome == "validated" and final_status == "success" and attempt_invocation_ids:
        # Validate: every referenced invocation must appear in the successful
        # candidate with outcome=success and exit_code=0.
        for inv_id in attempt_invocation_ids:
            actual = successful_invocations.get(inv_id)
            if actual is None:
                raise ValueError(
                    f"invocation_id {inv_id!r} not found in successful_candidate invocations"
                )
            if actual.get("outcome") != "success":
                raise ValueError(
                    f"invocation_id {inv_id!r} has outcome {actual.get('outcome')!r}, "
                    f"expected success"
                )
            if actual.get("exit_code") != 0:
                raise ValueError(
                    f"invocation_id {inv_id!r} has exit_code {actual.get('exit_code')!r}, "
                    f"expected 0"
                )
        return ParameterAdviceResult(
            status="validated",
            selected_values=dict(preflight.selected_values),
            provenance=dict(preflight.provenance),
            report_id=str(report_id),
            invocation_ids=tuple(attempt_invocation_ids),
            reason="attempt validated with successful final_status",
        )

    if outcome == "rejected" and attempt_invocation_ids:
        # Require at least one referenced invocation with non-success outcome.
        has_non_success = any(
            successful_invocations.get(inv_id, {}).get("outcome") != "success"
            for inv_id in attempt_invocation_ids
        )
        if not has_non_success:
            return _blocked(
                "incomplete_attempt",
                "all referenced invocations succeeded; cannot infer rejection",
                selected=dict(preflight.selected_values),
                provenance=dict(preflight.provenance),
            )
        return ParameterAdviceResult(
            status="rejected",
            selected_values=dict(preflight.selected_values),
            provenance=dict(preflight.provenance),
            report_id=str(report_id),
            invocation_ids=tuple(attempt_invocation_ids),
            reason="attempt rejected",
        )

    return _blocked(
        "incomplete_attempt",
        f"attempt outcome {outcome!r} is not validated/rejected",
        selected=dict(preflight.selected_values),
        provenance=dict(preflight.provenance),
    )
