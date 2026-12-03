"""The one reviewed private recipe remains a pinned, opt-in search route."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from processor_discover.core import phase8_hdl_search as search


PINNED = Path('/home/gabcro/Code/Processor_CI/RV-Bench/cores/VexRiscv')


def _request(value=None):
    body = {'family': 'vexriscv', 'catalog': {'parameters': [{
        'name': 'branch_prediction', 'type': 'enum', 'values': ['STATIC', 'DYNAMIC'],
        'application': {'kind': 'private_recipe', 'recipe': 'vexriscv'}}]},
        'top_module': 'VexRiscv', 'parameter_names': ['branch_prediction']}
    if value is not None:
        body['seed'] = {'kind': 'explicit', 'selected_values': {'branch_prediction': value}}
    return {'schema_version': '1.0', 'search': body}


def _args(repo, out):
    return SimpleNamespace(max_variants=1, run_timeout=30, local_repo=str(repo),
                           config_path=str(out), max_candidates=2,
                           processor_url='https://github.com/SpinalHDL/VexRiscv',
                           plot_graph=False, core_name='VexRiscv',
                           define_mode='legacy', define=[])


@pytest.mark.skipif(not PINNED.is_dir(), reason='pinned local fixture unavailable')
def test_wrong_private_value_blocks_without_generator_job(tmp_path, monkeypatch):
    def no_generator(*args, **kwargs):
        pytest.fail('wrong private value launched generator')
    monkeypatch.setattr(search, 'generate_processor_config', no_generator)
    code, result = search.run_local_hdl_search(_args(PINNED, tmp_path / 'out'),
                                                _request('DYNAMIC'))
    assert code == 11 and result['jobs_used'] == 0
    assert result['seed']['blocked']['code'] == 'unsupported_private_value'
    assert result['variants'] == [] and not (tmp_path / 'out').exists()


def test_changed_source_digest_blocks_without_generator_job(tmp_path, monkeypatch):
    source = tmp_path / 'repo/src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala'
    source.parent.mkdir(parents=True)
    source.write_text('object Changed {}\n')
    monkeypatch.setattr(search, 'generate_processor_config',
                        lambda *args, **kwargs: pytest.fail('changed source launched generator'))
    with pytest.raises(search.SearchBlockedError, match='source digest'):
        search.run_local_hdl_search(_args(tmp_path / 'repo', tmp_path / 'out'), _request())
    assert not (tmp_path / 'out').exists()


@pytest.mark.skipif(not PINNED.is_dir(), reason='pinned local fixture unavailable')
def test_changed_config_pin_blocks_before_sbt(tmp_path, monkeypatch):
    pytest.importorskip('processor_ci_configuration_contracts')
    altered = tmp_path / 'VexRiscv.json'
    altered.write_text(json.dumps({'name': 'VexRiscv', 'pre_script': 'changed'}))
    original = search._vexriscv_search_domain
    def wrong_config(repo, request, args):
        domain, reviewed = original(repo, request, args)
        return domain, {**reviewed, 'config_path': str(altered)}
    monkeypatch.setattr(search, '_vexriscv_search_domain', wrong_config)
    from processor_discover.core import config_generator
    monkeypatch.setattr(config_generator, 'run_preparation_command',
                        lambda *args, **kwargs: pytest.fail('changed config launched SBT'))
    code, result = search.run_local_hdl_search(_args(PINNED, tmp_path / 'out'), _request())
    assert code == 11 and result['jobs_used'] == 0
    assert result['attempts'][0]['outcome'] == 'blocked'
    assert 'config digest mismatch' in result['attempts'][0]['reason']
    assert result['variants'][0]['config_path'] is None
    assert not (tmp_path / 'out').exists()


def test_saved_generator_search_links_actual_jobs_and_neutral_variant():
    import jsonschema
    root = Path(__file__).resolve().parents[1]
    evidence = root / 'docs/evidence/phase8c-generator-search'
    report = json.loads((evidence / 'report.json').read_text())
    neutral = json.loads((evidence / 'neutral-config.json').read_text())
    jsonschema.validate(report, json.loads((root / 'schemas/report-schema-v1.json').read_text()))
    jsonschema.validate(neutral, json.loads((root / 'schemas/core-config-v1.1.json').read_text()))
    attempt = report['parameter_search']['attempt']
    invocations = report['successful_candidate']['invocations']
    assert report['final_status'] == 'success' and attempt['outcome'] == 'validated'
    assert [(item['command'], item['outcome']) for item in invocations] == [
        ('sbt', 'success'), ('verilator', 'success')]
    assert attempt['invocation_ids'] == [item['invocation_id'] for item in invocations]
    assert attempt['selected_values'] == neutral['design']['selected_values'] == {
        'branch_prediction': 'STATIC'}
    assert len(report['generator_recipes'][0]['source_to_output']) == 11
    assert report['generated_lineage']['edges'] and not report['generated_lineage']['errors']
    assert neutral['elaboration']['top'] == 'VexRiscv'
