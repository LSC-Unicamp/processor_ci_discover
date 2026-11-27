"""A failed Bluespec rerun invalidates only this core's prior publication."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.mark.parametrize("failure,expected_exit", [("bsc", 7), ("lint", 1)])
def test_failed_bluespec_rerun_removes_stale_core_outputs(tmp_path, failure, expected_exit):
    (tmp_path / "Top.bsv").write_text("module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    output.mkdir()
    canonical = output / "demo.json"
    canonical.write_text(json.dumps({"name": "demo", "is_simulable": True}))
    sibling = output / "other.json"
    sibling.write_text("other canonical\n")
    central = output / "config.json"
    central.mkdir()
    own_index = central / "demo.json"
    own_index.write_text("stale core index\n")
    other_index = central / "other.json"
    other_index.write_text("other core index\n")

    def generate(_directory, _repo_name, invocation_evidence=None, execution_runner=None, **kwargs):
        code = 7 if failure == "bsc" else 0
        invocation_evidence.append({
            "command": "bsc", "argv": ["bsc", "-verilog", "Top.bsv"],
            "cwd": str(tmp_path), "input_files": ["Top.bsv"],
            "raw_log": "bsc failed\n" if code else "generated\n",
            "exit_code": code, "outcome": "failure" if code else "success",
            "reason": "bsc failed" if code else "generated",
        })
        if failure == "bsc":
            return {
                "name": "demo", "folder": "demo", "files": [],
                "top_module": "mkTop", "is_simulable": False,
                "error": "Compilation failed: bsc failed",
            }
        (Path(_directory) / "mkTop.v").write_text("module mkTop; endmodule\n")
        return {
            "name": "demo", "folder": "demo", "files": ["mkTop.v"],
            "top_module": "mkTop", "is_simulable": True,
        }

    def run(argv, **_kwargs):
        if argv[0] == "git":
            return Mock(returncode=1, stdout="", stderr="")
        if "--version" in argv:
            return Mock(returncode=0, stdout="tool 1.0\n", stderr="")
        assert argv[0] == "verilator" and failure == "lint"
        return Mock(returncode=1, stdout="", stderr="lint failed\n")

    with patch("processor_discover.core.config_generator.process_bluespec_project", side_effect=generate), patch(
        "subprocess.run", side_effect=run
    ), patch("shutil.which", return_value="/usr/bin/verilator"):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    assert result["is_simulable"] is False
    assert not canonical.exists()
    assert not own_index.exists()
    assert sibling.read_text() == "other canonical\n"
    assert other_index.read_text() == "other core index\n"
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert report["successful_candidate"] is None
    assert report["candidates"][0]["exit_code"] == expected_exit


@pytest.mark.parametrize("empty_result", [{}, None])
def test_empty_bluespec_result_invalidates_prior_core_only(tmp_path, empty_result):
    (tmp_path / "Top.bsv").write_text("module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    output.mkdir()
    stale = output / "demo.json"
    stale.write_text("old config\n")
    sibling = output / "other.json"
    sibling.write_text("other config\n")
    central = output / "config.json"
    central.mkdir()
    own_index = central / "demo.json"
    own_index.write_text("old index\n")
    sibling_index = central / "other.json"
    sibling_index.write_text("other index\n")

    with patch("processor_discover.core.config_generator.process_bluespec_project", return_value=empty_result), patch(
        "subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="")
    ), patch("shutil.which", return_value=None):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    assert result == {}
    assert not stale.exists()
    assert not own_index.exists()
    assert sibling.read_text() == "other config\n"
    assert sibling_index.read_text() == "other index\n"
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert report["successful_candidate"] is None
    assert report["output_json"] is None
    assert len(report["candidates"]) == 1
    candidate = report["candidates"][0]
    assert candidate["top_module"] is None
    assert candidate["roles"] == []
    assert candidate["heuristic_rank"] == 0
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] is None
    assert candidate["compile_command"] == []
    assert candidate["invocations"] == []
    assert candidate["errors"] == ["Bluespec generation produced no RTL configuration"]
