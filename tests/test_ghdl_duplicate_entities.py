"""Real duplicate VHDL entity attempts from the assembled generator."""

import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.fixture
def duplicate_repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for suffix in ("a", "b"):
        (root / f"core_{suffix}.vhd").write_text(
            "entity CpuCore is end entity CpuCore;\n"
            "architecture rtl of CpuCore is begin end architecture rtl;\n"
        )
    return root


def _run(root, out, limit=3):
    config = generate_processor_config(
        "https://example.invalid/demo", str(out), local_repo=str(root),
        max_candidates=limit,
    )
    report = json.loads((out / "discovery" / "demo" / "report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    return config, report


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="ghdl executable unavailable")
def test_duplicate_entities_have_distinct_real_analyze_and_elaborate_evidence(duplicate_repo, tmp_path):
    config, report = _run(duplicate_repo, tmp_path / "out")
    candidates = report["candidates"]
    assert [item["top_file"] for item in candidates] == ["core_a.vhd", "core_b.vhd"]
    assert len({item["candidate_id"] for item in candidates}) == 2
    assert [item["roles"][0] for item in candidates] == ["first_heuristic", "fallback"]
    assert all(item["status"] == "compilation_success" for item in candidates)
    workdirs = []
    for item in candidates:
        analyze, elaborate = item["invocations"]
        assert analyze["input_files"] == [item["top_file"]]
        assert analyze["argv"][1] == "-a" and item["top_file"] in analyze["argv"]
        assert elaborate["argv"][1] == "-e" and elaborate["argv"][-1] == "CpuCore"
        assert all(other["top_file"] not in analyze["argv"]
                   for other in candidates if other is not item)
        workdirs.append(next(arg for arg in analyze["argv"] if arg.startswith("--workdir=")))
    assert workdirs[0] != workdirs[1]
    assert report["successful_candidate"]["top_file"] == "core_a.vhd"
    assert config["is_simulable"] is True
    assert config["sim_files"] == ["core_a.vhd"]


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="ghdl executable unavailable")
def test_pair_limit_names_untried_vhdl_file(duplicate_repo, tmp_path):
    _, report = _run(duplicate_repo, tmp_path / "out", limit=1)
    assert [item["top_file"] for item in report["candidates"]] == ["core_a.vhd"]
    assert report["untried_candidates"] == [{
        "top_module": "CpuCore", "top_file": "core_b.vhd",
        "reason": "candidate_limit",
    }]
