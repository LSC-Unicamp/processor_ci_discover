"""Chisel generated RTL lint evidence in the saved discovery report."""

import json
from unittest.mock import Mock, patch

from processor_discover.core.config_generator import generate_processor_config


def _run_chisel(tmp_path, lint_code, *, generated_file=True):
    (tmp_path / "Top.scala").write_text("object Top\n")
    (tmp_path / "inc").mkdir()
    output = tmp_path / "output"
    lint_calls = []

    def generate(_directory, _repo_name):
        if generated_file:
            (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
        return {
            "name": "demo", "folder": "demo", "files": ["Cpu.v"],
            "top_module": "Cpu", "include_dirs": ["inc"], "is_simulable": True,
        }

    def run(argv, **kwargs):
        if argv[0] == "git":
            return Mock(returncode=1, stdout="", stderr="")
        if "--version" in argv:
            return Mock(returncode=0, stdout="tool 1.0\n", stderr="")
        assert argv[0] == "verilator"
        lint_calls.append((list(argv), kwargs.get("cwd")))
        return Mock(returncode=lint_code, stdout="", stderr="lint failed\n" if lint_code else "")

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate), patch(
        "subprocess.run", side_effect=run
    ), patch("shutil.which", return_value="/usr/bin/verilator"):
        config = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    return config, output, report["candidates"][0], lint_calls


def test_chisel_lint_failure_is_final_candidate_failure(tmp_path):
    config, output, candidate, lint_calls = _run_chisel(tmp_path, 1)
    assert len(lint_calls) == 1
    assert len(candidate["invocations"]) == 1
    lint = candidate["invocations"][0]
    assert (lint["argv"], lint["cwd"]) == lint_calls[0]
    assert lint["command"] == "verilator"
    assert lint["input_files"] == ["Cpu.v"]
    assert lint["include_dirs"] == ["inc"]
    assert candidate["include_dirs"] == ["inc"]
    assert candidate["compile_command"] == lint["argv"]
    assert lint["outcome"] == "failure"
    assert lint["exit_code"] == 1
    assert "lint failed" in lint["raw_log"]
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] == 1
    assert "lint failed" in candidate["errors"]
    assert config["is_simulable"] is False
    assert not (output / "demo.json").exists()


def test_chisel_lint_success_records_validation_level(tmp_path):
    config, output, candidate, lint_calls = _run_chisel(tmp_path, 0)
    assert len(lint_calls) == 1
    assert [i["outcome"] for i in candidate["invocations"]] == ["success"]
    assert candidate["status"] == "compilation_success"
    assert candidate["exit_code"] == 0
    assert config["discovery"]["validation_gate"]["level"] == "verilator_lint"
    assert config["is_simulable"] is True
    assert (output / "demo.json").exists()


def test_chisel_missing_generated_file_has_no_lint_invocation(tmp_path):
    config, output, candidate, lint_calls = _run_chisel(tmp_path, 0, generated_file=False)
    assert lint_calls == []
    assert candidate["invocations"] == []
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] is None
    assert candidate["compile_command"] == []
    assert candidate["errors"] == ["missing generated source: Cpu.v"]
    assert config["is_simulable"] is False
    assert not (output / "demo.json").exists()
