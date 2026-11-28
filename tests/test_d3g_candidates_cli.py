"""Assembled Phase 3D inspection-only CLI contract."""

import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schemas/candidates-list-schema-v1.json").read_text())


def _run(*args, no_tools=False):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    if no_tools:
        env["PATH"] = ""
    return subprocess.run(
        [sys.executable, "-m", "processor_discover.cli", "candidates", *map(str, args)],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )


def _duplicate_repo(tmp_path):
    repo = tmp_path / "repo"
    for branch in ("rv32", "rv64"):
        source = repo / branch / "CpuCore.sv"
        source.parent.mkdir(parents=True)
        source.write_text("module CpuCore(input logic clk); endmodule\n")
    return repo


def test_duplicate_declarations_are_distinct_without_tools_or_mutation(tmp_path):
    repo = _duplicate_repo(tmp_path)
    before = sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*"))
    result = _run("--local-repo", repo, "--top-module", "CpuCore", no_tools=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    jsonschema.validate(data, SCHEMA)
    assert result.stderr == ""
    records = data["candidates"]
    assert len(records) == 2
    assert [item["top_file"] for item in records] == [
        "rv32/CpuCore.sv", "rv64/CpuCore.sv",
    ]
    assert len({item["candidate_id"] for item in records}) == 2
    assert all("requested" in item["roles"] for item in records)
    assert sum("first_heuristic" in item["roles"] for item in records) == 1
    assert all(item["files"] == [] and item["include_dirs"] == [] for item in records)
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")) == before
    assert not list(tmp_path.rglob("report.json"))
    assert not list(tmp_path.rglob("config.json"))


def test_requested_unknown_and_text_output(tmp_path):
    repo = _duplicate_repo(tmp_path)
    machine = _run("--local-repo", repo, "--top-module", "MissingTop")
    assert machine.returncode == 0
    data = json.loads(machine.stdout)
    jsonschema.validate(data, SCHEMA)
    assert data["candidates"][0]["top_module"] == "MissingTop"
    assert data["candidates"][0]["top_file"] is None
    assert data["candidates"][0]["reasons"] == ["requested_top_not_found"]
    assert len([item for item in data["candidates"] if item["top_module"] == "CpuCore"]) == 2
    text = _run("--local-repo", repo, "--output-mode", "text")
    assert text.returncode == 0 and text.stderr == ""
    assert "Total candidates: 2" in text.stdout
    assert "rv32/CpuCore.sv" in text.stdout and "rv64/CpuCore.sv" in text.stdout


def test_input_error_and_legacy_parser(tmp_path):
    missing = _run("--local-repo", tmp_path / "missing")
    assert missing.returncode == 2
    assert missing.stdout == "" and "does not exist" in missing.stderr
    legacy = subprocess.run(
        [sys.executable, "-m", "processor_discover.cli", "--help"],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    assert legacy.returncode == 0 and "--processor-url" in legacy.stdout
