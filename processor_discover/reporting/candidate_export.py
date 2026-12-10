"""Export role-bearing candidates and preserve every attempted configuration."""

import json
import re
from dataclasses import replace
from pathlib import Path

from processor_discover.core.api import CandidateResult, compute_candidate_id
from processor_discover.reporting.output import create_output_json


def candidate_identity(candidate: CandidateResult) -> tuple:
    """Return a hashable identity tuple for deduplication.

    The identity is used by :func:`select_candidates` to decide whether two
    attempts represent the same configuration.  It follows the same structure
    as :func:`compute_candidate_id` but returns a tuple for set-based dedup
    rather than a hex digest.
    """
    return (
        candidate.top_module,
        candidate.top_file,
        tuple(candidate.files),
        tuple(sorted(candidate.include_dirs)),
        tuple(candidate.extra_flags),
        json.dumps(candidate.parameters, sort_keys=True, default=str),
        json.dumps(candidate.build_context, sort_keys=True, default=str),
    )


def _merge_candidates(attempts: list[CandidateResult]) -> list[CandidateResult]:
    """Merge roles by identity without changing the ordered attempt history."""
    merged = {}
    for candidate in attempts:
        identity = candidate_identity(candidate)
        if identity not in merged:
            merged[identity] = replace(candidate, roles=list(candidate.roles))
        else:
            prior = merged[identity]
            roles = list(dict.fromkeys(prior.roles + candidate.roles))
            if candidate.status == "compilation_success" and prior.status != "compilation_success":
                merged[identity] = replace(candidate, roles=roles)
            else:
                prior.roles = roles
                if candidate.heuristic_rank > 0:
                    prior.heuristic_rank = min(filter(lambda rank: rank > 0,
                                                      (prior.heuristic_rank, candidate.heuristic_rank)))
    for candidate in merged.values():
        candidate.roles = [role for role in ("requested", "first_heuristic", "fallback") if role in candidate.roles] + [
            role for role in candidate.roles if role not in {"requested", "first_heuristic", "fallback"}
        ]
    return list(merged.values())


def select_candidates(attempts: list[CandidateResult]) -> list[CandidateResult]:
    """Export role evidence once per identity, retaining the strongest result."""
    candidates = _merge_candidates(attempts)
    requested = next((c for c in candidates if "requested" in c.roles), None)
    heuristic = next((c for c in candidates if "first_heuristic" in c.roles), None)
    fallback = next((c for c in sorted(candidates, key=lambda c: (c.heuristic_rank or float("inf"), c.candidate_id))
                     if c.status == "compilation_success" and "fallback" in c.roles), None)
    selected = []
    identities = set()
    for candidate in (requested, heuristic, fallback):
        if candidate is None:
            continue
        identity = candidate_identity(candidate)
        if identity not in identities:
            selected.append(candidate)
            identities.add(identity)
    return selected


def select_validated_candidate(attempts: list[CandidateResult]) -> CandidateResult | None:
    """Prefer a validated request, then validated heuristics by rank and ID."""
    successful = [c for c in _merge_candidates(attempts) if c.status == "compilation_success"]
    requested = [c for c in successful if "requested" in c.roles]
    if requested:
        return min(requested, key=lambda c: c.candidate_id)
    heuristics = [c for c in successful if any(role in c.roles for role in ("first_heuristic", "fallback"))]
    return min(heuristics, key=lambda c: (c.heuristic_rank or float("inf"), c.candidate_id)) if heuristics else None


def export_candidates(config_path: str, repo_name: str, url: str, language_version: str, attempts: list[CandidateResult]) -> list[str]:
    """Export selected roles and a separate config for each attempted candidate.

    The role-bearing ``candidates`` directory keeps its existing selection
    contract. ``attempts`` retains failed alternatives too, including two
    declarations with the same top name in different files.
    """
    output_dir = Path(config_path) / "discovery" / repo_name / "candidates"
    attempt_dir = output_dir.parent / "attempts"
    output_dir.mkdir(parents=True, exist_ok=True)
    attempt_dir.mkdir(parents=True, exist_ok=True)
    for old_file in output_dir.glob(f"{repo_name}_*.json"):
        old_file.unlink()
    for old_file in attempt_dir.glob(f"{repo_name}_*.json"):
        old_file.unlink()

    def candidate_config(candidate: CandidateResult) -> dict:
        config = create_output_json(
            repo_name, url, candidate.files, candidate.include_dirs,
            candidate.top_module, language_version,
            candidate.status == "compilation_success",
        )
        config["extra_flags"] = list(candidate.extra_flags)
        config["discovery"] = {
            "has_successful_candidate": candidate.status == "compilation_success",
            "candidate_status": candidate.status,
            "roles": list(candidate.roles),
            "heuristic_rank": candidate.heuristic_rank,
            "top_file": candidate.top_file,
            "parameters": candidate.parameters,
            "build_context": candidate.build_context,
            "compile_command": candidate.compile_command,
            "exit_code": candidate.exit_code,
            "errors": list(candidate.errors),
            "diagnostics": [d.to_dict() for d in candidate.diagnostics] if candidate.diagnostics else [],
            "log_file": candidate.log_path,
            "candidate_id": candidate.candidate_id,
            "validation_gate": {
                "passed": candidate.status == "compilation_success",
                "level": "hdl_tool_validation" if candidate.status == "compilation_success" else "none",
            },
            "defaults": {"march": "default", "two_memory": "default"},
        }
        return config

    written = []
    for index, candidate in enumerate(select_candidates(attempts), 1):
        config = candidate_config(candidate)
        safe_top = re.sub(r"[^a-zA-Z0-9_]", "_", candidate.top_module or "unknown")
        filename = output_dir / f"{repo_name}_{safe_top}_{index}.json"
        filename.write_text(json.dumps(config, indent=2, default=str), encoding="utf-8")
        written.append(str(filename))

    for index, candidate in enumerate(attempts, 1):
        config = candidate_config(candidate)
        config["discovery"]["attempt_index"] = index
        safe_top = re.sub(r"[^a-zA-Z0-9_]", "_", candidate.top_module or "unknown")
        filename = attempt_dir / f"{repo_name}_{index:03d}_{safe_top}_{candidate.candidate_id[:12]}.json"
        filename.write_text(json.dumps(config, indent=2, default=str), encoding="utf-8")
    return written
