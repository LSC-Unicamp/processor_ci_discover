"""Focused regressions for Phase 7E VHDL effective input evidence.

These tests use captured record shapes only; they never invoke GHDL.
"""

from dataclasses import dataclass

from processor_discover.core.phase7_vhdl_inputs import (
    EvidenceStatus,
    ProposalBinding,
    _extract_argv_fields,
    build_vhdl_compare_profile,
    compare_vhdl_inputs,
    compare_vhdl_inputs_from_records,
    compute_invocation_order,
    extract_ghdl_analyze_argv,
)


def record(*args, index=1, exit_code=0, outcome="success", include_dirs=()):
    argv = ("ghdl", "-a", *args)
    return dict(command="ghdl", argv=argv, replay_argv=argv,
                invocation_index=index, source_files=("untrusted.vhd",),
                include_dirs=include_dirs, exit_code=exit_code, outcome=outcome)


def bindings(*paths):
    return [ProposalBinding(path, "work") for path in paths]


def test_reversed_source_order_is_explicit_failure():
    result = compare_vhdl_inputs(bindings("a.vhd", "b.vhd"),
                                 [record("--std=08", "b.vhd", "a.vhd")])
    assert result.actual_files == ("b.vhd", "a.vhd")
    assert result.status == EvidenceStatus.UNSUPPORTED
    assert all(c.status != EvidenceStatus.SUPPORTED for c in result.file_comparisons)
    assert any("source occurrence/order mismatch" in issue for issue in result.issues)


def test_unknown_switch_never_becomes_source_or_supported():
    argv = ("ghdl", "-a", "--std=08", "--warn-error", "a.vhd")
    fields = _extract_argv_fields(argv)
    assert fields["source_files"] == ("a.vhd",)
    assert fields["unknown_flags"] == ("--warn-error",)
    result = compare_vhdl_inputs(bindings("a.vhd"), [record("--std=08", "--warn-error", "a.vhd")])
    assert result.status == EvidenceStatus.UNKNOWN
    assert result.invocations[0].argv == argv
    assert result.actual_files == ("a.vhd",)


def test_duplicate_source_occurrences_are_retained():
    result = compare_vhdl_inputs(bindings("a.vhd"), [record("a.vhd", "a.vhd")])
    assert result.actual_files == ("a.vhd", "a.vhd")
    assert result.unmatched_actual == ("a.vhd",)
    assert result.status != EvidenceStatus.SUPPORTED
    assert compute_invocation_order([record("a.vhd", "a.vhd")]) == ("a.vhd", "a.vhd")


def test_real_like_package_special_then_top_work():
    contract = {"source_sets": {"vhdl": {"files": ["rtl/pkg.vhd", "rtl/top.vhdl"],
        "default_library": "work", "library_overrides": {"rtl/pkg.vhd": "special"},
        "include_dirs": ["-Irtl/inc"], "standard": "08"}}}
    actual = [
        record("--std=08", "--workdir=/tmp/ghdl_1", "--work=special",
               "-Irtl/inc", "rtl/pkg.vhd", index=1),
        record("--std=08", "--workdir=/tmp/ghdl_2", "--work=work",
               "-Irtl/inc", "rtl/top.vhdl", index=2),
    ]
    result = build_vhdl_compare_profile("/repo", contract, actual)
    assert result.status == EvidenceStatus.SUPPORTED
    assert result.actual_files == ("rtl/pkg.vhd", "rtl/top.vhdl")
    assert result.actual_include_dirs == ("-Irtl/inc", "-Irtl/inc")
    assert tuple(c.actual_library for c in result.file_comparisons) == ("special", "work")
    assert extract_ghdl_analyze_argv(actual)[0]["argv"] == list(actual[0]["argv"])


def test_unprovided_include_and_standard_proposals_remain_unknown():
    result = compare_vhdl_inputs(bindings("pkg.vhd"), [record("pkg.vhd")])
    assert result.status == EvidenceStatus.UNKNOWN
    assert "include proposal unavailable" in result.issues
    assert "standard proposal unavailable" in result.issues


def test_library_mismatch():
    result = compare_vhdl_inputs([ProposalBinding("pkg.vhd", "special")],
                                 [record("--work=work", "pkg.vhd")])
    assert result.status == EvidenceStatus.UNSUPPORTED
    assert result.conflicts == ("pkg.vhd",)
    assert "library mismatch" in result.file_comparisons[0].reason


def test_include_order_and_duplicate_mismatch_uses_argv_not_record_field():
    inv = record("-Irtl/a", "-Irtl/a", "-Irtl/b", "pkg.vhd",
                 include_dirs=("-Irtl/b", "-Irtl/a"))
    result = compare_vhdl_inputs(bindings("pkg.vhd"), [inv],
                                 proposal_include_dirs=("-Irtl/a", "-Irtl/b"))
    assert result.actual_include_dirs == ("-Irtl/a", "-Irtl/a", "-Irtl/b")
    assert result.status == EvidenceStatus.UNSUPPORTED
    assert "include" in result.file_comparisons[0].reason


def test_explicit_empty_include_proposal_rejects_actual_include():
    result = compare_vhdl_inputs(bindings("pkg.vhd"),
                                 [record("-Irtl/inc", "pkg.vhd")],
                                 proposal_include_dirs=())
    assert result.status == EvidenceStatus.UNSUPPORTED
    assert result.actual_include_dirs == ("-Irtl/inc",)


def test_standard_mismatch_and_missing_standard():
    mismatch = compare_vhdl_inputs(bindings("pkg.vhd"), [record("--std=93", "pkg.vhd")],
                                   proposal_standard="08")
    missing = compare_vhdl_inputs(bindings("pkg.vhd"), [record("pkg.vhd")],
                                  proposal_standard="08")
    assert mismatch.status == EvidenceStatus.UNSUPPORTED
    assert missing.status == EvidenceStatus.UNSUPPORTED
    assert all("standard mismatch" in x.file_comparisons[0].reason for x in (mismatch, missing))


def test_missing_and_failed_capture_remain_unavailable():
    missing = compare_vhdl_inputs(bindings("pkg.vhd"), [])
    failed = compare_vhdl_inputs(bindings("pkg.vhd"),
                                 [record("pkg.vhd", exit_code=1, outcome="failure")])
    assert missing.status == EvidenceStatus.UNKNOWN
    assert failed.status == EvidenceStatus.UNKNOWN
    assert all(x.file_comparisons[0].status == EvidenceStatus.UNKNOWN for x in (missing, failed))
    assert failed.invocations[0].argv == ("ghdl", "-a", "pkg.vhd")


@dataclass
class RecordObject:
    command: str
    argv: tuple[str, ...]
    replay_argv: tuple[str, ...]
    invocation_index: int
    exit_code: int
    outcome: str
    source_files: tuple[str, ...] = ()
    include_dirs: tuple[str, ...] = ()


def test_record_object_preserves_failed_outcome_and_argv():
    argv = ("ghdl", "-a", "--warn-error", "pkg.vhd")
    obj = RecordObject("ghdl", argv, argv, 1, 1, "failure")
    result = compare_vhdl_inputs_from_records(bindings("pkg.vhd"), [obj])
    assert result.status == EvidenceStatus.UNKNOWN
    assert result.invocations[0].argv == argv
    assert result.invocations[0].unknown_flags == ("--warn-error",)


def test_repeated_proposal_occurrence_and_unknown_positional_token():
    result = compare_vhdl_inputs(bindings("a.vhd", "a.vhd"),
                                 [record("--std=08", "a.vhd", "a.vhd")])
    assert result.proposal_files == ("a.vhd", "a.vhd")
    assert result.status != EvidenceStatus.SUPPORTED
    assert _extract_argv_fields(("ghdl", "-a", "mystery", "a.vhd"))["unknown_flags"] == ("mystery",)
