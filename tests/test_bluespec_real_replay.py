"""Real BSC replay fixture; requires the pinned compiler and matching GHC runtime."""

import json
import os
import shutil
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import run_preparation_command


FIXTURE = Path(__file__).parent / "fixtures/report_bsc/Top.bsv"
VERSION_PIN = "2026.01"
BSC_SHA256 = "ee9097b89ba6d0a3d4d5b53a1ae5d539d674dc93903435cd5fe83ac06dbe8a5f"
FIXTURE_SHA256 = "36dda6599dffcefcb38321fb474869ab29b45c6ca85da24c16138aa35fc5d30d"


def test_bsc_saved_command_replays_across_roots(tmp_path, monkeypatch):
    assert sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256
    controlled_root = os.environ.get("DISCOVER_PHASE2A_BSC_ROOT")
    if not controlled_root:
        pytest.skip("pinned controlled BSC toolchain path was not supplied")
    bsc = Path(controlled_root) / "bin/bsc"
    bsc_core = Path(controlled_root) / "bin/core/bsc"
    if not bsc.is_file() or not bsc_core.is_file():
        pytest.skip("pinned controlled BSC toolchain is unavailable")
    if sha256(bsc_core.read_bytes()).hexdigest() != BSC_SHA256:
        pytest.skip("controlled BSC executable digest differs from pin")
    monkeypatch.setenv("DISCOVER_BSC_EXECUTABLE", str(bsc))
    version = subprocess.run([str(bsc), "-v"], capture_output=True, text=True, timeout=5)
    version_text = version.stdout + version.stderr
    if version.returncode != 0:
        pytest.skip(f"BSC runtime unavailable: {version_text.strip()[:300]}")
    if VERSION_PIN not in version_text:
        pytest.skip(f"BSC version differs from {VERSION_PIN}: {version_text.strip()[:150]}")

    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report-schema-v1.json").read_text())
    reports = []
    roots = []
    for name in ("alpha", "beta"):
        repo = tmp_path / name / "repo"
        repo.mkdir(parents=True)
        (repo / "Top.bsv").write_bytes(FIXTURE.read_bytes())
        output = tmp_path / name / "out"
        output.mkdir()
        generate_processor_config("https://example.invalid/demo", str(output),
                                  local_repo=str(repo), core_name="demo",
                                  add_to_config=False, max_candidates=2)
        report = json.loads((output / "discovery/demo/report.json").read_text())
        jsonschema.validate(report, schema)
        reports.append(report)
        roots.append(repo)

    a, b = reports
    assert a["report_id"] == b["report_id"]
    assert a["provenance"]["source_digests"] == b["provenance"]["source_digests"]
    assert b["provenance"]["source_digests"]["Top.bsv"] == FIXTURE_SHA256
    ca, cb = a["candidates"][0], b["candidates"][0]
    assert ca["candidate_id"] == cb["candidate_id"]
    ia = [item for item in ca["invocations"] if item["command"] == "bsc"]
    ib = [item for item in cb["invocations"] if item["command"] == "bsc"]
    assert ia and len(ia) == len(ib)
    assert [item["invocation_id"] for item in ia] == [item["invocation_id"] for item in ib]
    assert [item["replay_argv"] for item in ia] == [item["replay_argv"] for item in ib]
    saved = ib[-1]
    assert saved["outcome"] == "success" and saved["isolation_mode"] == "bubblewrap"
    digest = saved["artifact_digests"]["mkTop.v"]
    assert digest == sha256((roots[1] / "mkTop.v").read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory(prefix="dbr-") as temporary:
        scratch = Path(temporary) / "source"
        shutil.copytree(roots[1], scratch)
        (scratch / "mkTop.v").unlink()
        replay = run_preparation_command(saved["replay_argv"], roots[1],
                                         tmp_path / "beta/out", scratch,
                                         timeout_seconds=30, output_limit_bytes=1024 * 1024)
        assert replay.sandbox_started and replay.outcome == "success" and replay.exit_code == 0
        assert sha256((scratch / "mkTop.v").read_bytes()).hexdigest() == digest


def test_nested_bsc_output_is_captured_at_its_actual_source_path(tmp_path, monkeypatch):
    controlled_root = os.environ.get("DISCOVER_PHASE2A_BSC_ROOT")
    if not controlled_root:
        pytest.skip("pinned controlled BSC toolchain path was not supplied")
    bsc = Path(controlled_root) / "bin/bsc"
    bsc_core = Path(controlled_root) / "bin/core/bsc"
    if not bsc.is_file() or not bsc_core.is_file() or sha256(bsc_core.read_bytes()).hexdigest() != BSC_SHA256:
        pytest.skip("pinned controlled BSC executable is unavailable")
    monkeypatch.setenv("DISCOVER_BSC_EXECUTABLE", str(bsc))
    repo = tmp_path / "repo"
    source = repo / "src_Core/Core/Top.bsv"
    source.parent.mkdir(parents=True)
    source.write_bytes(FIXTURE.read_bytes())
    output = tmp_path / "out"
    output.mkdir()
    generate_processor_config("https://example.invalid/demo", str(output),
                              local_repo=str(repo), core_name="demo",
                              add_to_config=False, max_candidates=2)
    generated = repo / "src_Core/Core/mkTop.v"
    assert generated.is_file()
    report = json.loads((output / "discovery/demo/report.json").read_text())
    assert report["successful_candidate"] is not None
    candidate = report["successful_candidate"]
    assert candidate["top_module"] == "mkTop"
    bsc_invocations = [entry for entry in candidate["invocations"] if entry["command"] == "bsc"]
    assert bsc_invocations[-1]["artifact_digests"] == {
        "src_Core/Core/mkTop.v": sha256(generated.read_bytes()).hexdigest(),
    }
