"""Read-only candidate ranking for the opt-in candidates CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any

from processor_discover.core.api import compute_candidate_id
from processor_discover.sources.file_manager import extract_modules
from processor_discover.sources.graph import build_module_graph
from processor_discover.sources.top_selection import rank_top_candidates

_HDL_SUFFIXES = {".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl"}


def inspect_repo_to_dicts(repo_root: Path, top_module_override: str | None = None) -> list[dict[str, Any]]:
    """List every ranked declaration without compiling or writing to the tree.

    The established ranking API emits one record per declaration, including
    duplicates. Its unattempted IDs use empty effective input lists, as in
    saved Phase 3A ranking evidence.
    """
    root = repo_root.resolve()
    if not root.is_dir():
        raise ValueError(f"repository root is not a directory: {root}")
    files = sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in _HDL_SUFFIXES
        and path.resolve().is_relative_to(root)
    )
    # The existing scanner/ranker print progress on the discovery path. Keep
    # this read-only API and the CLI's machine stdout free of that progress.
    with redirect_stdout(StringIO()):
        modules = extract_modules([str(path) for path in files])
        graph, inverse = build_module_graph([str(path) for path in files], modules)
        ranking: list[dict[str, Any]] = []
        ranked_names, _ = rank_top_candidates(
            graph, inverse, repo_name=root.name, modules=modules,
            ranking_records=ranking,
        )

    first_heuristic = ranked_names[0] if ranked_names else None
    first_role_assigned = False
    records: list[dict[str, Any]] = []
    for item in ranking:
        name = item["top_module"]
        source = item["top_file"]
        if source is not None:
            source = Path(source).resolve().relative_to(root).as_posix()
        roles = []
        if name == top_module_override:
            roles.append("requested")
        if name == first_heuristic and item["eligible"] and not first_role_assigned:
            roles.append("first_heuristic")
            first_role_assigned = True
        elif item["eligible"]:
            roles.append("fallback")
        record = dict(item)
        record["top_file"] = source
        record["roles"] = roles
        record["heuristic_rank"] = item["original_rank"] if item["eligible"] else 0
        record["status"] = "requested" if "requested" in roles else ("heuristic" if item["eligible"] else "unknown")
        record["files"] = []
        record["include_dirs"] = []
        record["candidate_id"] = compute_candidate_id(
            name, source, [], [], [], {},
            {"dependency_target": None, "language_version": None},
            repo_root=str(root),
        )
        records.append(record)

    if top_module_override and not any(item["top_module"] == top_module_override for item in records):
        records.insert(0, {
            "top_module": top_module_override, "top_file": None,
            "score": 0, "score_components": {}, "reasons": ["requested_top_not_found"],
            "original_rank": 0, "declaration_order": 0, "eligible": False,
            "kind": "unknown", "evidence": [], "confidence": "low",
            "roles": ["requested"], "heuristic_rank": 0, "status": "requested",
            "files": [], "include_dirs": [],
            "candidate_id": compute_candidate_id(
                top_module_override, None, [], [], [], {},
                {"dependency_target": None, "language_version": None},
                repo_root=str(root),
            ),
        })
    return records
