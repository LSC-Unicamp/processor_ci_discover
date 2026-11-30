"""Read-only pinned DIS-A representability, not final job equality."""

import json
from pathlib import Path

import pytest

from processor_discover.core.api import propose_source_sets

_ROOT = Path('/home/gabcro/Code/Processor_CI/RV-Bench')


def raw_case(name):
    source = _ROOT / 'cores' / name
    config = _ROOT / 'config' / 'cores' / f'{name}.json'
    if not source.is_dir() or not config.is_file():
        pytest.skip(f'{name} pinned local source/config unavailable')
    return source, json.loads(config.read_text())


def test_ibex_simulation_order_cannot_use_only_exclude_include():
    root, raw = raw_case('ibex')
    proposal = propose_source_sets(str(root), raw['files'],
                                   source_files=raw.get('source_files', []),
                                   simulation_files=raw['sim_files'])
    assert proposal['status'] == 'invalid'
    assert any('simulation_order_unrepresentable' in e for e in proposal['errors'])
    assert set(proposal['simulation']['effective_files']) == set(raw['sim_files'])
    assert proposal['simulation']['effective_files'] != raw['sim_files']


def test_neorv32_library_and_order_are_representable_when_supplied():
    root, raw = raw_case('neorv32')
    proposal = propose_source_sets(str(root), raw['files'],
                                   default_library=raw['work_library'])
    assert proposal['status'] == 'proposed'
    assert proposal['files'] == raw['files']
    assert {item['library'] for item in proposal['file_languages']} == {'neorv32'}
    # The report's inferred library is separately checked against real GHDL argv.


def test_vexriscv_missing_generated_rtl_and_duplicate_authored_are_explicit():
    root, raw = raw_case('VexRiscv')
    proposal = propose_source_sets(str(root), raw['files'],
                                   source_files=raw['source_files'])
    assert proposal['status'] == 'invalid'
    assert any('missing_base: VexRiscv.v' in e for e in proposal['errors'])
    assert any('duplicate_authored: ' in e for e in proposal['errors'])
