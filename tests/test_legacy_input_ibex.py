"""Focused pinned legacy input route and fail-closed guards."""
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from processor_discover.core.config_generator import generate_processor_config

CONFIG = Path('/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/ibex.json')
SOURCE = Path('/home/gabcro/Code/Processor_CI/RV-Bench/cores/ibex')
REVISION = '19592a1fc7ba7e85427906cd4d86b8356b91a45d'


def test_pinned_legacy_selection_and_revision_guards(tmp_path, monkeypatch):
    if not CONFIG.is_file() or not SOURCE.is_dir():
        pytest.skip('pinned ibex input unavailable')
    monkeypatch.syspath_prepend('/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src')
    raw = json.loads(CONFIG.read_bytes())
    checkout = tmp_path / 'ibex'
    subprocess.run(['git', 'clone', '--quiet', '--local', '--no-hardlinks', str(SOURCE), str(checkout)], check=True)
    subprocess.run(['git', 'checkout', '--quiet', REVISION], cwd=checkout, check=True)
    request = {'config_path': str(CONFIG), 'config_sha256': hashlib.sha256(CONFIG.read_bytes()).hexdigest(),
               'source_revision': REVISION}
    with pytest.raises(ValueError, match='digest mismatch'):
        generate_processor_config(raw['repository'], str(tmp_path), local_repo=str(checkout),
                                  legacy_input={**request, 'config_sha256': '0' * 64})
    with pytest.raises(ValueError, match='pairing'):
        generate_processor_config(raw['repository'], str(tmp_path), local_repo=str(checkout),
                                  legacy_input={**request, 'source_revision': '0' * 40})
    from processor_discover.core.legacy_input import run_legacy_candidate
    # Exercise neutral resolution and schema-valid blocked evidence.
    from processor_discover.core.api import CandidateInvocationRecord
    def unavailable(argv, cwd, timeout, invocations, source_files):
        invocations.append(CandidateInvocationRecord(
            command='verilator', argv=argv, input_files=list(source_files),
            source_files=list(source_files), outcome='unavailable',
            reason='Verilator executable unavailable', cwd=cwd,
        ))
        return 127, '[UNAVAILABLE] Verilator executable unavailable'
    monkeypatch.setattr('processor_discover.core.legacy_input._run', unavailable)
    run_legacy_candidate(raw['repository'], str(tmp_path), str(checkout), request)
    report = json.loads((tmp_path / 'discovery/ibex/report.json').read_text())
    candidate = report['candidates'][0]
    assert candidate['source_sets']['files'] == raw['files']
    assert candidate['source_sets']['simulation']['effective_files'] == raw['sim_files']
    assert candidate['files'] == raw['sim_files']
    assert candidate['invocations'][0]['argv'][-8:] == raw['sim_files']
    assert report['core_input_digest'] == request['config_sha256']
    assert report['final_status'] == 'blocked'
