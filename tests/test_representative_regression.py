"""Focused integrity and comparison checks for the local representative set."""
import json
from pathlib import Path

from scripts.representative_regression import MANIFEST, compare, inspect, percentile95, execute

M = json.loads(MANIFEST.read_text())
ROOT = Path(M['corpus_root_hint'])


def test_pins_are_real_and_local():
    assert {c['id'] for c in M['cases']} == {'ibex', 'neorv32', 'VexRiscv', 'OpenPiton_Ariane', 'riscv-multi-core-lotr'}
    for case in M['cases']:
        assert len(case['revision']) == len(case['tree']) == 40
        assert len(case['config_sha256']) == 64
        assert all(len(value) == 64 for value in case['source_sha256'].values())
        differences = inspect(case, ROOT, M['tool_versions'])
        if case['id'] == 'VexRiscv' and (ROOT / 'cores/VexRiscv/VexRiscv.v').exists():
            assert differences == ['previously_missing_source_appeared:VexRiscv.v']
        else:
            assert differences == []
    assert M['cases'][2]['missing_sources'] == ['VexRiscv.v']


def test_comparator_rejects_false_positive_and_input_change():
    case = next(c for c in M['cases'] if c['id'] == 'riscv-multi-core-lotr')
    report = {'candidates': case['expected_candidates'], 'ranking': case['expected_ranking'],
              'successful_candidate': {'top_module': case['expected_top']}, **case['expected_report']}
    config = {'schema_version': '2.0', 'is_simulable': True,
              'top_module': case['expected_top'], 'sim_files': ['core_4t.sv']}
    assert compare(case, report, config, True) == []
    assert compare(case, None, config, True) == ['incomplete_report']
    assert 'missing_or_invalid_canonical_config' in compare(case, report)
    report['successful_candidate'] = {'top_module': 'vga_mem'}
    assert 'wrong_or_missing_selected_top' in compare(case, report, config, True)
    report['successful_candidate'] = {'top_module': case['expected_top']}
    report['candidates'] = [dict(row) for row in report['candidates']]
    report['candidates'].append({'top_module': 'vga_mem', 'candidate_id': 'unexpected',
                                 'status': 'compilation_success'})
    assert 'false_positive_mismatch' in compare(case, report, config, True)
    report['candidates'].pop()
    report['core_input_digest'] = 'changed'
    changed = dict(case, expected_report={**case['expected_report'], 'core_input_digest': 'pinned'})
    assert 'report_core_input_digest_mismatch' in compare(changed, report, config, True)
    assert percentile95([1, 2, 3]) == 3


def test_reviewed_no_success_requires_absent_selection_and_config():
    case = next(c for c in M['cases'] if c['id'] == 'ibex')
    report = {'candidates': [], 'ranking': [], 'successful_candidate': None,
              **case['expected_report']}
    assert compare(case, report) == []
    assert 'unexpected_selected_candidate_or_config' in compare(case, report, canonical_exists=True)
    report['successful_candidate'] = {'top_module': case['expected_top']}
    assert 'unexpected_selected_candidate_or_config' in compare(case, report)


def test_execute_preserves_canonical_observation(monkeypatch):
    from scripts import representative_regression
    monkeypatch.setattr(representative_regression, 'inspect', lambda *args: [])
    monkeypatch.setattr(representative_regression, 'run_case', lambda *args: {
        'seconds': 1.0, 'report': None, 'config': {'top_module': 'wrong_top'},
        'canonical_exists': True, 'error': None})
    result = execute({'cases': [M['cases'][1]], 'tool_versions': M['tool_versions']}, ROOT, {'neorv32'})
    assert result['cases'][0]['canonical_exists'] is True
    assert result['cases'][0]['canonical_top'] == 'wrong_top'
