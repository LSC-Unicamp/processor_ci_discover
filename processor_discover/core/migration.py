"""Opt-in migration of the reviewed CFG-02 Ibex evidence to neutral core-config/v1."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

_EVIDENCE = Path(__file__).resolve().parents[2] / 'docs/evidence/cfg02-ibex'
_DIGEST = '4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216'
_REPORT_ID = '977a7d8e6b45892926dce22c2b096da5a4e9c8af90451ded7bfb06c81cf3d88d'
_REVISION = '19592a1fc7ba7e85427906cd4d86b8356b91a45d'
_PROFILE = 'rv_bench_rtl_validation'


class MigrationError(ValueError):
    def __init__(self, status: str, message: str):
        self.status = status
        super().__init__(message)


def migrate_core_config(report_path: str | Path, config_path: str | Path,
                        config_sha256: str, config_version: str,
                        output_path: str | Path) -> dict:
    """Validate pinned saved evidence and atomically write one portable v1 document."""
    if config_version != '1.0.0':
        raise MigrationError('unsupported_version', f'unsupported core config version: {config_version}')
    if config_sha256 != _DIGEST:
        raise MigrationError('unsupported_profile', 'unreviewed config digest')
    target = Path(output_path)
    if target.resolve() in {Path(config_path).resolve(), Path(report_path).resolve()}:
        raise MigrationError('invalid_evidence', 'migration output must differ from its inputs')
    try:
        from processor_ci_configuration_contracts import (
            load_core, load_legacy, project_selected_values, resolve_core_sources,
        )
    except ImportError as exc:
        raise MigrationError('unavailable', 'neutral configuration contracts are unavailable') from exc
    raw_bytes = Path(config_path).read_bytes()
    if hashlib.sha256(raw_bytes).hexdigest() != _DIGEST:
        raise MigrationError('invalid_evidence', 'config byte digest mismatch')
    report = json.loads(Path(report_path).read_text(encoding='utf-8'))
    accepted = json.loads((_EVIDENCE / 'profile-report.json').read_text(encoding='utf-8'))
    comparison = json.loads((_EVIDENCE / 'profile-comparison.json').read_text(encoding='utf-8'))
    if report != accepted or report.get('report_id') != _REPORT_ID:
        raise MigrationError('invalid_evidence', 'report differs from accepted pinned report')
    candidate = report['successful_candidate']
    context = candidate['build_context']
    invocation = candidate['invocations'][0]
    if not (report['final_status'] == 'success' and report['source_dirty'] is False
            and report['source_revision'] == _REVISION
            and report['core_input_digest'] == _DIGEST
            and report['repo_name'] == 'ibex'
            and candidate['status'] == 'compilation_success'
            and candidate['exit_code'] == 0
            and context['comparison_profile'] == _PROFILE
            and context['source_revision'] == _REVISION
            and context['legacy_config_sha256'] == _DIGEST
            and comparison['config_sha256'] == _DIGEST
            and comparison['source_revision'] == _REVISION
            and comparison['source_stage'] == 'simulation'
            and comparison['argv_equal'] is True
            and comparison['cwd_equal'] is True
            and comparison['comparison']['outcome_equal'] is True
            and comparison['native']['argv'] == comparison['discover']['argv'] == candidate['compile_command'] == invocation['argv']
            and comparison['native']['cwd'] == comparison['discover']['cwd'] == invocation['cwd']
            and comparison['discover']['outcome'] == invocation['outcome'] == 'success'
            and comparison['native']['ok'] is True
            and comparison['discover']['exit_code'] == invocation['exit_code'] == 0):
        raise MigrationError('invalid_evidence', 'reviewed identity or effective job mismatch')
    legacy = load_legacy(json.loads(raw_bytes), config_key='ibex', adapter_version='rv-bench-legacy-v1')
    raw = legacy.raw
    base, simulation = legacy.rtl_paths('normal'), legacy.rtl_paths('simulation')
    if (raw['name'] != 'ibex' or raw['repository'] != report['repository_url']
            or len(base) != 58 or len(simulation) != 8
            or candidate['top_module'] != raw['top_module']
            or candidate['files'] != simulation
            or comparison['native_all_files'] != simulation
            or comparison['discover_files'] != simulation
            or candidate['source_sets']['files'] != base
            or candidate['include_dirs'] != raw['include_dirs']
            or report['source_plan']['effective_files'] != simulation
            or report['source_plan']['ordered_include_dirs'] != raw['include_dirs']):
        raise MigrationError('invalid_evidence', 'legacy sources or report projection mismatch')
    if raw.get('param_family') != 'ibex' or raw.get('parameters') != {}:
        raise MigrationError('invalid_evidence', 'unreviewed selected values')
    projection = project_selected_values(
        family='ibex', selected_values=raw['parameters'],
        catalog={'parameters': []}, original_top=raw['top_module'],
    )
    if projection['top_module'] != candidate['top_module'] or projection['bindings']:
        raise MigrationError('invalid_evidence', 'selected-value projection differs')
    # Simulation is a strict subset with a reviewed order different from the base.
    source_sets = {'files': base, 'include_dirs': raw['include_dirs'], 'stages': {
        'simulation': {'exclude': [p for p in base if p not in simulation],
                       'ordered_override': {'files': simulation,
                           'reason': 'Reviewed Ibex simulation source order',
                           'evidence_ref': 'docs/evidence/cfg02-ibex/profile-comparison.json',
                           'review_target': 'CFG-02 Ibex RV-Bench rtl_validation'}}}}
    document = {'kind': 'core-config', 'schema_version': '1.0.0',
                'config_key': 'ibex', 'name': raw['name'], 'folder': raw['folder'],
                'repository': raw['repository'], 'source_revision': _REVISION,
                'source_sets': source_sets, 'elaboration': {'top': raw['top_module']},
                'design': {'family': 'ibex', 'selected_values': raw['parameters']}}
    load_core(document, config_key='ibex')
    if (resolve_core_sources(document, stage='normal')['rtl_files'] != base
            or resolve_core_sources(document, stage='simulation')['rtl_files'] != simulation
            or resolve_core_sources(document, stage='simulation')['include_dirs'] != raw['include_dirs']):
        raise MigrationError('invalid_evidence', 'neutral resolution differs from legacy')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent,
                                     prefix=f'.{target.name}.', delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(document, handle, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    os.replace(temporary, target)
    return {'status': 'migrated', 'config_path': str(target),
            'report_path': str(report_path), 'report_id': _REPORT_ID,
            'config_version': '1.0.0'}
