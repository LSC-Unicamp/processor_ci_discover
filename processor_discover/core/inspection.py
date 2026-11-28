"""Pure static inspection adapter for candidate listing (Phase 3D).

This module inspects an existing local RTL tree using the accepted static
HDL scanner, graph builder, and 3A ranking.  It produces a list of
candidate records without running any tool subprocesses, cloning, or
writing output directories.

No Verilator / GHDL / generator / manager subprocess, clone, canonical
config/index/report mutation or output directory creation is performed,
even when a tool is unavailable.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from .api import CandidateResult, compute_candidate_id
from .file_manager import (
    EXCLUDE_DIRECTORIES,
    EXCLUDE_PATTERNS,
    find_files_with_extension,
    should_exclude_file,
)
from .graph import build_module_graph
from .heuristics import (
    is_functional_unit_name,
    is_interface_module_name,
    is_micro_stage_name,
    is_peripheral_like_name,
)
from .top_selection import rank_top_candidates


# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CandidateRecord:
    """A single candidate record emitted by the inspection adapter.

    Fields
    ------
    candidate_id : str
        Deterministic SHA-256 hex derived from the candidate identity.
    top_module : str
        Module name.
    top_file : str | None
        Source file where *top_module* is declared (repo-relative).
    roles : list[str]
        Role labels (e.g. ``"requested"``, ``"first_heuristic"``, ``"unknown"``).
    heuristic_rank : int
        1-based rank from ``rank_top_candidates`` (0 when unranked).
    status : str
        One of ``"unknown"``, ``"requested"``, ``"heuristic"``.
    files : list[str]
        Effective input file list (empty for unattempted records).
    include_dirs : list[str]
        Effective include directories (empty for unattempted records).
    score : float
        Raw ranking score (0 when not ranked).
    kind : str
        Structural classification from the heuristic engine.
    evidence : list[str]
        Evidence strings for the structural classification.
    confidence : str
        Confidence level: ``"high"``, ``"medium"``, ``"low"``, ``"unknown"``.
    """

    candidate_id: str
    top_module: str
    top_file: Optional[str]
    roles: List[str] = field(default_factory=list)
    heuristic_rank: int = 0
    status: str = "unknown"
    files: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    score: float = 0.0
    kind: str = "unknown"
    evidence: List[str] = field(default_factory=list)
    confidence: str = "unknown"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_HDL_EXTENSIONS = [".v", ".vh", ".sv", ".svh", ".vhd", ".vhdl"]

# Pattern to match module/entity declarations.
_VERILOG_MODULE_RE = re.compile(
    r"\bmodule\s+([\w][\w\d_]*)\b", re.IGNORECASE
)
_VHDL_ENTITY_RE = re.compile(
    r"\bentity\s+([\w][\w\d_]*)\s+is\b", re.IGNORECASE
)
# Pattern to match include directives.
_INCLUDE_RE = re.compile(
    r"`include\s+[\"<]([^\">]+)[\">]"
)


def _repo_relative(repo_root: Path, path: Path) -> str:
    """Return *path* relative to *repo_root*, or the original string."""
    try:
        return str(path.relative_to(repo_root))
    except ValueError:
        return str(path)


def _extract_declarations(
    repo_root: Path, file_path: Path
) -> List[Tuple[str, str]]:
    """Return a list of ``(module_name, repo_relative_path)`` from *file_path*.

    Each declaration is a separate entry even when multiple modules share
    the same file — this preserves duplicate declarations as distinct
    candidates.
    """
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    results: List[Tuple[str, str]] = []
    rel_path = _repo_relative(repo_root, file_path)

    for m in _VERILOG_MODULE_RE.finditer(content):
        results.append((m.group(1), rel_path))

    for m in _VHDL_ENTITY_RE.finditer(content):
        results.append((m.group(1), rel_path))

    return results


def _collect_hdl_files(repo_root: Path) -> List[Path]:
    """Find all HDL source files under *repo_root*.

    Skips directories and files matching the existing exclusion rules.

    Note: the existing ``find_files_with_extension`` has a glob-pattern bug
    (``f"*.{ext}"`` with ``ext='.v'`` yields ``*..v``).  We therefore call
    it with an empty extension list to get the *unfiltered* file list from
    the underlying ``glob`` and reconstruct the correct pattern ourselves.
    """
    all_files: List[Path] = []
    for ext in _HDL_EXTENSIONS:
        # Use the existing function but filter out the double-dot bug by
        # calling with a known-good extension list and post-filtering.
        found, _ = find_files_with_extension(str(repo_root), [ext], exclude_filtered=False)
        for f in found:
            fp = Path(f)
            if fp.is_file() and not should_exclude_file(str(fp), str(repo_root)):
                all_files.append(fp)
        # Also try a direct glob to catch files the buggy function misses.
        import glob as _glob
        pattern = f"{repo_root}/**/*{ext}"
        for f in _glob.glob(pattern, recursive=True):
            fp = Path(f)
            if fp.is_file() and not should_exclude_file(str(fp), str(repo_root)):
                resolved = str(fp.resolve())
                if not any(str(p.resolve()) == resolved for p in all_files):
                    all_files.append(fp)
    # Deduplicate by resolved path, preserving order.
    seen: set[str] = set()
    unique: List[Path] = []
    for fp in all_files:
        resolved = str(fp.resolve())
        if resolved not in seen:
            seen.add(resolved)
            unique.append(fp)
    return unique


def _collect_include_dirs(repo_root: Path, hdl_files: List[Path]) -> List[str]:
    """Collect include directories referenced by HDL files.

    Returns repo-relative include directory paths that actually exist.
    """
    seen: set[str] = set()
    results: List[str] = []
    for fp in hdl_files:
        try:
            content = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for inc in _INCLUDE_RE.findall(content):
            # Try to resolve the include path relative to the source file
            inc_path = fp.parent / inc
            if inc_path.is_file():
                # The include file itself is in a directory we want
                inc_dir = _repo_relative(repo_root, inc_path.parent)
                if inc_dir not in seen:
                    seen.add(inc_dir)
                    results.append(inc_dir)
            elif (repo_root / inc).is_dir():
                if inc not in seen:
                    seen.add(inc)
                    results.append(inc)
    return results


def _build_graph(
    repo_root: Path, hdl_files: List[Path], modules: List[Tuple[str, str]]
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Build the module dependency graph from HDL files.

    Returns ``(module_graph, module_graph_inverse)``.
    """
    file_list = [str(fp.resolve()) for fp in hdl_files]
    # build_module_graph expects list[tuple[str, str]]: (module_name, file_path).
    return build_module_graph(file_list, modules)


def _build_candidate_record(
    top_module: str,
    top_file: Optional[str],
    roles: List[str],
    status: str,
    repo_root: Optional[Path] = None,
) -> CandidateRecord:
    """Build a candidate record with empty effective input lists (3A convention)."""
    return CandidateRecord(
        candidate_id=compute_candidate_id(
            top_module=top_module,
            top_file=top_file,
            files=[],
            include_dirs=[],
            extra_flags=[],
            parameters={},
            build_context={},
            repo_root=str(repo_root) if repo_root is not None else None,
        ),
        top_module=top_module,
        top_file=top_file,
        roles=roles,
        heuristic_rank=0,
        status=status,
        files=[],
        include_dirs=[],
        score=0.0,
        kind="unknown",
        evidence=[],
        confidence="unknown",
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def inspect_repo(
    repo_root: Path,
    top_module_override: Optional[str] = None,
    top_file_override: Optional[Path] = None,
) -> List[CandidateRecord]:
    """Inspect a local RTL tree and produce a list of candidate records.

    Parameters
    ----------
    repo_root : Path
        Absolute path to the repository root directory.
    top_module_override : str or None
        If provided, a candidate with role ``"requested"`` is created first.
    top_file_override : Path or None
        If provided, used as the top file for the requested candidate.

    Returns
    -------
    list[CandidateRecord]
        Ordered list of candidate records.  The first entry is the requested
        candidate (if any), followed by heuristic-ranked candidates, then
        any remaining declarations that were not ranked.
    """
    if not repo_root.is_dir():
        raise ValueError(f"repository root is not a directory: {repo_root}")

    # 1. Collect all HDL files.
    hdl_files = _collect_hdl_files(repo_root)

    # 2. Extract all module/entity declarations.
    all_declarations: List[Tuple[str, str]] = []
    for fp in hdl_files:
        decls = _extract_declarations(repo_root, fp)
        all_declarations.extend(decls)

    # 3. Build the module graph.
    module_graph, module_graph_inverse = _build_graph(
        repo_root, hdl_files, all_declarations
    )

    # 4. Collect include directories.
    include_dirs = _collect_include_dirs(repo_root, hdl_files)

    # 5. Run the ranking.
    ranking_records: List[Dict[str, Any]] = []
    ranked_names, _ = rank_top_candidates(
        module_graph,
        module_graph_inverse,
        repo_name=None,
        modules=all_declarations,
        ranking_records=ranking_records,
    )

    # 6. Build the candidate records.
    records: List[CandidateRecord] = []

    # 6a. Requested candidate (if any).
    if top_module_override is not None:
        requested_top_file: Optional[str] = None
        if top_file_override is not None:
            requested_top_file = _repo_relative(repo_root, top_file_override)
        elif top_module_override is not None:
            # Find the file where this module is declared.
            for mod_name, mod_file in all_declarations:
                if mod_name == top_module_override:
                    requested_top_file = mod_file
                    break
        records.append(_build_candidate_record(
            top_module=top_module_override,
            top_file=requested_top_file,
            roles=["requested"],
            status="requested",
            repo_root=repo_root,
        ))

    # 6b. Ranked candidates.
    ranked_set = set(ranked_names)
    for rank_idx, name in enumerate(ranked_names, 1):
        # Find the top file for this module (first declaration).
        top_file = None
        for mod_name, mod_file in all_declarations:
            if mod_name == name:
                top_file = mod_file
                break
        # Determine structural kind and evidence.
        kind, evidence, confidence = "unknown", [], "unknown"
        for rec in ranking_records:
            if rec.get("top_module") == name:
                kind = rec.get("kind", "unknown")
                evidence = list(rec.get("evidence", []))
                confidence = rec.get("confidence", "unknown")
                break
        # Determine status.
        status = "heuristic"
        roles: List[str] = ["first_heuristic"] if rank_idx == 1 else ["heuristic"]
        score = 0.0
        for rec in ranking_records:
            if rec.get("top_module") == name:
                score = float(rec.get("score", 0))
                break
        records.append(CandidateRecord(
            candidate_id=compute_candidate_id(
                top_module=name,
                top_file=top_file,
                files=[],
                include_dirs=[],
                extra_flags=[],
                parameters={},
                build_context={},
                repo_root=str(repo_root),
            ),
            top_module=name,
            top_file=top_file,
            roles=roles,
            heuristic_rank=rank_idx,
            status=status,
            files=[],
            include_dirs=include_dirs,
            score=score,
            kind=kind,
            evidence=evidence,
            confidence=confidence,
        ))

    # 6c. Remaining declarations not in the ranked list.
    for mod_name, mod_file in all_declarations:
        if mod_name not in ranked_set:
            # Check if this is the same as the requested module.
            if top_module_override is not None and mod_name == top_module_override:
                continue
            kind, evidence, confidence = "unknown", [], "unknown"
            # Check if it's a functional unit / interface / micro-stage.
            if is_functional_unit_name(mod_name):
                kind = "functional_unit"
            elif is_interface_module_name(mod_name):
                kind = "interface"
            elif is_micro_stage_name(mod_name):
                kind = "micro_stage"
            elif is_peripheral_like_name(mod_name):
                kind = "peripheral"
            records.append(CandidateRecord(
                candidate_id=compute_candidate_id(
                    top_module=mod_name,
                    top_file=mod_file,
                    files=[],
                    include_dirs=[],
                    extra_flags=[],
                    parameters={},
                    build_context={},
                    repo_root=str(repo_root),
                ),
                top_module=mod_name,
                top_file=mod_file,
                roles=["unknown"],
                status="unknown",
                files=[],
                include_dirs=include_dirs,
                kind=kind,
                evidence=evidence,
                confidence=confidence,
            ))

    return records


def inspect_repo_to_dicts(
    repo_root: Path,
    top_module_override: Optional[str] = None,
    top_file_override: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Inspect a local RTL tree and return candidate records as dicts.

    Convenience wrapper around :func:`inspect_repo` that converts each
    :class:`CandidateRecord` to a plain dict.
    """
    records = inspect_repo(
        repo_root=repo_root,
        top_module_override=top_module_override,
        top_file_override=top_file_override,
    )
    return [
        {
            "candidate_id": r.candidate_id,
            "top_module": r.top_module,
            "top_file": r.top_file,
            "roles": r.roles,
            "heuristic_rank": r.heuristic_rank,
            "status": r.status,
            "files": r.files,
            "include_dirs": r.include_dirs,
            "score": r.score,
            "kind": r.kind,
            "evidence": r.evidence,
            "confidence": r.confidence,
        }
        for r in records
    ]
