"""A failed Chisel rerun invalidates only this core's published config."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.mark.parametrize("failure,expected_exit", [("generation", None), ("lint", 1)])
def test_failed_chisel_rerun_removes_stale_core_outputs(tmp_path, failure, expected_exit):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    output.mkdir()
    canonical = output / "demo.json"
    canonical.write_text(json.dumps({"name": "demo", "is_simulable": True}))
    other_canonical = output / "other.json"
    other_canonical.write_text("other canonical\n")
    central = output / "config.json"
    central.mkdir()
    own_index = central / "demo.json"
    own_index.write_text("stale core index\n")
    other_index = central / "other.json"
    other_index.write_text("other core index\n")

    def generate(_directory, _repo_name, invocation_evidence=None, execution_runner=None):
        if failure == "generation":
            invocation_evidence.append({
                "command": "sbt", "argv": ["sbt", "runMain pkg.Top"],
                "cwd": str(tmp_path), "input_files": ["Top.scala"],
                "raw_log": "generation failed\n", "exit_code": 7,
                "outcome": "failure", "reason": "generation failed",
            })
            return None
        (Path(_directory) / "Cpu.v").write_text("module Cpu; endmodule\n")
        invocation_evidence.append({
            "command": "sbt", "argv": ["sbt", "runMain pkg.Top"],
            "input_files": ["Top.scala"], "raw_log": "generated\n",
            "exit_code": 0, "outcome": "success",
        })
        return {
            "name": "demo", "folder": "demo", "files": ["Cpu.v"],
            "top_module": "Cpu", "is_simulable": True,
        }

    def run(argv, **_kwargs):
        if argv[0] == "git":
            return Mock(returncode=1, stdout="", stderr="")
        if "--version" in argv:
            return Mock(returncode=0, stdout="tool 1.0\n", stderr="")
        assert argv[0] == "verilator" and failure == "lint"
        return Mock(returncode=1, stdout="", stderr="lint failed\n")

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate), patch(
        "subprocess.run", side_effect=run
    ), patch("shutil.which", return_value="/usr/bin/verilator"):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=True,
        )

    assert result == {} or result["is_simulable"] is False
    assert not canonical.exists()
    assert not own_index.exists()
    assert other_canonical.read_text() == "other canonical\n"
    assert other_index.read_text() == "other core index\n"
    assert central.is_dir()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert report["successful_candidate"] is None
    assert report["candidates"][0]["exit_code"] == expected_exit


def test_failed_chisel_does_not_follow_symlinked_central_index(tmp_path):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    output.mkdir()
    (output / "demo.json").write_text("stale canonical\n")
    external_index = tmp_path / "external-index"
    external_index.mkdir()
    external_entry = external_index / "demo.json"
    external_entry.write_text("external core\n")
    (output / "config.json").symlink_to(external_index, target_is_directory=True)

    with patch("processor_discover.core.config_generator.process_chisel_project", return_value=None), patch(
        "subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="")
    ), patch("shutil.which", return_value=None):
        generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    assert not (output / "demo.json").exists()
    assert external_entry.read_text() == "external core\n"
    assert (output / "config.json").is_symlink()
    assert (output / "discovery" / "demo" / "report.json").exists()
