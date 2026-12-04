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

    attempt = param_search.get("attempt")
    if attempt is None:
        raise ValueError("parameter_search lacks attempt")

    report_values = attempt.get("selected_values", {})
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

    candidate_invocation_ids: set[str] = set()
    for candidate in saved.get("candidates") or []:
        for invocation in candidate.get("invocations") or []:
            inv_id = invocation.get("invocation_id")
            if isinstance(inv_id, str) and inv_id:
                candidate_invocation_ids.add(inv_id)

    for inv_id in attempt_invocation_ids:
        if inv_id not in candidate_invocation_ids:
            raise ValueError(
                f"invocation_id {inv_id!r} not found in report candidates"
            )

    outcome = attempt.get("outcome", "")
    final_status = saved.get("final_status", "")

    if outcome == "validated" and final_status == "success" and attempt_invocation_ids:
        return ParameterAdviceResult(
            status="validated",
            selected_values=dict(preflight.selected_values),
            provenance=dict(preflight.provenance),
            report_id=str(report_id),
            invocation_ids=tuple(attempt_invocation_ids),
            reason="attempt validated with successful final_status",
        )

    if outcome == "rejected" and attempt_invocation_ids:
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
