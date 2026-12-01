"""The optional comparison command tracks the native Ibex call boundary."""

from pathlib import Path

from processor_discover.core.legacy_input import _rv_bench_ibex_command


def test_ibex_native_profile_argv():
    root = Path('/disposable/ibex')
    argv = _rv_bench_ibex_command(root, ['rtl/ibex_pkg.sv', 'rtl/ibex_top.sv'],
                                   ['rtl'], 'ibex_top', '1800-2023', [])
    assert argv[:8] == ['verilator', '--lint-only', '-Wall', '--no-timing',
                        '-Wno-PROCASSWIRE', '--relative-includes',
                        '-DEN_EXCEPT', '-DEN_RVZICSR']
    assert argv.index('-Irtl') < argv.index('-Wno-lint')
    assert argv[-4:] == ['--top-module', 'ibex_top',
                         '/disposable/ibex/rtl/ibex_pkg.sv',
                         '/disposable/ibex/rtl/ibex_top.sv']
    assert '-DPIPELINED_WISHBONE' not in argv
