"""Phase 7E — Pure no-execution VHDL effective-input comparison helper tests.

Focused tests covering:
  - Package in special library, top in work library
  - Ordered analyze argv preservation
  - Conflicting library between proposal and actual
  - Missing source evidence (proposal file not in actual argv)
  - Unknown standard (no --std flag in actual argv)
  - No invocation (empty invocations list)
  - Duplicate source files in actual argv
  - Unexpected sources (actual file not in proposal)
  - Multiple analyze invocations
  - Include directory capture
"""

from pathlib import Path

import pytest

from processor_discover.core.phase7_vhdl_inputs import (
    EvidenceStatus,
    FileComparison,
    Provenance,
    ProposalBinding,
    VhdlInputComparison,
    VhdlInvocation,
    build_vhdl_compare_profile,
    compare_vhdl_inputs,
    compare_vhdl_inputs_from_records,
    compute_invocation_order,
    detect_library_conflicts,
    detect_missing_source_evidence,
    detect_unexpected_sources,
    extract_ghdl_analyze_argv,
)


# ---------------------------------------------------------------------------
# Fixtures — mock invocation records (dict form)
# ---------------------------------------------------------------------------


def _make_invocation(
    index: int,
    source_files: list[str],
    *,
    include_dirs: list[str] = None,
    work_library: str = "work",
    standard: str = "08",
    workdir: str = "/tmp/ghdl_work_abc",
) -> dict:
    """Create a mock CandidateInvocationRecord dict for a GHDL analyze call.

    Note: *include_dirs* is passed as the dict field (not re-parsed from argv).
    The argv is built separately with -I flags included in argv only.
    """
    argv = ["ghdl", "-a", f"--std={standard}", f"--workdir={workdir}"]
    if work_library and work_library != "work":
        argv.append(f"--work={work_library}")
    if include_dirs:
        for d in include_dirs:
            argv.append(d)
    argv.extend(source_files)
    replay_argv = [arg if not arg.startswith("--workdir=") else "--workdir=__WORKDIR__"
                   for arg in argv]
    return {
        "command": "ghdl",
        "argv": argv,
        "replay_argv": replay_argv,
        "invocation_index": index,
        "source_files": source_files,
        "include_dirs": include_dirs or [],
        "exit_code": 0,
        "outcome": "success",
        "raw_log": "",
    }


def _make_invocation_no_std(
    index: int,
    source_files: list[str],
    *,
    work_library: str = "work",
) -> dict:
    """Create a mock GHDL analyze call without --std flag."""
    argv = ["ghdl", "-a"]
    if work_library and work_library != "work":
        argv.append(f"--work={work_library}")
    argv.extend(source_files)
    replay_argv = list(argv)
    return {
        "command": "ghdl",
        "argv": argv,
        "replay_argv": replay_argv,
        "invocation_index": index,
        "source_files": source_files,
        "include_dirs": [],
        "exit_code": 0,
        "outcome": "success",
        "raw_log": "",
    }


# ---------------------------------------------------------------------------
# Tests — package in special, top in work
# ---------------------------------------------------------------------------


def test_package_in_special_top_in_work():
    """Package bound to special library, top entity in work library."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], work_library="special"),
        _make_invocation(2, ["top.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert len(result.file_comparisons) == 2
    # Package: proposal=special, actual=special → SUPPORTED
    pkg_comp = result.file_comparisons[0]
    assert pkg_comp.path == "pkg.vhd"
    assert pkg_comp.proposal_library == "special"
    assert pkg_comp.actual_library == "special"
    assert pkg_comp.status == EvidenceStatus.SUPPORTED
    assert pkg_comp.proposal_provenance == Provenance.AUTHORED
    assert pkg_comp.actual_provenance == Provenance.TOOL

    # Top: proposal=work, actual=work → SUPPORTED
    top_comp = result.file_comparisons[1]
    assert top_comp.path == "top.vhd"
    assert top_comp.proposal_library == "work"
    assert top_comp.actual_library == "work"
    assert top_comp.status == EvidenceStatus.SUPPORTED

    assert result.conflicts == ()
    assert result.unmatched_proposal == ()
    assert result.unmatched_actual == ()


def test_package_in_special_top_in_work_with_include_dirs():
    """Package in special library with include directories captured."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], include_dirs=["-Irtl/inc", "-Irtl/inc2"],
                         work_library="special"),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert len(result.file_comparisons) == 1
    assert result.file_comparisons[0].status == EvidenceStatus.SUPPORTED
    assert result.actual_include_dirs == ("-Irtl/inc", "-Irtl/inc2")
    assert result.actual_work_library == "special"


# ---------------------------------------------------------------------------
# Tests — ordered analyze argv
# ---------------------------------------------------------------------------


def test_ordered_analyze_argv_preserved():
    """File order in proposal is preserved and compared against actual order."""
    bindings = [
        ProposalBinding(path="a.vhd", library="work"),
        ProposalBinding(path="b.vhd", library="work"),
        ProposalBinding(path="c.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["a.vhd", "b.vhd", "c.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert result.proposal_files == ("a.vhd", "b.vhd", "c.vhd")
    assert result.actual_files == ("a.vhd", "b.vhd", "c.vhd")
    assert all(fc.status == EvidenceStatus.SUPPORTED for fc in result.file_comparisons)
    assert result.unmatched_proposal == ()
    assert result.unmatched_actual == ()


def test_ordered_analyze_argv_different_order():
    """Different order between proposal and actual is still matched by path."""
    bindings = [
        ProposalBinding(path="a.vhd", library="work"),
        ProposalBinding(path="b.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["b.vhd", "a.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    # Files match by path, order difference is not a conflict (library is same)
    assert len(result.file_comparisons) == 2
    assert all(fc.status == EvidenceStatus.SUPPORTED for fc in result.file_comparisons)
    assert result.unmatched_proposal == ()
    assert result.unmatched_actual == ()


# ---------------------------------------------------------------------------
# Tests — conflicting library
# ---------------------------------------------------------------------------


def test_conflicting_library():
    """Library mismatch between proposal and actual is reported as UNSUPPORTED."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    # Actual: pkg.vhd is in work, not special
    invocations = [
        _make_invocation(1, ["pkg.vhd"], work_library="work"),
        _make_invocation(2, ["top.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    pkg_comp = result.file_comparisons[0]
    assert pkg_comp.path == "pkg.vhd"
    assert pkg_comp.proposal_library == "special"
    assert pkg_comp.actual_library == "work"
    assert pkg_comp.status == EvidenceStatus.UNSUPPORTED
    assert "library mismatch" in pkg_comp.reason

    assert result.conflicts == ("pkg.vhd",)


def test_multiple_library_conflicts():
    """Multiple files with library conflicts are all reported."""
    bindings = [
        ProposalBinding(path="a.vhd", library="lib_a"),
        ProposalBinding(path="b.vhd", library="lib_b"),
        ProposalBinding(path="c.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["a.vhd", "b.vhd"], work_library="work"),
        _make_invocation(2, ["c.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert len(result.conflicts) == 2
    assert "a.vhd" in result.conflicts
    assert "b.vhd" in result.conflicts


# ---------------------------------------------------------------------------
# Tests — missing source evidence
# ---------------------------------------------------------------------------


def test_missing_source_evidence():
    """Proposal file absent from actual argv is MISSING."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
        ProposalBinding(path="missing.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    missing_comp = result.file_comparisons[1]
    assert missing_comp.path == "missing.vhd"
    assert missing_comp.actual_library is None
    assert missing_comp.status == EvidenceStatus.MISSING
    assert "no analyze evidence" in missing_comp.reason
    assert missing_comp.actual_provenance == Provenance.UNKNOWN

    assert result.unmatched_proposal == ("missing.vhd",)


def test_all_sources_present():
    """When all proposal files have evidence, no unmatched entries."""
    bindings = [
        ProposalBinding(path="a.vhd", library="work"),
        ProposalBinding(path="b.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["a.vhd", "b.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert result.unmatched_proposal == ()
    assert result.unmatched_actual == ()


# ---------------------------------------------------------------------------
# Tests — unknown standard
# ---------------------------------------------------------------------------


def test_unknown_standard_no_std_flag():
    """When actual argv has no --std flag, standard is unknown."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation_no_std(1, ["pkg.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert result.actual_standard is None
    # pkg.vhd is in both proposal and actual → SUPPORTED
    assert result.file_comparisons[0].status == EvidenceStatus.SUPPORTED


def test_standard_mismatch_between_proposal_and_actual():
    """Proposal specifies a standard but actual argv differs."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], standard="93"),
    ]

    result = compare_vhdl_inputs(
        bindings, invocations,
        proposal_standard="08",
    )

    assert result.proposal_standard == "08"
    assert result.actual_standard == "93"


# ---------------------------------------------------------------------------
# Tests — no invocation
# ---------------------------------------------------------------------------


def test_no_invocation():
    """Empty invocations list: all proposal files are MISSING."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
        ProposalBinding(path="top.vhd", library="work"),
    ]

    result = compare_vhdl_inputs(bindings, [])

    assert result.actual_files == ()
    assert result.invocations == ()
    assert len(result.file_comparisons) == 2
    assert all(fc.status == EvidenceStatus.MISSING for fc in result.file_comparisons)
    assert result.unmatched_proposal == ("pkg.vhd", "top.vhd")
    assert result.unmatched_actual == ()


def test_no_invocation_empty_proposal():
    """Empty proposal with no invocations: no comparisons needed."""
    result = compare_vhdl_inputs([], [])

    assert result.proposal_files == ()
    assert result.actual_files == ()
    assert result.file_comparisons == ()
    assert result.unmatched_proposal == ()
    assert result.unmatched_actual == ()


# ---------------------------------------------------------------------------
# Tests — duplicate source files
# ---------------------------------------------------------------------------


def test_duplicate_source_in_actual_argv():
    """Duplicate file in actual argv is reported as DUPLICATE."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd", "pkg.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    # First occurrence: SUPPORTED (matched against proposal)
    assert result.file_comparisons[0].status == EvidenceStatus.SUPPORTED
    # Second occurrence: DUPLICATE
    assert result.file_comparisons[1].status == EvidenceStatus.DUPLICATE
    assert "duplicate" in result.file_comparisons[1].reason


# ---------------------------------------------------------------------------
# Tests — unexpected sources (actual not in proposal)
# ---------------------------------------------------------------------------


def test_unexpected_source_in_actual():
    """File in actual argv but not in proposal is UNKNOWN."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd", "extra.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    extra_comp = result.file_comparisons[1]
    assert extra_comp.path == "extra.vhd"
    assert extra_comp.proposal_library is None
    assert extra_comp.status == EvidenceStatus.UNKNOWN
    assert "not in proposal" in extra_comp.reason
    assert result.unmatched_actual == ("extra.vhd",)


# ---------------------------------------------------------------------------
# Tests — multiple analyze invocations
# ---------------------------------------------------------------------------


def test_multiple_analyze_invocations():
    """Multiple analyze invocations are all captured and merged."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], work_library="special"),
        _make_invocation(2, ["top.vhd"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert len(result.invocations) == 2
    assert result.invocations[0].invocation_index == 1
    assert result.invocations[1].invocation_index == 2
    assert result.actual_files == ("pkg.vhd", "top.vhd")
    assert all(fc.status == EvidenceStatus.SUPPORTED for fc in result.file_comparisons)


def test_multiple_analyze_invocations_include_dirs_merged():
    """Include directories from multiple invocations are merged."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], include_dirs=["-Irtl/inc"]),
        _make_invocation(2, ["pkg.vhd"], include_dirs=["-Irtl/inc", "-Irtl/inc2"]),
    ]

    result = compare_vhdl_inputs(bindings, invocations)

    assert result.actual_include_dirs == ("-Irtl/inc", "-Irtl/inc2")


# ---------------------------------------------------------------------------
# Tests — extract_ghdl_analyze_argv
# ---------------------------------------------------------------------------


def test_extract_ghdl_analyze_argv():
    """Extract structured fields from analyze argv."""
    invocations = [
        _make_invocation(1, ["pkg.vhd", "top.vhd"], include_dirs=["-Irtl/inc"],
                         work_library="work", standard="08"),
    ]

    result = extract_ghdl_analyze_argv(invocations)

    assert len(result) == 1
    entry = result[0]
    assert entry["index"] == 1
    assert entry["source_files"] == ["pkg.vhd", "top.vhd"]
    assert entry["include_dirs"] == ["-Irtl/inc"]
    assert entry["work_library"] == "work"
    assert entry["standard"] == "08"
    assert entry["workdir"] == "/tmp/ghdl_work_abc"


def test_extract_ghdl_analyze_argv_non_ghdl_skipped():
    """Non-GHDL invocations are skipped."""
    invocations = [
        {"command": "verilator", "argv": ["verilator", "--lint", "top.v"],
         "replay_argv": ["verilator", "--lint", "top.v"],
         "invocation_index": 0, "source_files": [], "include_dirs": []},
        {"command": "ghdl", "argv": ["ghdl", "-e", "top"],
         "replay_argv": ["ghdl", "-e", "top"],
         "invocation_index": 1, "source_files": [], "include_dirs": []},
    ]

    result = extract_ghdl_analyze_argv(invocations)
    assert len(result) == 0  # -e is not -a


def test_extract_ghdl_analyze_argv_empty():
    """Empty invocations list returns empty result."""
    assert extract_ghdl_analyze_argv([]) == []


# ---------------------------------------------------------------------------
# Tests — compute_invocation_order
# ---------------------------------------------------------------------------


def test_compute_invocation_order():
    """Effective order is first-seen across invocations."""
    invocations = [
        _make_invocation(1, ["a.vhd", "b.vhd"]),
        _make_invocation(2, ["b.vhd", "c.vhd"]),
    ]

    result = compute_invocation_order(invocations)

    assert result == ("a.vhd", "b.vhd", "c.vhd")


def test_compute_invocation_order_empty():
    """Empty invocations returns empty tuple."""
    assert compute_invocation_order([]) == ()


# ---------------------------------------------------------------------------
# Tests — detect_library_conflicts
# ---------------------------------------------------------------------------


def test_detect_library_conflicts():
    """Detects files where proposal library differs from actual."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], work_library="work"),
        _make_invocation(2, ["top.vhd"]),
    ]

    result = detect_library_conflicts(bindings, invocations)
    assert result == ["pkg.vhd"]


def test_detect_library_conflicts_none():
    """No conflicts when proposal matches actual."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"], work_library="special"),
        _make_invocation(2, ["top.vhd"]),
    ]

    result = detect_library_conflicts(bindings, invocations)
    assert result == []


# ---------------------------------------------------------------------------
# Tests — detect_missing_source_evidence
# ---------------------------------------------------------------------------


def test_detect_missing_source_evidence():
    """Detects proposal files with no analyze evidence."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
        ProposalBinding(path="missing.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"]),
    ]

    result = detect_missing_source_evidence(bindings, invocations)
    assert result == ["missing.vhd"]


def test_detect_missing_source_evidence_none():
    """No missing when all files have evidence."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"]),
    ]

    result = detect_missing_source_evidence(bindings, invocations)
    assert result == []


# ---------------------------------------------------------------------------
# Tests — detect_unexpected_sources
# ---------------------------------------------------------------------------


def test_detect_unexpected_sources():
    """Detects files in actual argv but not in proposal."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd", "extra.vhd"]),
    ]

    result = detect_unexpected_sources(bindings, invocations)
    assert result == ["extra.vhd"]


def test_detect_unexpected_sources_none():
    """No unexpected when actual is subset of proposal."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="work"),
        ProposalBinding(path="top.vhd", library="work"),
    ]
    invocations = [
        _make_invocation(1, ["pkg.vhd"]),
    ]

    result = detect_unexpected_sources(bindings, invocations)
    assert result == []


# ---------------------------------------------------------------------------
# Tests — compare_vhdl_inputs_from_records (dataclass form)
# ---------------------------------------------------------------------------


class MockInvocationRecord:
    """Minimal mock for CandidateInvocationRecord."""

    def __init__(self, index, argv, source_files, include_dirs, replay_argv=None):
        self.command = "ghdl"
        self.argv = argv
        self.replay_argv = replay_argv or list(argv)
        self.invocation_index = index
        self.source_files = source_files
        self.include_dirs = include_dirs
        self.exit_code = 0
        self.outcome = "success"
        self.raw_log = ""


def test_compare_vhdl_inputs_from_records():
    """Works with CandidateInvocationRecord-like objects."""
    bindings = [
        ProposalBinding(path="pkg.vhd", library="special"),
    ]
    invocations = [
        MockInvocationRecord(1, ["ghdl", "-a", "--work=special", "pkg.vhd"],
                             ["pkg.vhd"], [], ["ghdl", "-a", "--work=special", "pkg.vhd"]),
    ]

    result = compare_vhdl_inputs_from_records(bindings, invocations)

    assert len(result.file_comparisons) == 1
    assert result.file_comparisons[0].status == EvidenceStatus.SUPPORTED
    assert result.actual_work_library == "special"


def test_compare_vhdl_inputs_from_records_empty():
    """Empty invocations with dataclass form."""
    result = compare_vhdl_inputs_from_records([], [])
    assert result.proposal_files == ()
    assert result.actual_files == ()


# ---------------------------------------------------------------------------
# Tests — build_vhdl_compare_profile
# ---------------------------------------------------------------------------


def test_build_vhdl_compare_profile():
    """Builds comparison from a CAPI 2 source contract."""
    source_contract = {
        "source_sets": {
            "vhdl": {
                "files": ["pkg.vhd", "top.vhd"],
                "default_library": "work",
                "library_overrides": {"pkg.vhd": "special"},
            }
        }
    }
    invocations = [
        MockInvocationRecord(1, ["ghdl", "-a", "--work=special", "pkg.vhd"],
                             ["pkg.vhd"], [], ["ghdl", "-a", "--work=special", "pkg.vhd"]),
        MockInvocationRecord(2, ["ghdl", "-a", "top.vhd"],
                             ["top.vhd"], [], ["ghdl", "-a", "top.vhd"]),
    ]

    result = build_vhdl_compare_profile("/repo", source_contract, invocations)

    assert result.proposal_files == ("pkg.vhd", "top.vhd")
    assert result.actual_files == ("pkg.vhd", "top.vhd")
    assert result.proposal_work_library == "work"
    # actual_work_library reflects the last --work= seen in argv (special from inv 1)
    assert result.actual_work_library == "special"
    # pkg.vhd: proposal=special, actual=special → SUPPORTED
    assert result.file_comparisons[0].status == EvidenceStatus.SUPPORTED
    # top.vhd: proposal=work, actual=work (default) → SUPPORTED
    assert result.file_comparisons[1].status == EvidenceStatus.SUPPORTED


def test_build_vhdl_compare_profile_empty_contract():
    """Empty source contract produces empty comparison."""
    result = build_vhdl_compare_profile("/repo", {}, [])
    assert result.proposal_files == ()
    assert result.actual_files == ()


# ---------------------------------------------------------------------------
# Tests — VhdlInvocation fields
# ---------------------------------------------------------------------------


def test_vhdl_invocation_fields():
    """VhdlInvocation captures all argv fields correctly."""
    inv = VhdlInvocation(
        invocation_index=1,
        argv=("ghdl", "-a", "--std=08", "--workdir=/tmp/ghdl_work_abc",
              "--work=special", "-Irtl/inc", "pkg.vhd"),
        replay_argv=("ghdl", "-a", "--std=08", "--workdir=__WORKDIR__",
                     "--work=special", "-Irtl/inc", "pkg.vhd"),
        source_files=("pkg.vhd",),
        include_dirs=("-Irtl/inc",),
        work_library="special",
        standard="08",
        workdir="/tmp/ghdl_work_abc",
    )

    assert inv.invocation_index == 1
    assert inv.source_files == ("pkg.vhd",)
    assert inv.include_dirs == ("-Irtl/inc",)
    assert inv.work_library == "special"
    assert inv.standard == "08"
    assert inv.workdir == "/tmp/ghdl_work_abc"


def test_vhdl_invocation_no_library():
    """VhdlInvocation with no --work flag has work_library=None."""
    inv = VhdlInvocation(
        invocation_index=1,
        argv=("ghdl", "-a", "pkg.vhd"),
        replay_argv=("ghdl", "-a", "pkg.vhd"),
        source_files=("pkg.vhd",),
        include_dirs=(),
        work_library=None,
        standard=None,
        workdir=None,
    )

    assert inv.work_library is None
    assert inv.standard is None


# ---------------------------------------------------------------------------
# Tests — VhdlInputComparison structure
# ---------------------------------------------------------------------------


def test_vhdl_input_comparison_all_fields():
    """VhdlInputComparison has all expected fields."""
    result = VhdlInputComparison(
        proposal_files=("a.vhd",),
        actual_files=("a.vhd",),
        file_comparisons=(),
        proposal_include_dirs=(),
        actual_include_dirs=(),
        proposal_standard="08",
        actual_standard="08",
        proposal_work_library="work",
        actual_work_library="work",
        invocations=(),
        unmatched_proposal=(),
        unmatched_actual=(),
        conflicts=(),
    )

    assert result.proposal_files == ("a.vhd",)
    assert result.actual_files == ("a.vhd",)
    assert result.proposal_standard == "08"
    assert result.actual_standard == "08"
    assert result.proposal_work_library == "work"
    assert result.actual_work_library == "work"


# ---------------------------------------------------------------------------
# Tests — _extract_argv_fields internal helper
# ---------------------------------------------------------------------------


def test_extract_argv_fields_basic():
    """Basic argv parsing extracts source files and work library."""
    from processor_discover.core.phase7_vhdl_inputs import _extract_argv_fields

    argv = ("ghdl", "-a", "--std=08", "--workdir=/tmp/ghdl_work_x",
            "--work=special", "-Irtl/inc", "pkg.vhd", "top.vhd")
    fields = _extract_argv_fields(argv)

    assert fields["source_files"] == ("pkg.vhd", "top.vhd")
    assert fields["include_dirs"] == ("-Irtl/inc",)
    assert fields["work_library"] == "special"
    assert fields["standard"] == "08"
    assert fields["workdir"] == "/tmp/ghdl_work_x"


def test_extract_argv_fields_no_flags():
    """argv with only source files after -a."""
    from processor_discover.core.phase7_vhdl_inputs import _extract_argv_fields

    argv = ("ghdl", "-a", "pkg.vhd")
    fields = _extract_argv_fields(argv)

    assert fields["source_files"] == ("pkg.vhd",)
    assert fields["work_library"] is None
    assert fields["standard"] is None


def test_extract_argv_fields_p_flag():
    """-P flag is treated as include directory."""
    from processor_discover.core.phase7_vhdl_inputs import _extract_argv_fields

    argv = ("ghdl", "-a", "-Prtl/lib", "pkg.vhd")
    fields = _extract_argv_fields(argv)

    assert "-Prtl/lib" in fields["include_dirs"]
    assert fields["source_files"] == ("pkg.vhd",)


# ---------------------------------------------------------------------------
# Tests — __all__ exports
# ---------------------------------------------------------------------------


def test_all_exports():
    """Module exports expected names."""
    from processor_discover.core import phase7_vhdl_inputs

    expected = [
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

    for name in expected:
        assert name in phase7_vhdl_inputs.__all__, f"Missing export: {name}"
        assert hasattr(phase7_vhdl_inputs, name), f"Missing attribute: {name}"
