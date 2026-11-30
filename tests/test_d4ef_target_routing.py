"""Assembled target routing and mixed closure publication checks."""
import json
from pathlib import Path
from unittest.mock import patch

import jsonschema

from processor_discover.core.config_generator import generate_processor_config


def _run(tmp_path, manifest=None, target=None):
    root = tmp_path / 'repo'
    (root / 'rtl').mkdir(parents=True)
    (root / 'rtl/cpu.sv').write_text('module cpu; endmodule\n')
    (root / 'rtl/peripheral.vhd').write_text(
        'entity peripheral is end entity; architecture rtl of peripheral is begin end architecture;\n'
    )
    if manifest:
        (root / 'Bender.yml').write_text(manifest)
    out = tmp_path / 'out'
    out.mkdir()
    with patch('processor_discover.core.config_generator._handle_dependency_manager') as manager, \
         patch('processor_discover.core.config_generator.convert_vhdl_to_verilog_with_ghdl') as convert:
        manager.side_effect = (AssertionError('private manager must not execute') if target else None)
        manager.return_value = False
        convert.side_effect = AssertionError('conversion must not execute')
        result = generate_processor_config('https://example.invalid/demo', str(out),
            local_repo=str(root), dependency_target=target, max_candidates=1)
    report = json.loads((out / 'discovery/demo/report.json').read_text())
    schema = json.loads((Path(__file__).parents[1] / 'schemas/report-schema-v1.json').read_text())
    jsonschema.validate(report, schema)
    return result, report, out


def test_independent_repository_does_not_mix_hdl_argv(tmp_path):
    _, report, _ = _run(tmp_path)
    assert {r['top_module'] for r in report['ranking']} >= {'cpu', 'peripheral'}
    for candidate in report['candidates']:
        for invocation in candidate['invocations']:
            argv = invocation['argv']
            assert not ('rtl/cpu.sv' in ' '.join(argv) and 'rtl/peripheral.vhd' in ' '.join(argv))


def test_explicit_mixed_target_is_reported_without_hdl_or_config(tmp_path):
    manifest = 'package:\n  name: demo\n  authors: []\nsources:\n  - target: mixed\n    files: [rtl/cpu.sv, rtl/peripheral.vhd]\n'
    result, report, out = _run(tmp_path, manifest, 'mixed')
    assert result == {}
    assert report['manifest_selection']['effective_files'] == ['rtl/cpu.sv', 'rtl/peripheral.vhd']
    candidate = report['candidates'][0]
    assert candidate['build_context']['target_language_status'] == 'unsupported_mixed_language'
    assert candidate['build_context']['required_sv_files'] == ['rtl/cpu.sv']
    assert candidate['build_context']['required_vhd_files'] == ['rtl/peripheral.vhd']
    assert 'combined' in candidate['build_context']['missing_capability']
    assert candidate['invocations'] == []
    assert not (out / 'demo.json').exists()


def test_explicit_vhdl_target_uses_only_authored_closure(tmp_path):
    manifest = 'package:\n  name: demo\n  authors: []\nsources:\n  - target: peripheral\n    files: [rtl/peripheral.vhd]\n'
    _, report, _ = _run(tmp_path, manifest, 'peripheral')
    assert report['manifest_selection']['effective_files'] == ['rtl/peripheral.vhd']
    assert all('rtl/cpu.sv' not in ' '.join(inv['argv'])
               for candidate in report['candidates'] for inv in candidate['invocations'])


def test_inferred_sv_top_requiring_vhdl_entity_is_not_sv_only_success(tmp_path):
    root = tmp_path / 'repo'
    (root / 'rtl').mkdir(parents=True)
    (root / 'rtl/cpu.sv').write_text(
        'module cpu; peripheral u_peripheral(); endmodule\n'
    )
    (root / 'rtl/peripheral.vhd').write_text(
        'entity peripheral is end entity; architecture rtl of peripheral is begin end architecture;\n'
    )
    out = tmp_path / 'out'
    out.mkdir()
    result = generate_processor_config(
        'https://example.invalid/demo', str(out), local_repo=str(root),
        top_module_override='cpu', max_candidates=1,
    )
    report = json.loads((out / 'discovery/demo/report.json').read_text())
    schema = json.loads((Path(__file__).parents[1] / 'schemas/report-schema-v1.json').read_text())
    jsonschema.validate(report, schema)
    cpu = next(c for c in report['candidates'] if c['top_module'] == 'cpu')
    assert result['discovery']['has_successful_candidate'] is False
    assert cpu['build_context']['target_language_status'] == 'unsupported_mixed_language'
    assert set(cpu['build_context']['required_sv_files']) == {'rtl/cpu.sv'}
    assert set(cpu['build_context']['required_vhd_files']) == {'rtl/peripheral.vhd'}
    assert cpu['invocations'] == []
    assert not (out / 'demo.json').exists()
