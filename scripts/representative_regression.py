"""Local-only representative fixture verifier and report comparator."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / 'tests/fixtures/d5e_pinned/manifest.json'


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def percentile95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, (95 * len(values) + 99) // 100 - 1)]


def compare(case: dict, report: dict | None, config: dict | None = None,
            canonical_exists: bool = False) -> list[str]:
    """Only pinned expectations may declare an outcome correct."""
    problems = []
    if not isinstance(report, dict):
        return ['incomplete_report']
    candidates = report.get('candidates')
    ranking = report.get('ranking')
    if not isinstance(candidates, list) or not isinstance(ranking, list):
        return ['incomplete_report']
    for row in candidates:
        if not all(k in row for k in ('top_module', 'candidate_id', 'status')):
            problems.append('incomplete_candidate')
    if (case['expected_candidates'] is None or case['expected_report'] is None or
            case.get('expected_ranking') is None or case.get('expected_false_positives') is None):
        problems.append('unreviewed_baseline')
        return problems
    actual = [{k: row.get(k) for k in ('top_module', 'candidate_id', 'status')} for row in candidates]
    if actual != case['expected_candidates']:
        problems.append('candidate_mismatch')
    actual_ranking = [{k: row.get(k) for k in ('top_module', 'candidate_id')} for row in ranking]
    if actual_ranking != case['expected_ranking']:
        problems.append('ranking_mismatch')
    for key, wanted in case['expected_report'].items():
        if report.get(key) != wanted:
            problems.append('report_' + key + '_mismatch')
    wanted_top = case['expected_top']
    validated = [row for row in candidates if row.get('status') == 'compilation_success']
    if case['expected_report'].get('final_status') == 'success':
        if not any(row.get('top_module') == wanted_top for row in validated):
            problems.append('correct_top_not_elaborated')
        selected = report.get('successful_candidate')
        if not isinstance(selected, dict) or selected.get('top_module') != wanted_top:
            problems.append('wrong_or_missing_selected_top')
        if not canonical_exists or not isinstance(config, dict) or (
            config.get('schema_version') != '2.0' or
            config.get('is_simulable') is not True or
            config.get('top_module') != wanted_top or
            not config.get('sim_files')
        ):
            problems.append('missing_or_invalid_canonical_config')
    elif report.get('successful_candidate') is not None or canonical_exists or config is not None:
        problems.append('unexpected_selected_candidate_or_config')
    false_positives = [row.get('top_module') for row in validated if row.get('top_module') != wanted_top]
    if false_positives != case['expected_false_positives']:
        problems.append('false_positive_mismatch')
    return problems


def inspect(case: dict, root: Path, versions: dict) -> list[str]:
    problems = []
    repo = root / case['repo_rel']
    config = root / case['config_rel']
    if not repo.is_dir() or not config.is_file():
        return ['absent_repo_or_config']
    if digest(config) != case['config_sha256']:
        problems.append('config_digest_changed')
    for relative, expected in case['source_sha256'].items():
        path = repo / relative
        if not path.is_file() or digest(path) != expected:
            problems.append('source_changed:' + relative)
    for relative in case['missing_sources']:
        if (repo / relative).exists():
            problems.append('previously_missing_source_appeared:' + relative)
    for suffix, expected in [('HEAD', case['revision']), ('HEAD^{tree}', case['tree'])]:
        result = subprocess.run(['git', '-C', str(repo), 'rev-parse', suffix], capture_output=True, text=True)
        if result.returncode or result.stdout.strip() != expected:
            problems.append('revision_or_tree_changed:' + suffix)
    # The fixture runs from git archive; untracked local build outputs such as
    # obj_dir do not enter it. Tracked edits, however, invalidate the pin.
    status = subprocess.run(['git', '-C', str(repo), 'status', '--porcelain', '--untracked-files=no'], capture_output=True, text=True)
    if status.returncode or status.stdout.splitlines():
        problems.append('tracked_checkout_dirty')
    binary = shutil.which(case['required_tool'])
    if binary is None:
        problems.append('tool_unavailable:' + case['required_tool'])
    else:
        version = subprocess.run([binary, '--version'], capture_output=True, text=True, timeout=5)
        line = (version.stdout or version.stderr).splitlines()
        if version.returncode or not line or line[0].strip() != versions[case['required_tool']]:
            problems.append('tool_version_changed:' + case['required_tool'])
    return problems


def run_case(case: dict, root: Path) -> dict:
    """Archive a pinned checkout to keep the corpus read-only."""
    repo = root / case['repo_rel']
    with tempfile.TemporaryDirectory(prefix='d5e-') as temporary:
        work = Path(temporary)
        archive = subprocess.run(['git', '-C', str(repo), 'archive', case['revision']], stdout=subprocess.PIPE, check=True)
        # tar reads from stdin; no checkout or config is modified.
        subprocess.run(['tar', '-xf', '-', '-C', str(work)], input=archive.stdout, check=True)
        output = work.parent / (work.name + '-out')
        start = time.perf_counter()
        command = [sys.executable, '-m', 'processor_discover.cli', '-u', 'local://'+case['id'],
                   '-l', str(work), '-p', str(output), '--core-name', case['id'],
                   '--max-candidates', '3', '--run-timeout', '30', '--output-mode', 'json']
        try:
            with open(work / 'discovery.log', 'w') as log:
                process = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1],
                                           stdout=subprocess.PIPE, stderr=log, text=True,
                                           start_new_session=True)
                try:
                    process.communicate(timeout=45)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.communicate()
                    raise TimeoutError('discovery exceeded outer 45-second deadline')
            report_path = output / 'discovery' / case['id'] / 'report.json'
            report = json.loads(report_path.read_text()) if report_path.is_file() else None
            canonical_path = output / (case['id'] + '.json')
            canonical_exists = canonical_path.is_file()
            config = json.loads(canonical_path.read_text()) if canonical_exists else None
            error = None if process.returncode in (0, 10, 11) else f'cli_exit_{process.returncode}'
        except Exception as exc:
            report, config, canonical_exists = None, None, False
            error = type(exc).__name__ + ': ' + str(exc)
        finally:
            shutil.rmtree(output, ignore_errors=True)
        return {'seconds': time.perf_counter()-start, 'report': report,
                'config': config, 'canonical_exists': canonical_exists, 'error': error}


def execute(manifest: dict, root: Path, selected: set[str]) -> dict:
    results = []
    for case in manifest['cases']:
        if case['id'] not in selected:
            continue
        issues = inspect(case, root, manifest['tool_versions'])
        if issues:
            results.append({'id': case['id'], 'status': 'blocked', 'reasons': issues})
            continue
        if case['kind'] == 'generated' and not case['generation']['rtl_available']:
            results.append({'id': case['id'], 'status': 'blocked', 'reasons': ['generated_rtl_unavailable']})
            continue
        run = run_case(case, root)
        if run['error'] and run['error'].startswith('TimeoutError: discovery exceeded outer'):
            reasons = ['outer_timeout']
        elif run['error']:
            reasons = ['execution_error:' + run['error']]
        else:
            reasons = compare(case, run['report'], run['config'], run['canonical_exists'])
        results.append({'id': case['id'], 'status': 'blocked' if reasons else 'pass',
                        'reasons': reasons, 'seconds': run['seconds'], 'report': run['report'],
                        'canonical_exists': run['canonical_exists'],
                        'canonical_top': run['config'].get('top_module') if isinstance(run['config'], dict) else None})
    times = [row['seconds'] for row in results if 'seconds' in row]
    return {'cases': results, 'timing': {'median_seconds': statistics.median(times) if times else None,
                                       'p95_seconds': percentile95(times) if times else None,
                                       'sample_count': len(times)}}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path)
    parser.add_argument('--case', action='append', required=True)
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text())
    root = args.root or Path(manifest['corpus_root_hint'])
    print(json.dumps(execute(manifest, root, set(args.case)), indent=2))
