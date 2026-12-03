"""Real local HDL search handoff and publication checks."""

import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEUTRAL = Path('/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src')


def _run(tmp_path, source, suffix, kind, *, cap=2, seed=None, flags=()):
    repo = tmp_path / 'repo'
    repo.mkdir(parents=True)
    (repo / f'Cpu.{suffix}').write_text(source)
    search = {'family': 'cpu', 'catalog': {'parameters': [{
        'name': 'WIDTH', 'type': 'int', 'default': 8,
        'application': {'kind': kind, 'target': 'WIDTH'}}]},
        'top_module': 'Cpu', 'parameter_names': ['WIDTH']}
    if seed is not None:
        search['seed'] = {'kind': 'explicit', 'selected_values': {'WIDTH': seed}}
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'schema_version': '1.0', 'search': search}))
    env = os.environ.copy()
    env['PYTHONPATH'] = f'{NEUTRAL}{os.pathsep}{ROOT}'
    command = [sys.executable, '-m', 'processor_discover.cli', '-u',
               'https://example.invalid/cpu', '-l', str(repo), '-p',
               str(tmp_path / 'output'), '--core-name', 'cpu',
               '--variant-request', str(request), '--output-mode', 'json', *flags]
    if cap is not None:
        command += ['--max-variants', str(cap), '--run-timeout', '30']
    completed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                               text=True, check=False)
    return completed, json.loads(completed.stdout), tmp_path / 'output'


@pytest.mark.skipif(not shutil.which('verilator') or not NEUTRAL.exists(),
                    reason='Verilator or neutral contract unavailable')
def test_sv_seed_budget_and_report(tmp_path):
    run, data, output = _run(tmp_path,
        'module Cpu #(parameter int WIDTH = 8)(); logic [WIDTH-1:0] data; endmodule\n',
        'sv', 'verilog_top_param', cap=1)
    assert run.returncode == 0, run.stderr
    assert data['seed']['origin'] == 'source_declared'
    assert data['jobs_used'] == 1 and data['untried']
    assert all(row['config_path'] is None and row['report_path'] is None
               for row in data['untried'])
    attempt, row = data['attempts'][0], data['variants'][0]
    assert attempt['outcome'] == row['status'] == 'validated'
    assert attempt['invocation_ids'] and Path(row['config_path']).is_file()
    report = json.loads(Path(row['report_path']).read_text())
    assert report['parameter_search']['request_id'] == data['request_id']
    assert report['parameter_search']['attempt'] == attempt
    assert report['parameter_search']['domains'][0]['seed'] == 8
    assert attempt['invocation_ids'][0] in [inv['invocation_id'] for candidate in
        report['candidates'] for inv in candidate['invocations']]
    assert not (output / 'cpu.json').exists()


@pytest.mark.skipif(not shutil.which('ghdl') or not NEUTRAL.exists(),
                    reason='GHDL or neutral contract unavailable')
def test_vhdl_rejected_neighbor_has_no_config(tmp_path):
    source = ('entity Cpu is generic (WIDTH : integer := 8); end Cpu;\n'
              'architecture rtl of Cpu is begin process begin '
              'assert WIDTH = 8 report "wrong WIDTH" severity failure; wait; '
              'end process; end rtl;\n')
    run, data, _ = _run(tmp_path, source, 'vhd', 'vhdl_generic')
    assert run.returncode == 14, run.stderr
    assert [a['outcome'] for a in data['attempts']] == ['validated', 'rejected']
    rejected = data['variants'][1]
    assert rejected['config_path'] is None and rejected['invocation_ids']
    report = json.loads(Path(rejected['report_path']).read_text())
    assert report['parameter_search']['attempt'] == data['attempts'][1]
    assert any('-gWIDTH=7' in inv['argv'] for candidate in report['candidates']
               for inv in candidate['invocations'])


@pytest.mark.skipif(not NEUTRAL.exists(), reason='neutral contract unavailable')
def test_conflicting_seed_and_required_budget_stop_before_job(tmp_path):
    source = 'module Cpu #(parameter int WIDTH = 8)(); endmodule\n'
    conflict, data, output = _run(tmp_path / 'conflict', source, 'sv',
                                  'verilog_top_param', seed='bad')
    assert conflict.returncode == 11
    assert data['status'] == 'blocked' and data['jobs_used'] == 0
    assert data['variants'] == [] and not output.exists()
    missing, data, output = _run(tmp_path / 'missing', source, 'sv',
                                 'verilog_top_param', cap=None)
    assert missing.returncode == 2
    assert data['status'] == 'input_error' and not output.exists()


def test_duplicate_top_requires_source_selection(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'A.sv').write_text('module Cpu #(parameter int WIDTH = 8)(); endmodule\n')
    (repo / 'B.sv').write_text('module Cpu(); endmodule\n')
    request = {'schema_version': '1.0', 'search': {
        'family': 'cpu', 'catalog': {'parameters': [{
            'name': 'WIDTH', 'type': 'int',
            'application': {'kind': 'verilog_top_param', 'target': 'WIDTH'}}]},
        'top_module': 'Cpu', 'parameter_names': ['WIDTH']}}
    path = tmp_path / 'request.json'
    path.write_text(json.dumps(request))
    command = [sys.executable, '-m', 'processor_discover.cli', '-u',
               'https://example.invalid/cpu', '-l', str(repo), '-p',
               str(tmp_path / 'output'), '--variant-request', str(path),
               '--max-variants', '1', '--run-timeout', '30', '--output-mode', 'json']
    env = os.environ.copy()
    env['PYTHONPATH'] = f'{NEUTRAL}{os.pathsep}{ROOT}'
    run = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode == 2
    assert json.loads(run.stdout)['status'] == 'input_error'
    assert not (tmp_path / 'output').exists()


@pytest.mark.skipif(not shutil.which('verilator') or not NEUTRAL.exists(),
                    reason='Verilator or neutral contract unavailable')
def test_final_report_save_failure_does_not_publish_neutral_config(tmp_path, monkeypatch):
    from processor_discover.core import phase8_hdl_search

    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Cpu.sv').write_text(
        'module Cpu #(parameter int WIDTH = 8)(); logic [WIDTH-1:0] data; endmodule\n')
    raw = {'schema_version': '1.0', 'search': {
        'family': 'cpu', 'catalog': {'parameters': [{
            'name': 'WIDTH', 'type': 'int', 'default': 8,
            'application': {'kind': 'verilog_top_param', 'target': 'WIDTH'}}]},
        'top_module': 'Cpu', 'parameter_names': ['WIDTH']}}
    args = SimpleNamespace(max_variants=1, run_timeout=30, local_repo=str(repo),
                           config_path=str(tmp_path / 'output'), max_candidates=3,
                           processor_url='https://example.invalid/cpu', plot_graph=False,
                           core_name='cpu', define_mode='legacy', define=[])
    saved_attempts = []

    def fail_final_save(report, output_dir, repo_name):
        saved_attempts.append(report.parameter_search['attempt'])
        raise ValueError('forced final report save failure')

    monkeypatch.setattr(phase8_hdl_search, 'save_discovery_report', fail_final_save)
    with pytest.raises(ValueError, match='forced final report save failure'):
        phase8_hdl_search.run_local_hdl_search(args, raw)
    assert len(saved_attempts) == 1
    assert saved_attempts[0]['outcome'] == 'validated'
    assert saved_attempts[0]['invocation_ids']
    assert not list((tmp_path / 'output' / 'variants').rglob('*.json'))


def test_outside_repo_hdl_symlink_is_rejected_before_job(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    outside = tmp_path / 'outside.sv'
    outside.write_text('module Cpu #(parameter int WIDTH = 8)(); endmodule\n')
    (repo / 'Cpu.sv').symlink_to(outside)
    request = {'schema_version': '1.0', 'search': {
        'family': 'cpu', 'catalog': {'parameters': [{
            'name': 'WIDTH', 'type': 'int', 'default': 8,
            'application': {'kind': 'verilog_top_param', 'target': 'WIDTH'}}]},
        'top_module': 'Cpu', 'parameter_names': ['WIDTH']}}
    path = tmp_path / 'request.json'
    path.write_text(json.dumps(request))
    env = os.environ.copy()
    env['PYTHONPATH'] = f'{NEUTRAL}{os.pathsep}{ROOT}'
    run = subprocess.run([sys.executable, '-m', 'processor_discover.cli', '-u',
                          'https://example.invalid/cpu', '-l', str(repo), '-p',
                          str(tmp_path / 'output'), '--variant-request', str(path),
                          '--max-variants', '1', '--run-timeout', '30',
                          '--output-mode', 'json'], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert run.returncode == 2
    assert json.loads(run.stdout)['status'] == 'input_error'
    assert not (tmp_path / 'output').exists()


def test_duplicate_inferred_domain_names_are_rejected(tmp_path, monkeypatch):
    from processor_discover.core import phase8_hdl_search

    (tmp_path / 'Cpu.sv').write_text('module Cpu(); endmodule\n')
    domain = SimpleNamespace(name='WIDTH')
    monkeypatch.setattr(phase8_hdl_search, 'infer_sv_domain_evidence',
                        lambda *args, **kwargs: SimpleNamespace(evidence=(domain, domain)))
    request = SimpleNamespace(top_file=None, top_module='Cpu', family='cpu',
                              parameter_names=('WIDTH',))
    with pytest.raises(phase8_hdl_search.SearchInputError,
                       match='duplicate parameter domain names'):
        phase8_hdl_search._source_domains(tmp_path, request, 1)


def test_malformed_requested_application_is_input_error_before_job(tmp_path, monkeypatch):
    from processor_discover.core import phase8_hdl_search

    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Cpu.sv').write_text('module Cpu #(parameter int WIDTH = 8)(); endmodule\n')
    args = SimpleNamespace(max_variants=1, run_timeout=30, local_repo=str(repo),
                           config_path=str(tmp_path / 'out'))
    raw = {'schema_version': '1.0', 'search': {
        'family': 'cpu', 'catalog': {'parameters': [{
            'name': 'WIDTH', 'type': 'int', 'application': None}]},
        'top_module': 'Cpu', 'parameter_names': ['WIDTH']}}
    monkeypatch.setattr(phase8_hdl_search, 'generate_processor_config',
                        lambda *args, **kwargs: pytest.fail('malformed input launched a job'))
    with pytest.raises(phase8_hdl_search.SearchInputError,
                       match='application must be an object'):
        phase8_hdl_search.run_local_hdl_search(args, raw)
    assert not (tmp_path / 'out').exists()


@pytest.mark.skipif(not shutil.which('verilator') or not NEUTRAL.exists(),
                    reason='Verilator or neutral contract unavailable')
def test_reviewed_stage_macro_search_has_exact_effective_inputs(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'Cpu.sv').write_text(
        'module Cpu #(parameter int WIDTH = 8)(input logic clk, output logic ready);\n'
        '`ifndef __UARTSPEED__\n missing_speed u0();\n`endif\n'
        'if (`__UARTSPEED__ != 115200) begin : bad_speed\n wrong_speed u1();\nend\n'
        'assign ready = clk;\nendmodule\n')
    rows = [
        {'id': 'parameter:144', 'name': '__BIG__', 'type': 'bool',
         'application': {'kind': 'stage_define', 'stage': 'simulation',
                         'target': '__BIG__', 'neutral_path': 'tool_options.simulation.defines'}},
        {'id': 'parameter:153', 'name': '__UARTSPEED__', 'type': 'int',
         'application': {'kind': 'stage_define', 'stage': 'simulation',
                         'target': '__UARTSPEED__', 'neutral_path': 'tool_options.simulation.defines'}},
        {'name': 'WIDTH', 'type': 'int', 'application':
         {'kind': 'verilog_top_param', 'target': 'WIDTH'}},
    ]
    search = {'family': 'darkriscv', 'catalog': {'parameters': rows},
              'top_module': 'Cpu', 'parameter_names': ['__BIG__', '__UARTSPEED__', 'WIDTH'],
              'seed': {'kind': 'explicit', 'selected_values':
                       {'__BIG__': True, '__UARTSPEED__': 115200}}}
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'schema_version': '1.0', 'search': search}))
    command = [sys.executable, '-m', 'processor_discover.cli', '-u',
               'https://example.invalid/cpu', '-l', str(repo), '-p', str(tmp_path / 'out'),
               '--core-name', 'cpu', '--variant-request', str(request),
               '--output-mode', 'json', '--define-mode', 'strict',
               '--max-variants', '2', '--run-timeout', '30']
    env = os.environ.copy()
    env['PYTHONPATH'] = f'{NEUTRAL}{os.pathsep}{ROOT}'
    run = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    data = json.loads(run.stdout)
    assert [a['selected_values']['__BIG__'] for a in data['attempts']] == [True, False]
    assert all(row['config_path'] is None and row['report_path'] is None
               for row in data['untried'])
    for attempt, row in zip(data['attempts'], data['variants']):
        report = json.loads(Path(row['report_path']).read_text())
        neutral = json.loads(Path(row['config_path']).read_text())
        assert report['parameter_search']['attempt'] == attempt
        assert row['variant_id'] == attempt['variant_id'] == Path(row['config_path']).stem
        assert neutral['design']['selected_values'] == {'WIDTH': 8}
        assert attempt['selected_values']['WIDTH'] == 8
        expected = ['__UARTSPEED__=115200']
        if attempt['selected_values']['__BIG__']:
            expected.insert(0, '__BIG__')
        assert attempt['stage_defines'] == expected
        assert neutral['tool_options']['simulation']['defines'] == expected
        assert any(all('-D' + token in inv['argv'] for token in expected)
                   and ('-D__BIG__' in inv['argv']) == ('__BIG__' in expected)
                   and '-GWIDTH=8' in inv['argv']
                   for candidate in report['candidates'] for inv in candidate['invocations']
                   if inv['command'].startswith('verilator') and inv['outcome'] == 'success')
    assert data['attempts'][0]['variant_id'] != data['attempts'][1]['variant_id']

    rows[0]['application']['target'] = 'UNREVIEWED'
    request.write_text(json.dumps({'schema_version': '1.0', 'search': search}))
    bad_output = tmp_path / 'bad-out'
    bad_command = command.copy()
    bad_command[bad_command.index('-p') + 1] = str(bad_output)
    bad = subprocess.run(bad_command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert bad.returncode == 2
    assert json.loads(bad.stdout)['status'] == 'input_error'
    assert not bad_output.exists()

    rows[0]['application']['target'] = '__BIG__'
    search.pop('seed')
    request.write_text(json.dumps({'schema_version': '1.0', 'search': search}))
    missing_output = tmp_path / 'missing-seed-out'
    missing_command = command.copy()
    missing_command[missing_command.index('-p') + 1] = str(missing_output)
    missing = subprocess.run(missing_command, cwd=ROOT, env=env,
                             capture_output=True, text=True)
    assert missing.returncode == 11
    missing_data = json.loads(missing.stdout)
    assert missing_data['jobs_used'] == 0 and missing_data['seed']['blocked']['code'] == 'missing_seed'
    assert not missing_output.exists()
