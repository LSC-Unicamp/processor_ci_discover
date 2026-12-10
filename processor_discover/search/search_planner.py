"""Pure, bounded coordinate-neighborhood planning.

The caller preflights every proposed vector and records real tool evidence before
calling again. Candidate declarations are trial proposals, not a legal-value
set. An alternate anchor must be an exact validated tool result; switching
anchors is an explicit runner decision, never an effect of rejection.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from processor_discover.search.domain import DomainEvidence, Scalar, SearchAttemptEvidence
from processor_discover.search.seed_preflight import SeedPreflight


@dataclass(frozen=True)
class SearchChoice:
    coordinate: str
    candidate: Scalar | None
    selected_values: dict[str, Scalar] | None
    reason: str


@dataclass(frozen=True)
class SearchPlan:
    next_choice: SearchChoice | None
    untried: tuple[SearchChoice, ...]
    jobs_used: int
    max_attempts: int


def _key(values: Mapping[str, Scalar]) -> tuple[tuple[str, type, Scalar], ...]:
    return tuple(sorted((name, type(value), value) for name, value in values.items()))


def _valid_value(domain: DomainEvidence, value: Scalar) -> bool:
    if domain.value_type == "bool":
        return type(value) is bool
    if domain.value_type in {"int", "range"}:
        if type(value) is not int:
            return False
        if domain.range_min is not None and value < domain.range_min:
            return False
        if domain.range_max is not None and value > domain.range_max:
            return False
        if domain.range_step is not None and (value - (domain.range_min or 0)) % domain.range_step:
            return False
        return True
    return domain.value_type == "enum" and type(value) in (bool, int, str)


def plan_coordinate_search(
    domains: Sequence[DomainEvidence], seed: SeedPreflight,
    requested_names: Sequence[str], *, max_attempts: int,
    prior_attempts: Sequence[SearchAttemptEvidence] = (),
    anchor: Mapping[str, Scalar] | None = None,
) -> SearchPlan:
    """Select the next job and list remaining proposals in stable round-robin order.

    Prior records with invocation IDs consume budget; all prior exact vectors
    are deduplicated. A validated record with an invocation ID is required to
    reuse the seed or select an alternate anchor. The runner records validated,
    rejected, or stopped outcomes, then calls this function again. A blocked
    preflight result can be recorded without an invocation and consumes no job.
    """
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if (not isinstance(seed, SeedPreflight) or seed.status != "ready"
            or seed.selected_values is None):
        raise ValueError("a ready SeedPreflight is required")
    if not isinstance(domains, (list, tuple)) or not all(isinstance(d, DomainEvidence) for d in domains):
        raise ValueError("ordered DomainEvidence records required")
    if not isinstance(requested_names, (list, tuple)) or not all(
            isinstance(n, str) and n for n in requested_names):
        raise ValueError("ordered parameter names required")
    if len(set(requested_names)) != len(requested_names):
        raise ValueError("duplicate requested parameter")
    if not isinstance(prior_attempts, (list, tuple)) or not all(
            isinstance(a, SearchAttemptEvidence) for a in prior_attempts):
        raise ValueError("prior attempts must be ordered SearchAttemptEvidence records")
    selected = dict(seed.selected_values)
    if any(type(v) not in (bool, int, str) for v in selected.values()):
        raise ValueError("seed contains an invalid scalar")
    by_name: dict[str, DomainEvidence] = {}
    for domain in domains:
        domain.to_dict()
        if domain.name in by_name:
            raise ValueError("duplicate domain name")
        by_name[domain.name] = domain
    if any(name not in by_name for name in requested_names):
        raise ValueError("requested parameter has no domain evidence")
    if any(name not in selected for name in requested_names):
        raise ValueError("requested parameter is absent from complete seed")
    if any(name not in by_name for name in selected):
        raise ValueError("seed has no domain evidence")

    seen: set[tuple[tuple[str, type, Scalar], ...]] = set()
    validated: set[tuple[tuple[str, type, Scalar], ...]] = set()
    jobs: set[tuple[tuple[str, type, Scalar], ...]] = set()
    for attempt in prior_attempts:
        attempt.to_dict()
        if set(attempt.selected_values) != set(selected):
            raise ValueError("prior attempt is not a complete seed-shaped vector")
        # A budgeted-out choice is a record of non-execution. A later run with
        # an increased cap must still be able to schedule that exact vector.
        if attempt.outcome == "untried":
            continue
        key = _key(attempt.selected_values)
        seen.add(key)
        if attempt.invocation_ids:
            jobs.add(key)
            if attempt.outcome == "validated":
                validated.add(key)
    seed_key = _key(selected)
    jobs_used = len(jobs)
    if anchor is None:
        base = selected
    else:
        if set(anchor) != set(selected) or any(type(v) not in (bool, int, str) for v in anchor.values()):
            raise ValueError("anchor must be a complete typed seed-shaped vector")
        base = dict(anchor)
        if _key(base) not in validated:
            raise ValueError("alternate anchor requires exact validated tool evidence")

    # The seed is always the first job until exact validated tool evidence exists.
    if seed_key not in validated and seed_key not in seen:
        seed_choice = SearchChoice("", None, dict(selected), "seed_requires_validation")
        if jobs_used < max_attempts:
            return SearchPlan(seed_choice, (), jobs_used, max_attempts)
        return SearchPlan(None, (SearchChoice("", None, dict(selected), "budget_exhausted"),),
                          jobs_used, max_attempts)
    if seed_key not in validated:
        # Rejected/stopped seed cannot be used to generate neighbors.
        return SearchPlan(None, (), jobs_used, max_attempts)

    axes: list[list[SearchChoice]] = []
    for name in requested_names:
        domain = by_name[name]
        choices: list[SearchChoice] = []
        if domain.disposition != "searchable" or not domain.binding:
            choices.append(SearchChoice(name, None, None, domain.reason or "parameter_not_searchable"))
        elif not domain.candidates:
            choices.append(SearchChoice(name, None, None,
                                        domain.reason or "no_evidenced_trial_candidates"))
        else:
            for candidate in domain.candidates:
                if not _valid_value(domain, candidate):
                    choices.append(SearchChoice(name, candidate, None, "candidate_type_or_bounds_conflict"))
                    continue
                vector = dict(base)
                vector[name] = candidate
                choices.append(SearchChoice(name, candidate, vector, "requires_preflight"))
        axes.append(choices)
    ordered: list[SearchChoice] = []
    for position in range(max((len(axis) for axis in axes), default=0)):
        for axis in axes:
            if position < len(axis):
                ordered.append(axis[position])
    next_choice: SearchChoice | None = None
    untried: list[SearchChoice] = []
    generated: set[tuple[tuple[str, type, Scalar], ...]] = set()
    for choice in ordered:
        if choice.selected_values is not None:
            key = _key(choice.selected_values)
            if key == _key(base) or key in seen or key in generated:
                continue
            generated.add(key)
        if choice.selected_values is not None and next_choice is None and jobs_used < max_attempts:
            next_choice = choice
        elif choice.selected_values is not None and jobs_used >= max_attempts:
            untried.append(SearchChoice(choice.coordinate, choice.candidate,
                                        choice.selected_values, "budget_exhausted"))
        else:
            untried.append(choice)
    return SearchPlan(next_choice, tuple(untried), jobs_used, max_attempts)
