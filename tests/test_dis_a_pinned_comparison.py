"""Read-only pinned DIS-A representability, not final job equality."""

import json
import shutil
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


def test_ibex_reviewed_override_matches_native_source_selection(monkeypatch):
    root, raw = raw_case('ibex')
    monkeypatch.syspath_prepend(str(_ROOT / 'src'))
    from rv_bench.core.models import CoreConfig
    native = CoreConfig(raw['name'], raw['folder'], raw['top_module'], raw['files'],
                        raw, _ROOT / 'config/cores/ibex.json')
    assert len(native.files) == 58 and len(native.all_files) == 8
    assert native.all_files == raw['sim_files']
    override = {'files': native.all_files,
                'reason': 'Reviewed legacy simulation source order differs from base order',
                'evidence_ref': 'coordination/cfg02-legacy-baseline-v1.json#cases/ibex',
                'review_target': 'CFG-02 ibex simulation source selection'}
    proposal = propose_source_sets(str(root), raw['files'],
                                   simulation_files=native.all_files,
                                   simulation_ordered_override=override)
    assert proposal['status'] == 'proposed'
    assert proposal['files'] == native.files
    assert proposal['simulation']['effective_files'] == native.all_files
    assert proposal['simulation']['ordered_override'] == override
    ordinary = [path for path in proposal['files']
                if path not in proposal['simulation']['exclude']]
    ordinary += proposal['simulation']['include']
    assert set(ordinary) == set(native.all_files) and ordinary != native.all_files

    monkeypatch.syspath_prepend('/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src')
    from processor_ci_configuration_contracts import resolve_core_sources
    neutral = {'source_sets': {'files': proposal['files'],
                              'stages': {'simulation': {key: proposal['simulation'][key]
                                        for key in ('exclude', 'include', 'ordered_override')}}}}
    assert resolve_core_sources(neutral, stage='simulation', source_root=root)['rtl_files'] == native.all_files

    bad = propose_source_sets(str(root), raw['files'],
                              simulation_files=native.all_files,
                              simulation_ordered_override={**override, 'files': native.all_files[:-1]})
    assert bad['status'] == 'invalid'
    assert any('simulation_override_membership' in error for error in bad['errors'])


def test_neorv32_library_and_order_are_representable_when_supplied():
    root, raw = raw_case('neorv32')
    proposal = propose_source_sets(str(root), raw['files'],
                                   default_library=raw['work_library'])
    assert proposal['status'] == 'proposed'
    assert proposal['files'] == raw['files']
    assert {item['library'] for item in proposal['file_languages']} == {'neorv32'}
    # The report's inferred library is separately checked against real GHDL argv.


def test_vexriscv_missing_generated_rtl_and_duplicate_authored_are_explicit(tmp_path):
    root, raw = raw_case('VexRiscv')
    # Model the pristine source tree explicitly: a local generated VexRiscv.v
    # from another run must not change this missing-input check.
    for relative in set(raw['source_files']):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)
    proposal = propose_source_sets(str(tmp_path), raw['files'],
                                   source_files=raw['source_files'])
    assert proposal['status'] == 'invalid'
    assert any('missing_base: VexRiscv.v' in e for e in proposal['errors'])
    assert any('duplicate_authored: ' in e for e in proposal['errors'])
