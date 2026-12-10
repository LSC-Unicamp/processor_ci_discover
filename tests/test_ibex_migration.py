"""Focused opt-in migration and old CLI compatibility checks."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip('processor_ci_configuration_contracts')
from processor_ci_configuration_contracts import load_core, resolve_core_sources
from processor_discover.cli import main
from processor_discover.reporting.migration import MigrationError, migrate_core_config

EVIDENCE = Path(__file__).resolve().parents[1] / 'docs/evidence/cfg02-ibex/profile-report.json'
CONFIG = Path('/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/ibex.json')
DIGEST = '4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216'


def test_pinned_ibex_and_old_cli(tmp_path, capsys):
    target = tmp_path / 'core.json'
    assert main(['migrate', '--report', str(EVIDENCE), '--config', str(CONFIG),
                 '--config-sha256', DIGEST, '--config-version', '1.0.0',
                 '--output', str(target)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['report_id'] == json.loads(EVIDENCE.read_text())['report_id']
    document = json.loads(target.read_text())
    load_core(document)
    assert document['design'] == {'family': 'ibex', 'selected_values': {}}
    legacy = json.loads(CONFIG.read_text())
    assert resolve_core_sources(document, stage='normal')['rtl_files'] == legacy['files']
    assert resolve_core_sources(document, stage='simulation')['rtl_files'] == legacy['sim_files']
    assert '/tmp/' not in target.read_text()
    # Existing discovery parser still handles its established options.
    from processor_discover.cli import build_parser
    args = build_parser().parse_args(['-u', 'https://example.com/core', '-p', 'core', '-t', 'top'])
    assert args is not None


def test_unknown_major_and_unreviewed_profiles_leave_no_output(tmp_path, capsys):
    target = tmp_path / 'core.json'
    assert main(['migrate', '--report', str(EVIDENCE), '--config', str(CONFIG),
                 '--config-sha256', DIGEST, '--config-version', '2.0.0',
                 '--output', str(target)]) == 13
    assert json.loads(capsys.readouterr().out)['status'] == 'unsupported_version'
    assert not target.exists()
    for version, digest, status in [('2.0.0', DIGEST, 'unsupported_version'),
                                    ('1.0.0', '0' * 64, 'unsupported_profile')]:
        with pytest.raises(MigrationError) as exc:
            migrate_core_config(EVIDENCE, CONFIG, digest, version, target)
        assert exc.value.status == status
        assert not target.exists()
    for name in ('vexriscv', 'noel-v'):
        with pytest.raises(MigrationError):
            migrate_core_config(EVIDENCE, CONFIG, hashlib.sha256(name.encode()).hexdigest(),
                                '1.0.0', target)
        assert not target.exists()


def test_tampered_report_and_config_fail_closed(tmp_path):
    target = tmp_path / 'core.json'
    report = json.loads(EVIDENCE.read_text())
    report['successful_candidate']['compile_command'].append('--unreviewed')
    altered_report = tmp_path / 'report.json'
    altered_report.write_text(json.dumps(report))
    with pytest.raises(MigrationError):
        migrate_core_config(altered_report, CONFIG, DIGEST, '1.0.0', target)
    assert not target.exists()
    altered_config = tmp_path / 'ibex.json'
    altered_config.write_bytes(CONFIG.read_bytes() + b' ')
    with pytest.raises(MigrationError):
        migrate_core_config(EVIDENCE, altered_config, DIGEST, '1.0.0', target)
    assert not target.exists()


def test_opt_in_neutral_dependency_does_not_break_old_cli(tmp_path):
    root = Path(__file__).resolve().parents[1]
    blocker = tmp_path / 'without_contract' / 'processor_ci_configuration_contracts'
    blocker.mkdir(parents=True)
    (blocker / '__init__.py').write_text(
        "raise ModuleNotFoundError('contracts unavailable', name='processor_ci_configuration_contracts')\n")
    env = {**os.environ, 'PYTHONPATH': str(blocker.parent) + os.pathsep + str(root),
           'PYTHONNOUSERSITE': '1'}
    help_run = subprocess.run([sys.executable, '-m', 'processor_discover.cli', '--help'],
                              cwd=root, env=env, capture_output=True, text=True)
    assert help_run.returncode == 0
    assert '-u' in help_run.stdout
    target = tmp_path / 'core.json'
    migration = subprocess.run(
        [sys.executable, '-m', 'processor_discover.cli', 'migrate',
         '--report', str(EVIDENCE), '--config', str(CONFIG), '--config-sha256', DIGEST,
         '--config-version', '1.0.0', '--output', str(target)],
        cwd=root, env=env, capture_output=True, text=True,
    )
    assert migration.returncode == 11
    assert json.loads(migration.stdout)['status'] == 'unavailable'
    assert not target.exists()


def test_migration_cannot_overwrite_flat_input(tmp_path):
    flat = tmp_path / 'ibex.json'
    original = CONFIG.read_bytes()
    flat.write_bytes(original)
    with pytest.raises(MigrationError, match='output must differ'):
        migrate_core_config(EVIDENCE, flat, DIGEST, '1.0.0', flat)
    assert flat.read_bytes() == original
