"""Pure Phase 7E comparison of ordered VHDL proposals with captured GHDL analyze argv.

No commands are executed. Only .vhd/.vhdl argv tokens count as source files;
unrecognized switches and positional tokens remain visible as unknown evidence.
The caller supplies an already selected source order. This module does not infer
consumer order or insert search_paths into a neutral proposal.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional


class Provenance(str):
    AUTHORED = "authored"
    DISCOVER = "discover"
    TOOL = "tool"
    UNKNOWN = "unknown"


class EvidenceStatus(str):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"
    DUPLICATE = "duplicate"
    MISSING = "missing"


class VhdlStandard(str):
    VHDL2008 = "08"
    VHDL2002 = "02"
    VHDL93 = "93"


@dataclass(frozen=True)
class VhdlFileEntry:
    path: str
    library: str
    provenance: Provenance
    standard: Optional[str] = None
    include_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class VhdlInvocation:
    """One analyze record; argv is preserved verbatim, including unknown switches."""
    invocation_index: int
    argv: tuple[str, ...]
    replay_argv: tuple[str, ...]
    source_files: tuple[str, ...]
    include_dirs: tuple[str, ...]
    work_library: Optional[str]
    standard: Optional[str]
    workdir: Optional[str]
    unknown_flags: tuple[str, ...] = ()
    captured: bool = True
    succeeded: bool = True


@dataclass(frozen=True)
class ProposalBinding:
    path: str
    library: str
    provenance: Provenance = Provenance.AUTHORED


@dataclass(frozen=True)
class FileComparison:
    path: str
    proposal_library: Optional[str]
    actual_library: Optional[str]
    proposal_provenance: Provenance
    actual_provenance: Provenance
    status: EvidenceStatus
    reason: str


@dataclass(frozen=True)
class VhdlInputComparison:
    """Occurrence-preserving comparison; status is never supported with issues."""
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
    issues: tuple[str, ...] = ()
    status: EvidenceStatus = EvidenceStatus.UNKNOWN


def _extract_argv_fields(argv: tuple[str, ...]) -> dict:
    """Parse only explicit GHDL analyze syntax and VHDL source suffixes.

    Include paths retain their argv spelling and occurrence order. An unknown
    option is never promoted to a source, even when it precedes one.
    """
    files: list[str] = []
    includes: list[str] = []
    unknown: list[str] = []
    libraries: list[str] = []
    standards: list[str] = []
    workdirs: list[str] = []
    for arg in (argv[2:] if len(argv) >= 2 and argv[1] == "-a" else ()):
        if arg.startswith("--work=") and arg[7:]:
            libraries.append(arg[7:])
        elif arg.startswith("--std=") and arg[6:]:
            standards.append(arg[6:])
        elif arg.startswith("--workdir=") and arg[10:]:
            workdirs.append(arg[10:])
        elif (arg.startswith("-I") or arg.startswith("-P")) and len(arg) > 2:
            includes.append(arg)
        elif arg.lower().endswith((".vhd", ".vhdl")) and not arg.startswith("-"):
            files.append(arg)
        else:
            unknown.append(arg)
    # Repeated scalar flags are ambiguous even if the repeated value is equal.
    for name, values in (("--work", libraries), ("--std", standards), ("--workdir", workdirs)):
        if len(values) > 1:
            unknown.append(f"repeated {name}")
    return {
        "source_files": tuple(files), "include_dirs": tuple(includes),
        "work_library": libraries[0] if len(libraries) == 1 else None,
        "standard": standards[0] if len(standards) == 1 else None,
        "workdir": workdirs[0] if len(workdirs) == 1 else None,
        "unknown_flags": tuple(unknown),
    }


def _value(record, key, default=None):
    return record.get(key, default) if isinstance(record, Mapping) else getattr(record, key, default)


def _capture_invocations(records: Iterable) -> tuple[VhdlInvocation, ...]:
    result = []
    for record in records:
        argv = tuple(_value(record, "argv") or ())
        command = _value(record, "command")
        if command != "ghdl" or len(argv) < 2 or argv[1] != "-a":
            continue
        fields = _extract_argv_fields(argv)
        outcome = _value(record, "outcome")
        exit_code = _value(record, "exit_code")
        result.append(VhdlInvocation(
            invocation_index=_value(record, "invocation_index", 0),
            argv=argv, replay_argv=tuple(_value(record, "replay_argv") or ()),
            source_files=fields["source_files"], include_dirs=fields["include_dirs"],
            work_library=fields["work_library"], standard=fields["standard"],
            workdir=fields["workdir"], unknown_flags=fields["unknown_flags"],
            captured=bool(argv),
            succeeded=exit_code == 0 and outcome in (None, "success"),
        ))
    return tuple(result)


def compare_vhdl_inputs(
    proposal_bindings: Iterable[ProposalBinding], actual_invocations: Iterable,
    *, proposal_include_dirs: Optional[Iterable[str]] = None,
    proposal_work_library: Optional[str] = None,
    proposal_standard: Optional[str] = None,
) -> VhdlInputComparison:
    """Compare selected ordered bindings with captured analyze invocations.

    A supplied include or standard proposal is checked at every invocation
    boundary. Unspecified dimensions remain unknown, not silently equal.
    No invocation, failed capture, unknown flag, or mismatch can yield an
    overall supported status. Repeated source occurrences are retained.
    """
    bindings = tuple(proposal_bindings)
    proposal_files = tuple(b.path for b in bindings)
    proposal_includes = tuple(proposal_include_dirs or ())
    invocations = _capture_invocations(actual_invocations)
    actual_occurrences = [(path, inv) for inv in invocations for path in inv.source_files]
    actual_files = tuple(path for path, _ in actual_occurrences)
    actual_includes = tuple(d for inv in invocations for d in inv.include_dirs)
    issues: list[str] = []
    if not invocations:
        issues.append("no captured GHDL analyze invocation")
    for inv in invocations:
        if not inv.succeeded:
            issues.append(f"invocation {inv.invocation_index}: failed or unavailable analyze result")
        for flag in inv.unknown_flags:
            issues.append(f"invocation {inv.invocation_index}: unknown argv token {flag}")
        if proposal_include_dirs is not None and inv.include_dirs != proposal_includes:
            issues.append(f"invocation {inv.invocation_index}: include order/membership mismatch")
        if proposal_standard is not None and inv.standard != proposal_standard:
            issues.append(f"invocation {inv.invocation_index}: standard mismatch")
    if proposal_files != actual_files:
        issues.append("source occurrence/order mismatch")
    if len(bindings) != len(set(proposal_files)):
        issues.append("duplicate proposal source occurrence")
    if len(actual_files) != len(set(actual_files)):
        issues.append("duplicate actual source occurrence")

    proposal_counts = Counter(proposal_files)
    actual_counts = Counter(actual_files)
    remaining_actual = Counter(actual_files)
    unmatched_proposal_list = []
    for path in proposal_files:
        if remaining_actual[path]:
            remaining_actual[path] -= 1
        else:
            unmatched_proposal_list.append(path)
    unmatched_proposal = tuple(unmatched_proposal_list)
    remaining_proposal = Counter(proposal_files)
    unmatched_actual_list = []
    for path in actual_files:
        if remaining_proposal[path]:
            remaining_proposal[path] -= 1
        else:
            unmatched_actual_list.append(path)
    unmatched_actual = tuple(unmatched_actual_list)

    comparisons: list[FileComparison] = []
    conflicts: list[str] = []
    available = bool(invocations) and all(inv.succeeded for inv in invocations)
    actual_by_path: dict[str, list[VhdlInvocation]] = {}
    for path, inv in actual_occurrences:
        actual_by_path.setdefault(path, []).append(inv)
    seen_proposal: Counter[str] = Counter()
    for index, binding in enumerate(bindings):
        occurrence_index = seen_proposal[binding.path]
        seen_proposal[binding.path] += 1
        matched = actual_by_path.get(binding.path, ())
        inv = matched[occurrence_index] if occurrence_index < len(matched) else None
        actual_path = actual_occurrences[index][0] if index < len(actual_occurrences) else None
        actual_library = (inv.work_library or "work") if inv else None
        if inv and binding.library != actual_library:
            conflicts.append(binding.path)
            issues.append(f"library mismatch: {binding.path}: proposal={binding.library}, actual={actual_library}")
        if not available:
            status, reason = EvidenceStatus.UNKNOWN, "analyze evidence unavailable"
        elif inv is None:
            status, reason = EvidenceStatus.MISSING, "no analyze evidence for proposal source occurrence"
        elif actual_path != binding.path:
            status, reason = EvidenceStatus.UNSUPPORTED, f"source order mismatch: actual={actual_path}"
        elif binding.library != actual_library:
            status, reason = EvidenceStatus.UNSUPPORTED, f"library mismatch: proposal={binding.library}, actual={actual_library}"
        elif inv.unknown_flags:
            status, reason = EvidenceStatus.UNKNOWN, "unknown analyze argv flags"
        elif proposal_include_dirs is not None and inv.include_dirs != proposal_includes:
            status, reason = EvidenceStatus.UNSUPPORTED, "include order/membership mismatch"
        elif proposal_standard is not None and inv.standard != proposal_standard:
            status, reason = EvidenceStatus.UNSUPPORTED, "standard mismatch"
        elif proposal_counts[binding.path] > 1 or actual_counts[binding.path] > 1:
            status, reason = EvidenceStatus.DUPLICATE, "duplicate source occurrence"
        else:
            status, reason = EvidenceStatus.SUPPORTED, ""
        comparisons.append(FileComparison(binding.path, binding.library, actual_library,
            binding.provenance, Provenance.TOOL if inv and available else Provenance.UNKNOWN,
            status, reason))
    for path in unmatched_actual:
        inv = next(i for p, i in actual_occurrences if p == path)
        comparisons.append(FileComparison(path, None, inv.work_library or "work",
            Provenance.UNKNOWN, Provenance.TOOL if available else Provenance.UNKNOWN,
            EvidenceStatus.UNKNOWN, "source occurrence not in proposal"))

    standards = tuple(inv.standard for inv in invocations)
    libraries = tuple(inv.work_library or "work" for inv in invocations)
    if len(set(standards)) > 1:
        issues.append("standard differs across analyze invocations")
    if proposal_work_library is not None and all(b.library == proposal_work_library for b in bindings):
        if any(lib != proposal_work_library for lib in libraries):
            issues.append("work library mismatch")
    if proposal_include_dirs is None:
        issues.append("include proposal unavailable")
    if proposal_standard is None:
        issues.append("standard proposal unavailable")
    if available and (
        any(c.status in (EvidenceStatus.UNSUPPORTED, EvidenceStatus.DUPLICATE,
                         EvidenceStatus.MISSING) for c in comparisons)
        or any("mismatch" in issue or "duplicate" in issue for issue in issues)
    ):
        overall = EvidenceStatus.UNSUPPORTED
    elif (not available or proposal_include_dirs is None or proposal_standard is None
          or issues or any(c.status != EvidenceStatus.SUPPORTED for c in comparisons)):
        overall = EvidenceStatus.UNKNOWN
    else:
        overall = EvidenceStatus.SUPPORTED
    return VhdlInputComparison(proposal_files, actual_files, tuple(comparisons),
        proposal_includes, actual_includes, proposal_standard,
        standards[0] if standards and len(set(standards)) == 1 else None,
        proposal_work_library, libraries[0] if libraries and len(set(libraries)) == 1 else None,
        invocations, unmatched_proposal, unmatched_actual, tuple(conflicts), tuple(issues), overall)


def compare_vhdl_inputs_from_records(proposal_bindings: Iterable[ProposalBinding], invocations: Iterable, **kwargs) -> VhdlInputComparison:
    """Accept dict or CandidateInvocationRecord objects without dropping outcome."""
    return compare_vhdl_inputs(proposal_bindings, invocations, **kwargs)


def build_vhdl_compare_profile(repo_root: str, source_contract: Mapping, invocations: Iterable) -> VhdlInputComparison:
    """Compare the ordered CAPI VHDL source set; repo_root is reserved for API compatibility."""
    vhdl = source_contract.get("source_sets", {}).get("vhdl", {})
    default = vhdl.get("default_library", "work")
    overrides = vhdl.get("library_overrides", {})
    bindings = (ProposalBinding(path, overrides.get(path, default)) for path in vhdl.get("files", ()))
    return compare_vhdl_inputs(
        bindings, invocations,
        proposal_include_dirs=vhdl.get("include_dirs"),
        proposal_standard=vhdl.get("standard"),
        proposal_work_library=default,
    )


def extract_ghdl_analyze_argv(invocations: Iterable) -> list[dict]:
    """Return verbatim argv and parsed fields, including unknown token evidence."""
    return [dict(index=i.invocation_index, argv=list(i.argv), replay_argv=list(i.replay_argv),
        source_files=list(i.source_files), include_dirs=list(i.include_dirs),
        work_library=i.work_library or "work", standard=i.standard, workdir=i.workdir,
        unknown_flags=list(i.unknown_flags), succeeded=i.succeeded)
        for i in _capture_invocations(invocations)]


def compute_invocation_order(invocations: Iterable) -> tuple[str, ...]:
    """Return all captured source occurrences in invocation and argv order."""
    return tuple(path for i in _capture_invocations(invocations) for path in i.source_files)


def detect_library_conflicts(proposal_bindings: Iterable[ProposalBinding], invocations: Iterable) -> list[str]:
    return list(compare_vhdl_inputs(proposal_bindings, invocations).conflicts)


def detect_missing_source_evidence(proposal_bindings: Iterable[ProposalBinding], invocations: Iterable) -> list[str]:
    return list(compare_vhdl_inputs(proposal_bindings, invocations).unmatched_proposal)


def detect_unexpected_sources(proposal_bindings: Iterable[ProposalBinding], invocations: Iterable) -> list[str]:
    return list(compare_vhdl_inputs(proposal_bindings, invocations).unmatched_actual)


__all__ = ["Provenance", "EvidenceStatus", "VhdlStandard", "VhdlFileEntry",
    "VhdlInvocation", "ProposalBinding", "FileComparison", "VhdlInputComparison",
    "compare_vhdl_inputs", "compare_vhdl_inputs_from_records", "build_vhdl_compare_profile",
    "extract_ghdl_analyze_argv", "compute_invocation_order", "detect_library_conflicts",
    "detect_missing_source_evidence", "detect_unexpected_sources"]
