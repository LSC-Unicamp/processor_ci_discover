"""Explicit, pinned legacy input candidate; never used by automatic discovery."""

import hashlib
import json
from pathlib import Path
import subprocess

from processor_discover.core.api import CandidateResult, propose_source_sets
from processor_discover.reporting.output import build_discovery_report, save_discovery_report
from ..runners.verilator_runner import _build_verilator_cmd, _run

_IBEX_CONFIG_SHA256 = '4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216'
_IBEX_SOURCE_REVISION = '19592a1fc7ba7e85427906cd4d86b8356b91a45d'
_RV_BENCH_PROFILE = 'rv_bench_rtl_validation'
_RV_BENCH_WARNINGS = (
    '-Wno-lint', '-Wno-fatal', '-Wno-style', '-Wno-UNOPTFLAT',
    '-Wno-UNDRIVEN', '-Wno-UNUSED', '-Wno-TIMESCALEMOD', '-Wno-PROTECTED',
    '-Wno-MODDUP', '-Wno-REDEFMACRO', '-Wno-BLKANDNBLK',
    '-Wno-SYMRSVDWORD', '-Wno-STMTDLY', '-Wno-SELRANGE',
)


def _rv_bench_ibex_command(root, files, include_dirs, top, language, extra_flags):
    """Pinned Ibex adapter for RV-Bench rtl_validation._validate_with_verilator."""
    command = ['verilator', '--lint-only', '-Wall', '--no-timing',
               '-Wno-PROCASSWIRE', '--relative-includes', '-DEN_EXCEPT',
               '-DEN_RVZICSR', '--language', language]
    if language.startswith('1800'):
        command.append('--sv')
    command.extend(f'-I{directory}' for directory in include_dirs)
    command.extend(_RV_BENCH_WARNINGS)
    command.extend(flag for flag in extra_flags if flag not in {'--build', '--lint-only'})
    command.extend(['--top-module', top])
    command.extend(str(root / file) for file in files)
    return command


def run_legacy_candidate(url, config_path, local_repo, request, context=None,
                         run_timeout=None):
    """Run one lint frontend on reviewed legacy simulation inputs.

    request requires config_path, config_sha256, and source_revision. The
    caller owns the reviewed choice; this path makes no manifest inference.
    """
    from processor_ci_configuration_contracts import load_legacy, resolve_core_sources

    if not local_repo:
        raise ValueError('legacy_input requires a local disposable source checkout')
    root = Path(local_repo).resolve()
    config = Path(request['config_path']).resolve()
    raw_bytes = config.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest != request['config_sha256']:
        raise ValueError('legacy config byte digest mismatch')
    if digest != _IBEX_CONFIG_SHA256 or request['source_revision'] != _IBEX_SOURCE_REVISION:
        raise ValueError('unsupported legacy ibex config/source pairing')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    if revision != request['source_revision']:
        raise ValueError('legacy config/source revision mismatch')
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=root, text=True).strip():
        raise ValueError('legacy source checkout must be clean')
    legacy = load_legacy(json.loads(raw_bytes), config_key=request.get('config_key', 'ibex'),
                         adapter_version='rv-bench-legacy-v1')
    raw = legacy.raw
    if raw.get('name') != legacy.config_key or raw.get('repository') != url:
        raise ValueError('legacy config identity mismatch')
    base = legacy.rtl_paths('normal')
    simulation = legacy.rtl_paths('simulation')
    if len(base) != len(set(base)) or len(simulation) != len(set(simulation)):
        raise ValueError('duplicate legacy source path')
    override = {'files': simulation,
                'reason': 'Reviewed legacy simulation source order differs from base order',
                'evidence_ref': 'coordination/cfg02-legacy-baseline-v1.json#cases/ibex',
                'review_target': 'CFG-02 ibex simulation source selection'}
    proposal = propose_source_sets(str(root), base, simulation_files=simulation,
                                   simulation_ordered_override=override)
    if proposal['status'] != 'proposed':
        raise ValueError('invalid legacy source proposal: ' + '; '.join(proposal['errors']))
    source_sets = {'files': proposal['files'], 'include_dirs': raw.get('include_dirs', []),
                   'stages': {'simulation': {key: proposal['simulation'][key]
                                             for key in ('exclude', 'include', 'ordered_override')}}}
    normal = resolve_core_sources({'source_sets': source_sets}, stage='normal', source_root=root)
    selected = resolve_core_sources({'source_sets': source_sets}, stage='simulation', source_root=root)
    if normal['rtl_files'] != base or selected['rtl_files'] != simulation:
        raise ValueError('neutral legacy source selection mismatch')
    flags = raw.get('extra_flags', []) + raw.get('simulation_extra_flags', [])
    if any(not isinstance(flag, str) or not flag.startswith('-') for flag in flags):
        raise ValueError('invalid legacy frontend flags')
    top = raw['top_module']
    if not isinstance(top, str) or not top:
        raise ValueError('invalid legacy top')
    language = raw.get('language_version', '1800-2023')
    if language not in {'1800-2017', '1800-2023'}:
        raise ValueError('unsupported legacy language version')
    profile = request.get('profile')
    if profile not in (None, _RV_BENCH_PROFILE):
        raise ValueError('unsupported legacy comparison profile')
    if profile == _RV_BENCH_PROFILE:
        flags = raw.get('extra_flags', [])
        argv = _rv_bench_ibex_command(root, selected['rtl_files'],
                                      selected['include_dirs'], top, language, flags)
        expected_sources = [str(root / file) for file in simulation]
    else:
        argv = _build_verilator_cmd(str(root), selected['rtl_files'], selected['include_dirs'],
                                   top, language, flags, preserve_order=True)
        expected_sources = simulation
    if argv[-len(simulation):] != expected_sources:
        raise ValueError('Verilator frontend changed reviewed source order')
    timeout = min(120, run_timeout) if run_timeout is not None else 120
    if context is not None:
        timeout = context.command_timeout(timeout)
    if timeout <= 0:
        raise ValueError('legacy candidate command budget exhausted')
    invocations = []
    code, log = _run(argv, str(root), timeout=timeout, invocations=invocations,
                     source_files=selected['rtl_files'])
    invocation = invocations[0]
    invocation.cwd = str(root)
    outcome, reason = invocation.outcome, invocation.reason
    if context is not None:
        context.note_invocation(invocation)
    candidate = CandidateResult(top_module=top, top_file=next((p for p in simulation if p.endswith('/' + top + '.sv')), None),
        roles=['requested'], status='compilation_success' if outcome == 'success' else 'failure',
        files=simulation, include_dirs=selected['include_dirs'], extra_flags=flags,
        build_context={'requested_stage': 'simulation', 'legacy_config_path': str(config),
                       'legacy_config_sha256': digest, 'legacy_canonical_digest': legacy.core_digest,
                       'source_revision': revision, 'comparison_profile': profile,
                       'field_states': {key: legacy.field_state(key) for key in
                           ('sim_files', 'source_files', 'include_dirs', 'extra_flags',
                            'simulation_extra_flags', 'parameters', 'generic_map')}},
        compile_command=argv, exit_code=code, errors=[reason] if reason else [],
        invocations=invocations, repo_root=str(root), source_sets=proposal)
    report = build_discovery_report(repo_name=legacy.config_key, repository_url=url,
        candidates=[candidate], successful_candidate=candidate if outcome == 'success' else None,
        output_json=None, repo_root=str(root), core_input_path=str(config))
    report.source_plan = {'effective_files': simulation, 'ordered_include_dirs': selected['include_dirs'],
                          'ordered_defines': [], 'edges': [], 'diagnostics': []}
    report.core_input_digest = digest
    report.stop_reason = {
        'timeout': 'command_timeout', 'output_limit': 'output_limit',
        'resource_limit': 'resource_limit', 'interrupted': 'interrupted',
    }.get(outcome, 'none')
    if context is not None and context.stop_reason != 'none':
        report.stop_reason = context.stop_reason
    report_path = save_discovery_report(report, str(Path(config_path) / 'discovery' / legacy.config_key), legacy.config_key)
    if context is not None:
        context.report_path = report_path
        context.report_data = json.loads(Path(report_path).read_text())
    return {}
