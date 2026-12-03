"""Phase 7E SV/Verilog effective-switch proposal helper.

Pure no-execution adapter that takes authored manifest/selected-plan include
dirs and defines plus a captured successful or failed Verilator invocation
and returns ordered observed source/include/define/language switches with
explicit provenance.

Provenance values
-----------------
* ``"authored_selection"`` – present in the manifest or selected plan.
* ``"discover_control"``   – injected by Discover's control logic (not the
  tool).
* ``"tool_default"``       – present in the captured Verilator argv and not
  attributable to authored or discover sources.
* ``"unknown"``            – no evidence (missing invocation or unknown flag).

Switch categories
-----------------
* ``"source_file"``  – a source file argument (``.sv``, ``.v``, ``.svh``,
  ``.vh``).
* ``"include_dir"``  – an include-directory argument (``-I<path>``).
* ``"define"``       – a preprocessor define (``-Dname`` or ``+define+...``).
* ``"language"``     – a language-version flag (``--language``, ``--std``).
* ``"other"``        – any other switch that the adapter recognises but does
  not classify above (e.g. ``--lint-only``, ``--top-module``, ``-Wno-*``).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# ---------------------------------------------------------------------------
# Regex helpers
# ---------------------------------------------------------------------------

# Matches Verilator include-dir arguments: -I<path>
_RE_INCLUDE = re.compile(r"^-I")

# Matches Verilator define arguments: -Dname or +define+name=value
_RE_DEFINE = re.compile(r"^(?:-D|\+define\+)")

# Matches language-version flags: --language or --std
_RE_LANGUAGE_FLAG = re.compile(r"^--(language|std)")

# Matches --language or --std followed by a separate value token
_RE_LANGUAGE_FLAG_NOVAL = re.compile(r"^--(language|std)$")

# Source-file extensions that Verilator accepts as compilation input
_SV_EXTENSIONS = {".sv", ".v", ".svh", ".vh"}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class SwitchRecord:
    """A single switch observed in a Verilator invocation with provenance.

    Attributes
    ----------
    switch : str
        The exact flag string as it appeared in the argv (evidence of the
        exact command executed — unmodified).
    origin : str
        One of ``"source_file"``, ``"include_dir"``, ``"define"``,
        ``"language"``, or ``"other"``.
    provenance : str
        One of ``"authored_selection"``, ``"discover_control"``,
        ``"tool_default"``, or ``"unknown"``.
    status : str
        One of ``"confirmed"``, ``"mismatch"``, ``"unsupported"``, or
        ``"unknown"``.
    evidence : str or None
        Optional free-text describing the evidence chain.
    """

    switch: str
    origin: str
    provenance: str
    status: str
    evidence: Optional[str] = None


@dataclass
class BuildSwitchRecord:
    """Aggregated view of all switches for a single invocation.

    Attributes
    ----------
    invocation_id : str
        The invocation's deterministic ID.
    outcome : str
        One of ``"success"``, ``"failure"``, ``"timeout"``, etc.
    switches : list[SwitchRecord]
        Ordered switch records preserving argv occurrence order.
    source_files : list[str]
        Source-file switches only, in order.
    include_dirs : list[str]
        Include-dir switches only, in order.
    defines : list[str]
        Define switches only, in order.
    language_flags : list[str]
        Language-version switches only, in order.
    unknown_switches : list[str]
        Switches whose provenance is ``"unknown"``.
    """

    invocation_id: str
    outcome: str
    switches: List[SwitchRecord] = field(default_factory=list)
    source_files: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    defines: List[str] = field(default_factory=list)
    language_flags: List[str] = field(default_factory=list)
    unknown_switches: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def classify_switch(
    argv: List[str],
    *,
    authored_include_dirs: Optional[Sequence[str]] = None,
    authored_defines: Optional[Sequence[str]] = None,
    authored_source_files: Optional[Sequence[str]] = None,
    discover_control_flags: Optional[Sequence[str]] = None,
) -> List[SwitchRecord]:
    """Classify every argv element into a SwitchRecord with provenance.

    Parameters
    ----------
    argv : list[str]
        The exact argument vector from a captured Verilator invocation.
    authored_include_dirs : sequence[str] | None
        Include directories declared in the manifest or selected plan.
    authored_defines : sequence[str] | None
        Defines declared in the manifest or selected plan (raw values such
        as ``"NAME=1"`` or ``"NAME"``).
    authored_source_files : sequence[str] | None
        Source files declared in the manifest or selected plan.
    discover_control_flags : sequence[str] | None
        Flags that Discover's control logic injects (e.g. ``"--lint-only"``,
        ``"--no-timing"``).  These get provenance ``"discover_control"``.

    Returns
    -------
    list[SwitchRecord]
        One record per argv element, in argv occurrence order.
    """
    authored_include_dirs = list(authored_include_dirs or [])
    authored_defines = list(authored_defines or [])
    authored_source_files = list(authored_source_files or [])
    discover_control_flags = list(discover_control_flags or [])

    # Build lookup sets for authored items.
    authored_include_set = set(authored_include_dirs)
    authored_source_set = set(authored_source_files)
    # For defines we match both "-Dname" and "+define+name" forms.
    authored_define_set: set[str] = set()
    for d in authored_defines:
        authored_define_set.add("-D" + d)
        authored_define_set.add("+define+" + d)

    # Track which authored items have been seen in argv.
    seen_includes: set[str] = set()
    seen_sources: set[str] = set()
    # Track define flags in both -D and +define+ forms.
    seen_defines: set[str] = set()
    seen_define_names: set[str] = set()

    records: List[SwitchRecord] = []

    i = 0
    while i < len(argv):
        arg = argv[i]

        # --- Language flags (may be --language VALUE or --language=VALUE) ---
        if _RE_LANGUAGE_FLAG_NOVAL.match(arg) and i + 1 < len(argv):
            # Two-token form: "--language 1800-2017"
            combined = f"{arg} {argv[i + 1]}"
            provenance = _determine_provenance(
                combined, authored_include_dirs, authored_defines,
                authored_source_files, discover_control_flags,
            )
            status = _determine_status(
                combined, provenance, authored_include_dirs,
                authored_defines, authored_source_files,
            )
            rec = SwitchRecord(
                switch=combined,
                origin="language",
                provenance=provenance,
                status=status,
                evidence=_evidence_text(combined, provenance, status,
                                         authored_include_dirs,
                                         authored_defines,
                                         authored_source_files),
            )
            records.append(rec)
            i += 2
            continue

        if _RE_LANGUAGE_FLAG_NOVAL.match(arg):
            # Standalone --language/--std with no value — treat as unknown.
            rec = SwitchRecord(
                switch=arg,
                origin="language",
                provenance="unknown",
                status="unknown",
                evidence="language flag without value; no evidence",
            )
            records.append(rec)
            i += 1
            continue

        if _RE_LANGUAGE_FLAG.match(arg):
            # --language=VALUE form (single token)
            provenance = _determine_provenance(
                arg, authored_include_dirs, authored_defines,
                authored_source_files, discover_control_flags,
            )
            status = _determine_status(
                arg, provenance, authored_include_dirs,
                authored_defines, authored_source_files,
            )
            rec = SwitchRecord(
                switch=arg,
                origin="language",
                provenance=provenance,
                status=status,
                evidence=_evidence_text(arg, provenance, status,
                                         authored_include_dirs,
                                         authored_defines,
                                         authored_source_files),
            )
            records.append(rec)
            i += 1
            continue

        # --- Include dirs (-I<path>) ---
        if _RE_INCLUDE.match(arg):
            include_path = arg[2:]
            seen_includes.add(include_path)
            provenance = _determine_provenance(
                include_path, authored_include_dirs, authored_defines,
                authored_source_files, discover_control_flags,
            )
            status = _determine_status(
                include_path, provenance, authored_include_dirs,
                authored_defines, authored_source_files,
            )
            rec = SwitchRecord(
                switch=arg,
                origin="include_dir",
                provenance=provenance,
                status=status,
                evidence=_evidence_text(
                    include_path, provenance, status,
                    authored_include_dirs, authored_defines,
                    authored_source_files),
            )
            records.append(rec)
            i += 1
            continue

        # --- Defines (-Dname or +define+name=value) ---
        if _RE_DEFINE.match(arg):
            seen_defines.add(arg)
            # Extract the define name for cross-form matching.
            define_name = arg.split("=", 1)[0]
            # For +define+NAME, the name is after "+define+"; for -DNAME, after "-D".
            if define_name.startswith("+define+"):
                define_name = define_name[len("+define+"):]
            else:
                define_name = define_name[2:]
            seen_define_names.add(define_name)
            provenance = _determine_provenance(
                arg, authored_include_dirs, authored_defines,
                authored_source_files, discover_control_flags,
            )
            status = _determine_status(
                arg, provenance, authored_include_dirs,
                authored_defines, authored_source_files,
            )
            rec = SwitchRecord(
                switch=arg,
                origin="define",
                provenance=provenance,
                status=status,
                evidence=_evidence_text(
                    arg, provenance, status,
                    authored_include_dirs, authored_defines,
                    authored_source_files),
            )
            records.append(rec)
            i += 1
            continue

        # --- Source files ---
        _, ext = os.path.splitext(arg)
        if ext in _SV_EXTENSIONS:
            seen_sources.add(arg)
            provenance = _determine_provenance(
                arg, authored_include_dirs, authored_defines,
                authored_source_files, discover_control_flags,
            )
            status = _determine_status(
                arg, provenance, authored_include_dirs,
                authored_defines, authored_source_files,
            )
            rec = SwitchRecord(
                switch=arg,
                origin="source_file",
                provenance=provenance,
                status=status,
                evidence=_evidence_text(
                    arg, provenance, status,
                    authored_include_dirs, authored_defines,
                    authored_source_files),
            )
            records.append(rec)
            i += 1
            continue

        # --- Everything else (other) ---
        provenance = _determine_provenance(
            arg, authored_include_dirs, authored_defines,
            authored_source_files, discover_control_flags,
        )
        status = _determine_status(
            arg, provenance, authored_include_dirs,
            authored_defines, authored_source_files,
        )
        rec = SwitchRecord(
            switch=arg,
            origin="other",
            provenance=provenance,
            status=status,
            evidence=_evidence_text(
                arg, provenance, status,
                authored_include_dirs, authored_defines,
                authored_source_files),
        )
        records.append(rec)
        i += 1

    # --- Post-processing: unmatched authored items become unknown ---
    for inc in authored_include_dirs:
        if inc not in seen_includes:
            records.append(SwitchRecord(
                switch=f"-I{inc}",
                origin="include_dir",
                provenance="unknown",
                status="unsupported",
                evidence=f"authored include dir not found in argv",
            ))

    for src in authored_source_files:
        if src not in seen_sources:
            records.append(SwitchRecord(
                switch=src,
                origin="source_file",
                provenance="unknown",
                status="unsupported",
                evidence=f"authored source file not found in argv",
            ))

    for d in authored_defines:
        # Check both -D and +define+ forms.
        d_flag_dash = "-D" + d
        d_flag_plus = "+define+" + d
        if d_flag_dash not in seen_defines and d_flag_plus not in seen_defines:
            # Check by name for cross-form matching.
            define_name = d.split("=", 1)[0]
            if define_name not in seen_define_names:
                records.append(SwitchRecord(
                    switch=d_flag_dash,
                    origin="define",
                    provenance="unknown",
                    status="unsupported",
                    evidence=f"authored define not found in argv",
                ))

    return records


def aggregate_switches(
    records: List[SwitchRecord],
    invocation_id: str = "",
    outcome: str = "skipped",
) -> BuildSwitchRecord:
    """Group SwitchRecords into a BuildSwitchRecord.

    Parameters
    ----------
    records : list[SwitchRecord]
        Output of :func:`classify_switch`.
    invocation_id : str
        The invocation's deterministic ID.
    outcome : str
        The invocation outcome (success, failure, etc.).

    Returns
    -------
    BuildSwitchRecord
        Aggregated view with typed lists.
    """
    bs = BuildSwitchRecord(
        invocation_id=invocation_id,
        outcome=outcome,
        switches=records,
    )
    for rec in records:
        if rec.origin == "source_file":
            bs.source_files.append(rec.switch)
        elif rec.origin == "include_dir":
            bs.include_dirs.append(rec.switch)
        elif rec.origin == "define":
            bs.defines.append(rec.switch)
        elif rec.origin == "language":
            bs.language_flags.append(rec.switch)
        if rec.provenance == "unknown":
            bs.unknown_switches.append(rec.switch)
    return bs


def analyse_invocation(
    invocation: Any,
    *,
    authored_include_dirs: Optional[Sequence[str]] = None,
    authored_defines: Optional[Sequence[str]] = None,
    authored_source_files: Optional[Sequence[str]] = None,
    discover_control_flags: Optional[Sequence[str]] = None,
) -> BuildSwitchRecord:
    """Analyse a single :class:`~processor_discover.core.api.CandidateInvocationRecord`.

    This is the primary entry point.  It extracts the argv and outcome from
    the invocation object (or dict) and delegates to
    :func:`classify_switch` / :func:`aggregate_switches`.

    Parameters
    ----------
    invocation : CandidateInvocationRecord | dict
        A captured invocation.  Supports both the dataclass and a plain
        dict with matching keys.
    authored_include_dirs : sequence[str] | None
        Include directories from the manifest / selected plan.
    authored_defines : sequence[str] | None
        Defines from the manifest / selected plan.
    authored_source_files : sequence[str] | None
        Source files from the manifest / selected plan.
    discover_control_flags : sequence[str] | None
        Flags injected by Discover's control logic.

    Returns
    -------
    BuildSwitchRecord
        Aggregated switch view with provenance.
    """
    if isinstance(invocation, dict):
        argv = invocation.get("argv", [])
        invocation_id = invocation.get("invocation_id", "")
        outcome = invocation.get("outcome", "skipped")
    else:
        argv = list(invocation.argv)
        invocation_id = getattr(invocation, "invocation_id", "")
        outcome = getattr(invocation, "outcome", "skipped")

    records = classify_switch(
        argv,
        authored_include_dirs=authored_include_dirs,
        authored_defines=authored_defines,
        authored_source_files=authored_source_files,
        discover_control_flags=discover_control_flags,
    )
    return aggregate_switches(records, invocation_id=invocation_id, outcome=outcome)


def analyse_invocations(
    invocations: Sequence[Any],
    *,
    authored_include_dirs: Optional[Sequence[str]] = None,
    authored_defines: Optional[Sequence[str]] = None,
    authored_source_files: Optional[Sequence[str]] = None,
    discover_control_flags: Optional[Sequence[str]] = None,
) -> List[BuildSwitchRecord]:
    """Analyse a sequence of invocations.

    Parameters
    ----------
    invocations : sequence
        Sequence of :class:`~processor_discover.core.api.CandidateInvocationRecord`
        or dict objects.
    **kwargs
        Passed through to :func:`analyse_invocation`.

    Returns
    -------
    list[BuildSwitchRecord]
        One record per invocation, in order.
    """
    return [
        analyse_invocation(inv,
                           authored_include_dirs=authored_include_dirs,
                           authored_defines=authored_defines,
                           authored_source_files=authored_source_files,
                           discover_control_flags=discover_control_flags)
        for inv in invocations
    ]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _determine_provenance(
    value: str,
    authored_include_dirs: Sequence[str],
    authored_defines: Sequence[str],
    authored_source_files: Sequence[str],
    discover_control_flags: Sequence[str],
) -> str:
    """Return the provenance for a single argv element."""
    # Check authored sources
    if value in authored_source_files:
        return "authored_selection"
    # Check authored include dirs (value is the path after -I)
    if value in authored_include_dirs:
        return "authored_selection"
    # Check authored defines (value is the full -D or +define+ flag)
    if value in authored_defines:
        return "authored_selection"
    # Check discover control flags
    if value in discover_control_flags:
        return "discover_control"

    # If value is a define flag, check if the define name matches
    define_match = _RE_DEFINE.match(value)
    if define_match:
        for d in authored_defines:
            # Check both -D and +define+ forms
            if value == "-D" + d or value == "+define+" + d:
                return "authored_selection"
            # Also check without value for bare defines
            if d and "=" not in d:
                define_name = value.split("+", 1)[-1].split("=", 1)[0]
                if define_name == d:
                    return "authored_selection"

    # Check include dir prefix match
    if _RE_INCLUDE.match(value):
        include_path = value[2:]
        for inc in authored_include_dirs:
            if include_path == inc:
                return "authored_selection"

    # Check language flag value (both combined "--language VALUE" and standalone)
    lang_match = _RE_LANGUAGE_FLAG_NOVAL.match(value)
    if lang_match:
        # --language/--std alone is typically discover_control
        return "discover_control"
    # Combined form "--language VALUE" — check if the flag part is discover_control
    lang_combined = _RE_LANGUAGE_FLAG.match(value)
    if lang_combined:
        flag_part = value.split()[0] if " " in value else value
        if flag_part in discover_control_flags:
            return "discover_control"
        # Any --language or --std flag is a discover control concept
        return "discover_control"

    # Not attributable to authored or discover — tool_default
    return "tool_default"


def _determine_status(
    value: str,
    provenance: str,
    authored_include_dirs: Sequence[str],
    authored_defines: Sequence[str],
    authored_source_files: Sequence[str],
) -> str:
    """Return the status for a single argv element."""
    if provenance == "authored_selection":
        return "confirmed"
    if provenance == "discover_control":
        return "confirmed"
    if provenance == "tool_default":
        return "confirmed"
    # unknown provenance
    return "unknown"


def _evidence_text(
    value: str,
    provenance: str,
    status: str,
    authored_include_dirs: Sequence[str],
    authored_defines: Sequence[str],
    authored_source_files: Sequence[str],
) -> Optional[str]:
    """Build a short evidence description."""
    if provenance == "authored_selection":
        if value in authored_source_files:
            return f"authored source file in manifest/selected plan"
        if value in authored_include_dirs:
            return f"authored include dir in manifest/selected plan"
        if value in authored_defines:
            return f"authored define in manifest/selected plan"
        return "authored selection confirmed in argv"
    if provenance == "discover_control":
        return "Discover control flag"
    if provenance == "tool_default":
        return "Present in Verilator argv; not attributable to authored or discover sources"
    return "No evidence; flag origin unclear"
