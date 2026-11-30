"""Focused integrity and comparison checks for the local representative set."""
import json
from pathlib import Path

from d5e_regression import MANIFEST, compare, inspect, percentile95

M = json.loads(MANIFEST.read_text())
ROOT = Path(M['corpus_root_hint'])


def test_pins_are_real_and_local():
    assert {c['id'] for c in M['cases']} == {'ibex', 'neorv32', 'VexRiscv', 'OpenPiton_Ariane', 'riscv-multi-core-lotr'}
    for case in M['cases']:
        assert len(case['revision']) == len(case['tree']) == 40
        assert len(case['config_sha256']) == 64
        assert all(len(value) == 64 for value in case['source_sha256'].values())
        assert inspect(case, ROOT, M['tool_versions']) == []
    assert M['cases'][0]['checkout_status'] == ['?? obj_dir/']
    assert M['cases'][2]['missing_sources'] == ['VexRiscv.v']


def test_comparator_rejects_false_positive_and_input_change():
    case = next(c for c in M['cases'] if c['id'] == 'riscv-multi-core-lotr')
    report = {'candidates': case['expected_candidates'], 'ranking': case['expected_ranking'], **case['expected_report']}
    assert compare(case, report) == []
    report['candidates'] = [dict(row) for row in report['candidates']]
    report['candidates'][1]['status'] = 'failure'
    assert 'false_positive_mismatch' in compare(case, report)
    report['candidates'][1]['status'] = 'compilation_success'
    report['core_input_digest'] = 'changed'
    changed = dict(case, expected_report={**case['expected_report'], 'core_input_digest': 'pinned'})
    assert 'report_core_input_digest_mismatch' in compare(changed, report)
    assert percentile95([1, 2, 3]) == 3
