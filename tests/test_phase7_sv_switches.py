"""Focused evidence checks for the Phase 7E SV/Verilog helper."""
from processor_discover.core.phase7_sv_switches import (
    analyse_invocation, aggregate_switches, classify_switch,
)


def test_unattributed_argv_is_unknown_not_tool_default():
    argv = ['verilator', '--mystery', 'rtl/top.sv']
    result = aggregate_switches(classify_switch(argv))
    assert [r.switch for r in result.switches] == argv
    assert all(r.provenance == 'unknown' and r.status == 'unknown' for r in result.switches)
    assert result.unknown_switches == argv
    assert not hasattr(result, 'tool_defaults')


def test_missing_authored_source_is_separate_from_effective_order():
    result = aggregate_switches(classify_switch(
        ['verilator', 'rtl/top.sv'],
        authored_source_files=['rtl/top.sv', 'rtl/missing.sv'],
    ))
    assert result.source_files == ['rtl/top.sv']
    assert [r.switch for r in result.unmatched_authored] == ['rtl/missing.sv']
    assert result.unmatched_authored[0].status == 'unsupported'
    assert result.unknown_switches == ['verilator']


def test_repeated_defines_and_includes_keep_exact_order_and_multiplicity():
    argv = ['verilator', '-Iinc_a', '-DFOO=1', '-Iinc_b', '-DFOO=2',
            '-Iinc_a', '+define+BAR', '-DFOO=1']
    result = aggregate_switches(classify_switch(
        argv, authored_include_dirs=['inc_a', 'inc_b'],
        authored_defines=['FOO=1', 'FOO=2', 'BAR'],
    ))
    assert [r.switch for r in result.switches] == argv
    assert result.include_dirs == ['-Iinc_a', '-Iinc_b', '-Iinc_a']
    assert result.defines == ['-DFOO=1', '-DFOO=2', '+define+BAR', '-DFOO=1']
    assert all(r.provenance == 'authored_selection' for r in result.switches[1:])


def test_language_pair_needs_explicit_control_evidence():
    argv = ['verilator', '--language', '1800-2017', '--std=1800-2023']
    unknown = aggregate_switches(classify_switch(argv))
    assert unknown.language_flags == argv[1:]
    assert [r.provenance for r in unknown.switches[1:]] == ['unknown'] * 3
    controlled = aggregate_switches(classify_switch(
        argv, discover_control_flags=['--language 1800-2017', '--std=1800-2023'],
    ))
    assert [r.provenance for r in controlled.switches[1:]] == ['discover_control'] * 3


def test_language_flag_without_value_does_not_consume_next_switch():
    result = aggregate_switches(classify_switch(
        ['verilator', '--language', '-DDEBUG'], authored_defines=['DEBUG'],
    ))
    assert result.language_flags == ['--language']
    assert result.defines == ['-DDEBUG']
    assert result.switches[-1].provenance == 'authored_selection'


def test_absent_capture_keeps_authored_items_as_unmatched():
    result = analyse_invocation({'argv': [], 'outcome': 'skipped'},
                                authored_include_dirs=['inc'], authored_defines=['X=1'],
                                authored_source_files=['rtl/top.sv'])
    assert result.switches == result.source_files == result.include_dirs == result.defines == []
    assert [r.switch for r in result.unmatched_authored] == ['-Iinc', '-DX=1', 'rtl/top.sv']
    assert all(r.status == 'unsupported' for r in result.unmatched_authored)


def test_contradictory_define_is_unknown_mismatch_with_authored_gap():
    result = aggregate_switches(classify_switch(
        ['verilator', '-DFOO=2'], authored_defines=['FOO=1'],
    ))
    assert result.defines == ['-DFOO=2']
    assert result.switches[1].provenance == 'unknown'
    assert result.switches[1].status == 'mismatch'
    assert [r.switch for r in result.unmatched_authored] == ['-DFOO=1']


def test_representative_captured_invocation():
    argv = ['verilator', '--lint-only', '-Iinc', '-DDEBUG=1',
            '--language', '1800-2017', 'rtl/a.sv', 'rtl/b.v']
    result = analyse_invocation({'argv': argv, 'invocation_id': 'job-1', 'outcome': 'success'},
                                authored_include_dirs=['inc'], authored_defines=['DEBUG=1'],
                                authored_source_files=['rtl/a.sv', 'rtl/b.v'],
                                discover_control_flags=['--lint-only', '--language'])
    assert result.invocation_id == 'job-1' and result.outcome == 'success'
    assert [r.switch for r in result.switches] == argv
    assert result.source_files == ['rtl/a.sv', 'rtl/b.v']
    assert result.include_dirs == ['-Iinc'] and result.defines == ['-DDEBUG=1']
    assert result.language_flags == ['--language', '1800-2017']
    assert result.unknown_switches == ['verilator']
    assert result.unmatched_authored == []
