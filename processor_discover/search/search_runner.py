"""Bounded search execution, independent of CLI and publication.

``execute(selected_values, remaining_seconds)`` is the existing variant executor's
adapter. It must enforce the supplied remaining wall-time limit and return
``ExecutionResult`` with actual invocation IDs for every launched tool job.
Only a validated result with invocation IDs is evidence of a usable variant.
The adapter owns effective-job artifacts, reports, and publication; this module
never manufactures them. An exception or a result without invocation IDs stops
search because the runner cannot know whether a tool job was launched.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from time import monotonic
from typing import Callable, Mapping, Sequence

from processor_discover.search.variants import variant_id
from processor_discover.search.domain import DomainEvidence, Scalar, SearchAttemptEvidence
from processor_discover.search.search_planner import SearchChoice, plan_coordinate_search
from processor_discover.search.search_request import ExplicitSeed, ReviewedPresetSeed, SearchRequest
from processor_discover.search.seed_preflight import (
    IncompatibleCombination, ReviewedPreset, SeedPreflight, preflight_seed,
)


@dataclass(frozen=True)
class ExecutionResult:
    """Evidence returned by one variant execution adapter invocation."""

    outcome: str  # validated or rejected; blocked is allowed for a launched job
    invocation_ids: tuple[str, ...]
    stage_defines: tuple[str, ...] = ()
    reason: str | None = None


@dataclass(frozen=True)
class SearchRun:
    seed: SeedPreflight
    attempts: tuple[SearchAttemptEvidence, ...]
    budgeted_out: tuple[SearchChoice, ...]
    jobs_used: int
    stop_reason: str | None = None


def _identity(request: SearchRequest, values: Mapping[str, Scalar],
              stage_defines: tuple[str, ...] = ()) -> str:
    choice = {"family": request.family, "catalog": request.catalog,
              "top_module": request.top_module, "selected_values": dict(values)}
    if request.top_file is not None:
        choice["top_file"] = request.top_file
    if request.dependency_target is not None:
        choice["dependency_target"] = request.dependency_target
    base_id = variant_id(choice)
    if not stage_defines:
        return base_id
    payload = json.dumps({"variant_id": base_id, "stage_defines": list(stage_defines)},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def run_coordinate_search(
    request: SearchRequest, domains: Sequence[DomainEvidence], *,
    max_attempts: int, total_runtime_seconds: float,
    execute: Callable[[Mapping[str, Scalar], float], ExecutionResult],
    incompatible_combinations: Sequence[IncompatibleCombination] = (),
    clock: Callable[[], float] = monotonic,
    preflight: Callable[..., SeedPreflight] = preflight_seed,
) -> SearchRun:
    """Run seed and ordered one-coordinate proposals within both budgets.

    The returned seed retains its origin and per-name provenance. ``budgeted_out``
    contains complete vectors left unlaunched by the job or time budget. Planner
    diagnostics without a complete vector are not executable and are omitted.
    """
    if not isinstance(request, SearchRequest):
        raise ValueError("a parsed SearchRequest is required")
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if type(total_runtime_seconds) not in (int, float) or not 0 < total_runtime_seconds < float("inf"):
        raise ValueError("total_runtime_seconds must be positive and finite")
    if not callable(execute) or not callable(clock):
        raise ValueError("execute and clock must be callable")
    if isinstance(request.seed, ExplicitSeed):
        seed_args = {"explicit_selected_values": request.seed.selected_values}
    elif isinstance(request.seed, ReviewedPresetSeed):
        seed_args = {"reviewed_preset": ReviewedPreset(
            request.seed.preset_id, request.seed.selected_values, request.seed.evidence_ref)}
    else:
        seed_args = {}
    seed = preflight(domains, family=request.family, catalog=request.catalog,
                          original_top=request.top_module,
                          incompatible_combinations=incompatible_combinations, **seed_args)
    if seed.status != "ready":
        return SearchRun(seed, (), (), 0, "seed_preflight_blocked")

    started = clock()
    attempts: list[SearchAttemptEvidence] = []
    jobs_used = 0
    while True:
        plan = plan_coordinate_search(domains, seed, request.parameter_names,
                                      max_attempts=max_attempts, prior_attempts=attempts)
        choice = plan.next_choice
        if choice is None:
            return SearchRun(seed, tuple(attempts), tuple(
                item for item in plan.untried if item.selected_values is not None),
                jobs_used, "max_attempts" if plan.jobs_used >= max_attempts else None)
        assert choice.selected_values is not None
        remaining = total_runtime_seconds - (clock() - started)
        if remaining <= 0:
            pending = (choice, *plan.untried)
            return SearchRun(seed, tuple(attempts), tuple(
                SearchChoice(item.coordinate, item.candidate, dict(item.selected_values),
                             "time_budget_exhausted")
                for item in pending if item.selected_values is not None),
                jobs_used, "time_budget_exhausted")

        values = dict(choice.selected_values)
        ident = _identity(request, values)
        checked = preflight(
            domains, family=request.family, catalog=request.catalog,
            original_top=request.top_module, explicit_selected_values=values,
            incompatible_combinations=incompatible_combinations)
        if checked.status != "ready":
            block = checked.blocked
            attempts.append(SearchAttemptEvidence(
                len(attempts), values, (), "blocked", ident, (),
                f"preflight:{block.code}: {block.detail}" if block else "preflight_blocked"))
            if not attempts[:-1]:
                return SearchRun(seed, tuple(attempts), (), jobs_used, "seed_preflight_blocked")
            continue

        try:
            result = execute(dict(values), remaining)
        except Exception as exc:
            attempts.append(SearchAttemptEvidence(
                len(attempts), values, (), "blocked", ident, (),
                f"callback_error: {type(exc).__name__}: {exc}"))
            return SearchRun(seed, tuple(attempts), (), jobs_used, "callback_error")
        reported_ids = (result.invocation_ids if isinstance(result, ExecutionResult)
                        and isinstance(result.invocation_ids, tuple)
                        and result.invocation_ids
                        and all(isinstance(item, str) and item for item in result.invocation_ids)
                        else ())
        if (not isinstance(result, ExecutionResult)
                or result.outcome not in {"validated", "rejected", "blocked"}
                or not isinstance(result.invocation_ids, tuple)
                or not result.invocation_ids
                or any(not isinstance(item, str) or not item for item in result.invocation_ids)
                or not isinstance(result.stage_defines, tuple)
                or any(not isinstance(item, str) or not item for item in result.stage_defines)
                or (result.outcome != "validated" and not result.reason)):
            attempts.append(SearchAttemptEvidence(
                len(attempts), values, (), "blocked", ident, reported_ids,
                "invalid_callback_evidence: result is incomplete or invalid"))
            jobs_used += bool(reported_ids)
            return SearchRun(seed, tuple(attempts), (), jobs_used, "invalid_callback_evidence")
        attempts.append(SearchAttemptEvidence(
            len(attempts), values, result.stage_defines, result.outcome,
            _identity(request, values, result.stage_defines),
            result.invocation_ids, result.reason))
        jobs_used += 1
        if len(attempts) == 1 and result.outcome != "validated":
            return SearchRun(seed, tuple(attempts), (), jobs_used, "seed_not_validated")
