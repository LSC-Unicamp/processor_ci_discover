"""Replay saved Bender preparation with the real, bounded no-network adapter."""

import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import run_preparation_command


MANIFEST = "package:\n  name: demo\n  authors: []\nsources:\n  - rtl/Cpu.sv\n"
RTL = "module Cpu; Missing child(); endmodule\n"
PIN = "bender 0.31.0"


def test_bender_saved_preparation_replays_across_roots(tmp_path):
    binary = shutil.which("bender")
    if binary is None:
        pytest.skip("Bender executable unavailable")
    version = subprocess.run([binary, "--version"], capture_output=True,
                             text=True, timeout=5)
    if version.returncode != 0 or version.stdout.strip() != PIN:
        pytest.skip(f"Bender pin mismatch: expected {PIN}, got {version.stdout.strip()!r}")

    reports = []
    roots = []
    for name in ("alpha", "beta"):
        root = tmp_path / name / "repo"
        (root / "rtl").mkdir(parents=True)
        (root / "Bender.yml").write_text(MANIFEST)
        (root / "rtl/Cpu.sv").write_text(RTL)
        output = tmp_path / name / "out"
        output.mkdir()
        generate_processor_config("https://example.invalid/demo", str(output),
                                  local_repo=str(root), top_module_override="Cpu",
                                  add_to_config=False, max_candidates=2)
        reports.append(json.loads((output / "discovery/demo/report.json").read_text()))
        roots.append(root)
        assert not (output / "demo.json").exists()

    a, b = reports
    assert a["report_id"] == b["report_id"]
    pa, pb = a["preparation_invocations"], b["preparation_invocations"]
    assert [p["replay_argv"] for p in pa] == [p["replay_argv"] for p in pb]
    assert [p["invocation_id"] for p in pa] == [p["invocation_id"] for p in pb]
    assert [p["outcome"] for p in pb] == ["success"] * 3
    assert [p["input_files"] for p in pb] == [["Bender.yml"]] * 3
    assert pa[1]["cwd"] != pb[1]["cwd"]
    assert pb[1]["cwd"] == str(roots[1])
    assert pb[1]["argv"] == ["bender", "checkout", "--dir", "."]
    assert pb[2]["argv"] == ["bender", "script", "flist", "--dir", ".", "--relative-path"]
    assert a["provenance"]["source_digests"] == b["provenance"]["source_digests"]
    assert b["provenance"]["source_digests"]["rtl/Cpu.sv"] == sha256(RTL.encode()).hexdigest()
    assert [c["files"] for c in a["candidates"]] == [c["files"] for c in b["candidates"]] == [["rtl/Cpu.sv"]]
    assert [c["status"] for c in b["candidates"]] == ["failure"]

    # Reconstruct the executable inputs from the second report in a fresh
    # copied checkout and disposable scratch root. Both commands use the same
    # sandbox policy as production; no unsandboxed producer execution.
    replay_root = tmp_path / "replay" / "repo"
    shutil.copytree(roots[1], replay_root)
    scratch = tmp_path / "replay" / "scratch"
    shutil.copytree(replay_root, scratch)
    for saved in pb[1:]:
        result = run_preparation_command(
            saved["replay_argv"], repo_root=replay_root,
            config_root=replay_root, scratch_root=scratch,
            timeout_seconds=30, output_limit_bytes=1024 * 1024,
        )
        assert result.sandbox_started and result.outcome == saved["outcome"]
        assert result.exit_code == saved["exit_code"]
        if saved["argv"][1] == "script":
            assert sha256(result.output).hexdigest() == saved["artifact_digests"][".bender_flist"]
            paths = [line for line in result.output.decode().splitlines() if line]
            assert paths == b["candidates"][0]["files"]
            assert [sha256((replay_root / path).read_bytes()).hexdigest() for path in paths] == [
                b["provenance"]["source_digests"][path] for path in paths
            ]
