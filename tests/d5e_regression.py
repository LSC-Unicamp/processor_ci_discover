"""Local-only Phase 5E representative fixture verifier and report comparator."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

MANIFEST = Path(__file__).parent / 'fixtures/d5e_pinned/manifest.json'


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def percentile95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, (95 * len(values) + 99) // 100 - 1)]


def compare(case: dict, report: dict) -> list[str]:
    """Only pinned expectations may declare an outcome correct."""
    problems = []
    candidates = report.get('candidates')
    ranking = report.get('ranking')
    if not isinstance(candidates, list) or not isinstance(ranking, list):
        return ['incomplete_report']
    for row in candidates:
        if not all(k in row for k in ('top_module', 'candidate_id', 'status')):
            problems.append('incomplete_candidate')
    if case['expected_candidates'] is None or case['expected_report'] is None:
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
    if not any(row.get('top_module') == wanted_top for row in validated):
        problems.append('correct_top_not_elaborated')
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
    status = subprocess.run(['git', '-C', str(repo), 'status', '--porcelain', '--untracked-files=normal'], capture_output=True, text=True)
    if status.stdout.splitlines() != case['checkout_status']:
        problems.append('checkout_status_changed')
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
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import generate_processor_config
    repo = root / case['repo_rel']
    with tempfile.TemporaryDirectory(prefix='d5e-') as temporary:
        work = Path(temporary)
        archive = subprocess.run(['git', '-C', str(repo), 'archive', case['revision']], stdout=subprocess.PIPE, check=True)
        # tar reads from stdin; no checkout or config is modified.
        subprocess.run(['tar', '-xf', '-', '-C', str(work)], input=archive.stdout, check=True)
        context = RunContext(repo_root=work)
        output = work.parent / (work.name + '-out')
        start = time.perf_counter()
        try:
            with open(work / 'discovery.log', 'w') as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                generate_processor_config('local://'+case['id'], str(output), local_repo=str(work),
                                          core_name=case['id'], context=context, max_candidates=3)
            report = json.loads(Path(context.report_path).read_text()) if context.report_path else None
            error = None
        except Exception as exc:
            report, error = None, type(exc).__name__ + ': ' + str(exc)
        finally:
            shutil.rmtree(output, ignore_errors=True)
        return {'seconds': time.perf_counter()-start, 'report': report, 'error': error}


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
        reasons = ['execution_error:' + run['error']] if run['error'] else compare(case, run['report'])
        results.append({'id': case['id'], 'status': 'blocked' if reasons else 'pass',
                        'reasons': reasons, 'seconds': run['seconds'], 'report': run['report']})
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
