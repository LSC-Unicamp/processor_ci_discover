"""Phase 7E — Pure no-execution VHDL effective-input comparison helper.

This module compares selected ordered VHDL file/library and include/standard
proposals (from CAPI 2 library binding or manifest source plans) against
actual captured GHDL analyze argv from invocation records.

It preserves each invocation's file order, --work library, --std flag,
include directories and source path, plus provenance of authored versus
Discover/tool control where independently supported.

Missing, contradictory, duplicate or unavailable analyze evidence is
reported as explicit unknown/unsupported, never silently equal.
No consumer-specific VHDL order or arbitrary search_paths is inserted.

This is a helper for 7E.2 / 7E.3; it does not close 7E or wire reports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Optional


# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------


class Provenance(str):
    """Source of a VHDL input proposal."""
    AUTHORED = "authored"           # From CAPI 2 / manifest selection
    DISCOVER = "discover"           # From Discover tool ordering / heuristics
    TOOL = "tool"                   # From GHDL analyze argv (effective)
    UNKNOWN = "unknown"             # Cannot determine provenance


class EvidenceStatus(str):
    """Disposition of a comparison point."""
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"
    DUPLICATE = "duplicate"
    MISSING = "missing"


class VhdlStandard(str):
    """Recognised VHDL standard flags."""
    VHDL2008 = "08"
    VHDL2002 = "02"
    VHDL93 = "93"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VhdlFileEntry:
    """A single VHDL file with its library and provenance.

    Attributes
    ----------
    path :
        Repository-relative file path (POSIX separators).
    library :
        Library the file is bound to (``"work"`` when default).
    provenance :
        How the binding was determined.
    standard :
        VHDL standard observed on the analyze argv, or ``None`` when absent.
    include_dirs :
        Include directories observed on the analyze argv, or empty tuple.
    """
    path: str
    library: str
    provenance: Provenance
    standard: Optional[str] = None
    include_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class VhdlInvocation:
    """A single GHDL analyze invocation captured from evidence.

    Attributes
    ----------
    invocation_index :
        One-based index within the candidate's invocations list.
    argv :
        Exact argument vector passed to GHDL.
    replay_argv :
        Normalised argv with transient workdir paths replaced.
    source_files :
        Ordered list of source files as recorded by the runner.
    include_dirs :
        Include directories passed to GHDL for this invocation.
    work_library :
        Library name from ``--work=`` (or ``None`` when not specified).
    standard :
        Standard flag value from ``--std=`` (or ``None``).
    workdir :
        ``--workdir=`` value (or ``None``).
    """
    invocation_index: int
    argv: tuple[str, ...]
    replay_argv: tuple[str, ...]
    source_files: tuple[str, ...]
    include_dirs: tuple[str, ...]
    work_library: Optional[str]
    standard: Optional[str]
    workdir: Optional[str]


@dataclass(frozen=True)
class ProposalBinding:
    """A per-file library binding proposal from CAPI 2 / manifest.

    Attributes
    ----------
    path :
        Repository-relative file path.
    library :
        Declared library name (``"work"`` when default).
    provenance :
        Always ``Provenance.AUTHORED``.
    """
    path: str
    library: str
    provenance: Provenance = Provenance.AUTHORED


@dataclass(frozen=True)
class FileComparison:
    """Comparison result for a single VHDL file.

    Attributes
    ----------
    path :
        Repository-relative file path.
    proposal_library :
        Library from the proposal (``None`` when absent).
    actual_library :
        Library from the GHDL argv (``None`` when absent).
    proposal_provenance :
        Provenance of the proposal side.
    actual_provenance :
        Provenance of the actual side.
    status :
        Comparison outcome.
    reason :
        Human-readable explanation.
    """
    path: str
    proposal_library: Optional[str]
    actual_library: Optional[str]
    proposal_provenance: Provenance
    actual_provenance: Provenance
    status: EvidenceStatus
    reason: str


@dataclass(frozen=True)
class VhdlInputComparison:
    """Complete comparison between a proposal and actual GHDL analyze argv.

    Attributes
    ----------
    proposal_files :
        Ordered file list from the proposal.
    actual_files :
        Ordered file list from the GHDL argv.
    file_comparisons :
        Per-file comparison results.
    proposal_include_dirs :
        Include dirs from the proposal.
    actual_include_dirs :
        Include dirs from the GHDL argv.
    proposal_standard :
        Standard from the proposal (``None`` when absent).
    actual_standard :
        Standard from the GHDL argv.
    proposal_work_library :
        Default library from the proposal.
    actual_work_library :
        Default library from the GHDL argv.
    invocations :
        Captured GHDL analyze invocations.
    unmatched_proposal :
        Files in proposal but not in any actual argv.
    unmatched_actual :
        Files in actual argv but not in proposal.
    conflicts :
        Files where proposal and actual disagree on library.
    """
    proposal_files: tuple[str, ...]
    actual_files: tuple[str, ...]
    file_comparisons: tuple[FileComparison, ...]
    proposal_include_dirs: tuple[str, ...]
    actual_include_dirs: tuple[str, ...]
    proposal_standard: Optional[str]
    actual_standard: Optional[str]
    proposal_work_library: Optional[str]
    actual_work_library: Optional[str]
    invocations: tuple[VhdlInvocation, ...]
    unmatched_proposal: tuple[str, ...]
    unmatched_actual: tuple[str, ...]
    conflicts: tuple[str, ...]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_WORK_LIB_RE = re.compile(r"^--work=(.+)$")
_STD_RE = re.compile(r"^--std=(.+)$")
_WORKDIR_RE = re.compile(r"^--workdir=(.+)$")
_INCLUDE_RE = re.compile(r"^(-I.+)$")
_P_INCLUDE_RE = re.compile(r"^(-P.+)$")
_A_RE = re.compile(r"^(-a)$")


def _extract_argv_fields(argv: tuple[str, ...]) -> dict:
    """Parse argv into structured fields.

    Returns a dict with keys: source_files, include_dirs, work_library,
    standard, workdir.  Source files are everything after the last
    recognised flag.
    """
    source_files: list[str] = []
    include_dirs: list[str] = []
    work_library: Optional[str] = None
    standard: Optional[str] = None
    workdir: Optional[str] = None
    found_flags = False

    for arg in argv:
        match = _WORK_LIB_RE.match(arg)
        if match:
            work_library = match.group(1)
            found_flags = True
            continue
        match = _STD_RE.match(arg)
        if match:
            standard = match.group(1)
            found_flags = True
            continue
        match = _WORKDIR_RE.match(arg)
        if match:
            workdir = match.group(1)
            found_flags = True
            continue
        match = _INCLUDE_RE.match(arg)
        if match:
            include_dirs.append(arg)
            found_flags = True
            continue
        match = _P_INCLUDE_RE.match(arg)
        if match:
            include_dirs.append(arg)
            found_flags = True
            continue
        if _A_RE.match(arg):
            found_flags = True
            continue
        if found_flags:
            source_files.append(arg)

    # When no flags were found, everything after "-a" is a source file.
    if not found_flags and len(argv) > 1:
        source_files = list(argv[1:])

    return {
        "source_files": tuple(source_files),
        "include_dirs": tuple(include_dirs),
        "work_library": work_library,
        "standard": standard,
        "workdir": workdir,
    }


def _is_dict_invocation(inv) -> bool:
    """Return True if *inv* is a dict (from ``to_dict()``)."""
    return isinstance(inv, dict)


def _capture_invocations(
    invocations: Iterable[Mapping],
) -> tuple[VhdlInvocation, ...]:
    """Extract GHDL analyze invocations from a candidate's invocation records.

    Parameters
    ----------
    invocations :
        Iterable of ``CandidateInvocationRecord`` dicts (from ``to_dict()``).

    Returns
    -------
    tuple[VhdlInvocation, ...]
        Ordered analyze invocations.
    """
    result: list[VhdlInvocation] = []
    for inv in invocations:
        if inv.get("command") != "ghdl" or "-a" not in (inv.get("argv") or []):
            continue
        argv = tuple(inv.get("argv") or [])
        replay = tuple(inv.get("replay_argv") or [])
        # Include dirs come from the dict field, not re-parsed from argv.
        include_dirs = tuple(inv.get("include_dirs") or [])
        fields = _extract_argv_fields(argv)
        result.append(VhdlInvocation(
            invocation_index=inv.get("invocation_index", 0),
            argv=argv,
            replay_argv=replay,
            source_files=fields["source_files"],
            include_dirs=include_dirs,
            work_library=fields["work_library"],
            standard=fields["standard"],
            workdir=fields["workdir"],
        ))
    return tuple(result)


def _capture_invocations_from_records(
    invocations,
) -> tuple[VhdlInvocation, ...]:
    """Extract GHDL analyze invocations from CandidateInvocationRecord objects.

    Parameters
    ----------
    invocations :
        Iterable of ``CandidateInvocationRecord`` dataclass instances.

    Returns
    -------
    tuple[VhdlInvocation, ...]
        Ordered analyze invocations.
    """
    result: list[VhdlInvocation] = []
    for inv in invocations:
        # Handle both dict and dataclass forms.
        if _is_dict_invocation(inv):
            argv = list(inv.get("argv") or [])
            if inv.get("command") != "ghdl" or "-a" not in argv:
                continue
            replay = list(inv.get("replay_argv") or [])
            include_dirs = list(inv.get("include_dirs") or [])
            index = inv.get("invocation_index", 0)
        else:
            argv = list(inv.argv) if inv.argv else []
            if inv.command != "ghdl" or "-a" not in argv:
                continue
            replay = list(inv.replay_argv) if inv.replay_argv else []
            include_dirs = list(inv.include_dirs) if inv.include_dirs else []
            index = inv.invocation_index
        fields = _extract_argv_fields(tuple(argv))
        result.append(VhdlInvocation(
            invocation_index=index,
            argv=tuple(argv),
            replay_argv=tuple(replay),
            source_files=fields["source_files"],
            include_dirs=tuple(include_dirs),
            work_library=fields["work_library"],
            standard=fields["standard"],
            workdir=fields["workdir"],
        ))
    return tuple(result)


def _build_proposal_map(
    bindings: Iterable[ProposalBinding],
) -> dict[str, ProposalBinding]:
    """Build an ordered dict from proposal bindings."""
    seen: dict[str, ProposalBinding] = {}
    for b in bindings:
        if b.path not in seen:
            seen[b.path] = b
    return seen


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def compare_vhdl_inputs(
    proposal_bindings: Iterable[ProposalBinding],
    actual_invocations: Iterable[Mapping],
    *,
    proposal_include_dirs: Iterable[str] = (),
    proposal_work_library: Optional[str] = None,
    proposal_standard: Optional[str] = None,
) -> VhdlInputComparison:
    """Compare a CAPI 2 / manifest VHDL proposal against actual GHDL argv.

    Parameters
    ----------
    proposal_bindings :
        Per-file library bindings from CAPI 2 or manifest selection.
    actual_invocations :
        Iterable of GHDL analyze invocation records (dicts from ``to_dict()``).
    proposal_include_dirs :
        Include directories from the proposal.
    proposal_work_library :
        Default library from the proposal.
    proposal_standard :
        VHDL standard from the proposal.

    Returns
    -------
    VhdlInputComparison
        Complete comparison with per-file results.
    """
    proposal_map = _build_proposal_map(proposal_bindings)
    invocations = _capture_invocations(actual_invocations)

    # Collect all actual files in order, preserving first-seen order.
    actual_files_ordered: list[str] = []
    actual_by_path: dict[str, VhdlInvocation] = {}
    for inv in invocations:
        for fpath in inv.source_files:
            if fpath not in actual_by_path:
                actual_files_ordered.append(fpath)
                actual_by_path[fpath] = inv

    proposal_files = tuple(proposal_map.keys())
    actual_files = tuple(actual_files_ordered)

    # Per-file comparison.
    file_comparisons: list[FileComparison] = []
    unmatched_proposal: list[str] = []
    unmatched_actual: list[str] = []
    conflicts: list[str] = []

    # Check proposal files.
    for path in proposal_files:
        binding = proposal_map[path]
        if path in actual_by_path:
            actual_inv = actual_by_path[path]
            actual_lib = actual_inv.work_library or "work"
            if binding.library == actual_lib:
                status = EvidenceStatus.SUPPORTED
                reason = ""
            else:
                status = EvidenceStatus.UNSUPPORTED
                reason = f"library mismatch: proposal={binding.library}, actual={actual_lib}"
                conflicts.append(path)
            file_comparisons.append(FileComparison(
                path=path,
                proposal_library=binding.library,
                actual_library=actual_lib,
                proposal_provenance=Provenance.AUTHORED,
                actual_provenance=Provenance.TOOL,
                status=status,
                reason=reason,
            ))
        else:
            file_comparisons.append(FileComparison(
                path=path,
                proposal_library=binding.library,
                actual_library=None,
                proposal_provenance=Provenance.AUTHORED,
                actual_provenance=Provenance.UNKNOWN,
                status=EvidenceStatus.MISSING,
                reason="no analyze evidence for proposal file",
            ))
            unmatched_proposal.append(path)

    # Check actual files not in proposal.
    for path in actual_files:
        if path not in proposal_map:
            actual_inv = actual_by_path[path]
            file_comparisons.append(FileComparison(
                path=path,
                proposal_library=None,
                actual_library=actual_inv.work_library or "work",
                proposal_provenance=Provenance.UNKNOWN,
                actual_provenance=Provenance.TOOL,
                status=EvidenceStatus.UNKNOWN,
                reason="file in actual argv but not in proposal",
            ))
            unmatched_actual.append(path)

    # Check for duplicates in actual files (after the first occurrence).
    # We need to look at the raw argv source files for duplicates.
    seen_paths: dict[str, int] = {}
    for inv in invocations:
        for i, fpath in enumerate(inv.source_files):
            if fpath in seen_paths:
                file_comparisons.append(FileComparison(
                    path=fpath,
                    proposal_library=None,
                    actual_library=inv.work_library or "work",
                    proposal_provenance=Provenance.UNKNOWN,
                    actual_provenance=Provenance.TOOL,
                    status=EvidenceStatus.DUPLICATE,
                    reason=f"duplicate at index {seen_paths[fpath]} and {i}",
                ))
                conflicts.append(fpath)
            else:
                seen_paths[fpath] = i

    # Aggregate include dirs and standard from invocations.
    actual_include_dirs: list[str] = []
    actual_standard: Optional[str] = None
    actual_work_library: Optional[str] = None
    for inv in invocations:
        for d in inv.include_dirs:
            if d not in actual_include_dirs:
                actual_include_dirs.append(d)
        if inv.standard is not None:
            actual_standard = inv.standard
        if inv.work_library is not None:
            actual_work_library = inv.work_library

    return VhdlInputComparison(
        proposal_files=proposal_files,
        actual_files=actual_files,
        file_comparisons=tuple(file_comparisons),
        proposal_include_dirs=tuple(proposal_include_dirs),
        actual_include_dirs=tuple(actual_include_dirs),
        proposal_standard=proposal_standard,
        actual_standard=actual_standard,
        proposal_work_library=proposal_work_library,
        actual_work_library=actual_work_library,
        invocations=invocations,
        unmatched_proposal=tuple(unmatched_proposal),
        unmatched_actual=tuple(unmatched_actual),
        conflicts=tuple(conflicts),
    )


def compare_vhdl_inputs_from_records(
    proposal_bindings: Iterable[ProposalBinding],
    invocations,
    *,
    proposal_include_dirs: Iterable[str] = (),
    proposal_work_library: Optional[str] = None,
    proposal_standard: Optional[str] = None,
) -> VhdlInputComparison:
    """Variant that accepts ``CandidateInvocationRecord`` objects directly.

    Parameters
    ----------
    proposal_bindings :
        Per-file library bindings from CAPI 2 or manifest selection.
    invocations :
        Iterable of ``CandidateInvocationRecord`` dataclass instances.
    proposal_include_dirs :
        Include directories from the proposal.
    proposal_work_library :
        Default library from the proposal.
    proposal_standard :
        VHDL standard from the proposal.

    Returns
    -------
    VhdlInputComparison
        Complete comparison with per-file results.
    """
    inv_records = _capture_invocations_from_records(invocations)
    # Convert to dicts for the main function.
    inv_dicts = [
        {
            "command": inv.argv[0] if inv.argv else "ghdl",
            "argv": list(inv.argv),
            "replay_argv": list(inv.replay_argv),
            "invocation_index": inv.invocation_index,
            "source_files": list(inv.source_files),
            "include_dirs": list(inv.include_dirs),
        }
        for inv in inv_records
    ]
    return compare_vhdl_inputs(
        proposal_bindings,
        inv_dicts,
        proposal_include_dirs=proposal_include_dirs,
        proposal_work_library=proposal_work_library,
        proposal_standard=proposal_standard,
    )


def build_vhdl_compare_profile(
    repo_root: str,
    source_contract: Mapping,
    invocations,
) -> VhdlInputComparison:
    """Build a comparison profile from a source contract and invocation records.

    Extracts per-file library bindings from the CAPI 2 source contract and
    compares them against actual GHDL analyze argv from the invocations.

    Parameters
    ----------
    repo_root :
        Repository root path.
    source_contract :
        CAPI 2 source contract dict (``source_sets.vhdl``).
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects.

    Returns
    -------
    VhdlInputComparison
        Comparison result.
    """
    vhdl_section = source_contract.get("source_sets", {}).get("vhdl", {})
    default_library = vhdl_section.get("default_library", "work")
    overrides = vhdl_section.get("library_overrides", {})

    # Build proposal bindings from the contract.
    bindings: list[ProposalBinding] = []
    for path in vhdl_section.get("files", []):
        library = overrides.get(path, default_library)
        bindings.append(ProposalBinding(path=path, library=library))

    return compare_vhdl_inputs_from_records(
        bindings,
        invocations,
        proposal_include_dirs=(),
        proposal_work_library=default_library,
    )


def extract_ghdl_analyze_argv(invocations) -> list[dict]:
    """Extract structured analyze argv fields from invocation records.

    Parameters
    ----------
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects (dict or dataclass).

    Returns
    -------
    list[dict]
        List of dicts with keys: index, argv, replay_argv, source_files,
        include_dirs, work_library, standard, workdir.
    """
    inv_records = _capture_invocations_from_records(invocations)
    return [
        {
            "index": inv.invocation_index,
            "argv": list(inv.argv),
            "replay_argv": list(inv.replay_argv),
            "source_files": list(inv.source_files),
            "include_dirs": list(inv.include_dirs),
            "work_library": inv.work_library or "work",
            "standard": inv.standard,
            "workdir": inv.workdir,
        }
        for inv in inv_records
    ]


def compute_invocation_order(invocations) -> tuple[str, ...]:
    """Return the effective ordered file list from all analyze invocations.

    Files appear in the order they are first seen across invocations.

    Parameters
    ----------
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects (dict or dataclass).

    Returns
    -------
    tuple[str, ...]
        Ordered file list.
    """
    inv_records = _capture_invocations_from_records(invocations)
    seen: set[str] = set()
    ordered: list[str] = []
    for inv in inv_records:
        for fpath in inv.source_files:
            if fpath not in seen:
                seen.add(fpath)
                ordered.append(fpath)
    return tuple(ordered)


def detect_library_conflicts(
    proposal_bindings: Iterable[ProposalBinding],
    invocations,
) -> list[str]:
    """Detect files where proposal library differs from actual argv library.

    Parameters
    ----------
    proposal_bindings :
        Per-file library bindings from CAPI 2 or manifest selection.
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects (dict or dataclass).

    Returns
    -------
    list[str]
        File paths with library conflicts.
    """
    comparison = compare_vhdl_inputs_from_records(
        proposal_bindings, invocations)
    return list(conflict for conflict in comparison.conflicts)


def detect_missing_source_evidence(
    proposal_bindings: Iterable[ProposalBinding],
    invocations,
) -> list[str]:
    """Detect proposal files with no matching analyze evidence.

    Parameters
    ----------
    proposal_bindings :
        Per-file library bindings from CAPI 2 or manifest selection.
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects (dict or dataclass).

    Returns
    -------
    list[str]
        File paths absent from all analyze argv.
    """
    comparison = compare_vhdl_inputs_from_records(
        proposal_bindings, invocations)
    return list(missing for missing in comparison.unmatched_proposal)


def detect_unexpected_sources(
    proposal_bindings: Iterable[ProposalBinding],
    invocations,
) -> list[str]:
    """Detect files in analyze argv that are not in the proposal.

    Parameters
    ----------
    proposal_bindings :
        Per-file library bindings from CAPI 2 or manifest selection.
    invocations :
        Iterable of ``CandidateInvocationRecord`` objects (dict or dataclass).

    Returns
    -------
    list[str]
        File paths present in actual argv but absent from proposal.
    """
    comparison = compare_vhdl_inputs_from_records(
        proposal_bindings, invocations)
    return list(unexpected for unexpected in comparison.unmatched_actual)


__all__ = [
    "Provenance",
    "EvidenceStatus",
    "VhdlStandard",
    "VhdlFileEntry",
    "VhdlInvocation",
    "ProposalBinding",
    "FileComparison",
    "VhdlInputComparison",
    "compare_vhdl_inputs",
    "compare_vhdl_inputs_from_records",
    "build_vhdl_compare_profile",
    "extract_ghdl_analyze_argv",
    "compute_invocation_order",
    "detect_library_conflicts",
    "detect_missing_source_evidence",
    "detect_unexpected_sources",
]
