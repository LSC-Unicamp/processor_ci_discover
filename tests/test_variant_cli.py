"""Focused assembled CLI checks for opt-in independent variant runs."""

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = "https://example.invalid/team/two-cpus.git"


def _run(repo, output, request=None, *extra):
    command = [sys.executable, "-m", "processor_discover.cli", "-u", SOURCE,
               "-l", str(repo), "-p", str(output), "--core-name", "two-cpus",
               "--output-mode", "json"]
    if request is not None:
        command += ["--variant-request", str(request)]
    return subprocess.run(command + list(extra), cwd=ROOT, capture_output=True,
                          text=True, check=False)


def _fixture(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CpuA.v").write_text("module CpuA(); endmodule\n")
    (repo / "CpuB.v").write_text("module CpuB(); endmodule\n")
    return repo


def _request(tmp_path, choices):
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"schema_version": "1.0", "variants": choices}))
    return path


def test_two_cpu_batch_and_legacy_bytes(tmp_path):
    repo = _fixture(tmp_path)
    output = tmp_path / "output"
    old = _run(repo, output, None, "--top-module", "CpuA")
    assert old.returncode == 0, old.stderr
    legacy = output / "two-cpus.json"
    old_bytes = legacy.read_bytes()
    request = _request(tmp_path, [{"top_module": "CpuA", "top_file": "CpuA.v"},
                                  {"top_module": "CpuB", "top_file": "CpuB.v"}])
    run = _run(repo, output, request, "--max-variants", "2")
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["status"] == "validated" and result["untried"] == []
    assert [row["status"] for row in result["variants"]] == ["validated", "validated"]
    assert len({row["candidate_id"] for row in result["variants"]}) == 2
    assert len({row["config_path"] for row in result["variants"]}) == 2
    for row, top in zip(result["variants"], ("CpuA", "CpuB")):
        config = json.loads(Path(row["config_path"]).read_text())
        report = json.loads(Path(row["report_path"]).read_text())
        assert config["elaboration"]["top"] == top
        assert config["source_sets"]["files"] == [f"{top}.v"]
        assert report["successful_candidate"]["candidate_id"] == row["candidate_id"]
    assert legacy.read_bytes() == old_bytes


def test_failed_sibling_cap_and_full_prevalidation(tmp_path):
    repo = _fixture(tmp_path)
    output = tmp_path / "output"
    request = _request(tmp_path, [{"top_module": "CpuA", "top_file": "CpuA.v"},
                                  {"top_module": "Absent"}, {"top_module": "CpuB"}])
    capped = _run(repo, output, request)
    assert capped.returncode == 0, capped.stderr
    capped_data = json.loads(capped.stdout)
    assert len(capped_data["variants"]) == 1
    assert [row["status"] for row in capped_data["untried"]] == ["untried", "untried"]
    valid_path = Path(capped_data["variants"][0]["config_path"])
    valid_bytes = valid_path.read_bytes()

    mixed = _run(repo, output, request, "--max-variants", "2")
    assert mixed.returncode == 14, mixed.stderr
    rows = json.loads(mixed.stdout)["variants"]
    assert [row["status"] for row in rows] == ["validated", "no_success"]
    assert rows[1]["config_path"] is None and rows[1]["report_path"]
    assert valid_path.read_bytes() == valid_bytes
    assert not (output / "two-cpus.json").exists()

    invalid = _request(tmp_path, [{"top_module": "CpuA"},
                                  {"top_module": "CpuB", "top_file": "../bad.v"}])
    before = sorted(str(p) for p in output.rglob("*"))
    rejected = _run(repo, output, invalid, "--max-variants", "1")
    assert rejected.returncode == 2
    assert json.loads(rejected.stdout)["status"] == "input_error"
    assert sorted(str(p) for p in output.rglob("*")) == before


def test_duplicate_top_requires_file_selection(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "left").mkdir()
    (repo / "right").mkdir()
    (repo / "left" / "Cpu.v").write_text("module Cpu(); endmodule\n")
    (repo / "right" / "Cpu.v").write_text("module Cpu(); endmodule\n")
    output = tmp_path / "output"
    request = _request(tmp_path, [{"top_module": "Cpu"},
                                  {"top_module": "Cpu", "top_file": "left/Cpu.v"}])
    run = _run(repo, output, request, "--max-variants", "2")
    assert run.returncode == 14, run.stderr
    rows = json.loads(run.stdout)["variants"]
    assert [row["status"] for row in rows] == ["no_success", "validated"]
    assert rows[0]["config_path"] is None
    assert json.loads(Path(rows[1]["config_path"]).read_text())["elaboration"]["top"] == "Cpu"
