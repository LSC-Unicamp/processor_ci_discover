"""Chisel generated RTL lint evidence in the saved discovery report."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

from processor_discover.core.config_generator import generate_processor_config


def _run_chisel(tmp_path, lint_code, *, generated_file=True, generator_attempts=False):
    (tmp_path / "Top.scala").write_text("object Top\n")
    (tmp_path / "inc").mkdir()
    output = tmp_path / "output"
    lint_calls = []

    def generate(_directory, _repo_name, invocation_evidence=None, execution_runner=None):
        if generator_attempts and invocation_evidence is not None:
            for argv, code, log in (
                (["sbt", "runMain pkg.Bad"], 2, "bad App failed\n"),
                (["sbt", "runMain pkg.Cpu"], 0, "generated RTL\n"),
            ):
                invocation_evidence.append({
                    "command": "sbt", "argv": argv, "cwd": str(tmp_path),
                    "input_files": ["Top.scala"], "raw_log": log,
                    "exit_code": code,
                    "outcome": "success" if code == 0 else "failure",
                    "reason": "generated RTL" if code == 0 else "bad App failed",
                })
        elif generated_file and invocation_evidence is not None:
            invocation_evidence.append({
                "command": "sbt", "argv": ["sbt", "runMain pkg.Cpu"],
                "cwd": str(tmp_path), "input_files": ["Top.scala"],
                "raw_log": "generated RTL\n", "exit_code": 0,
                "outcome": "success", "reason": "generated RTL",
            })
        if generated_file:
            (Path(_directory) / "Cpu.v").write_text("module Cpu; endmodule\n")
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
    assert [inv["command"] for inv in candidate["invocations"]] == ["sbt", "verilator"]
    lint = candidate["invocations"][-1]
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
    assert [i["outcome"] for i in candidate["invocations"]] == ["success", "success"]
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


def test_chisel_report_keeps_failed_generator_retry_before_final_lint(tmp_path):
    config, output, candidate, lint_calls = _run_chisel(tmp_path, 0, generator_attempts=True)
    invocations = candidate["invocations"]
    assert [item["command"] for item in invocations] == ["sbt", "sbt", "verilator"]
    assert [item["invocation_index"] for item in invocations] == [1, 2, 3]
    assert [item["outcome"] for item in invocations] == ["failure", "success", "success"]
    assert [item["exit_code"] for item in invocations] == [2, 0, 0]
    assert [item["argv"] for item in invocations[:2]] == [
        ["sbt", "runMain pkg.Bad"], ["sbt", "runMain pkg.Cpu"],
    ]
    assert [item["input_files"] for item in invocations[:2]] == [["Top.scala"], ["Top.scala"]]
    assert [item["cwd"] for item in invocations[:2]] == [str(tmp_path), str(tmp_path)]
    assert "bad App failed" in invocations[0]["raw_log"]
    assert (invocations[2]["argv"], invocations[2]["cwd"]) == lint_calls[0]
    assert candidate["status"] == "compilation_success"
    assert candidate["exit_code"] == 0
    assert config["is_simulable"] is True
    assert (output / "demo.json").exists()


def test_chisel_generator_exit_zero_without_rtl_is_not_final_validation(tmp_path):
    config, output, candidate, lint_calls = _run_chisel(
        tmp_path, 0, generated_file=False, generator_attempts=True
    )
    assert lint_calls == []
    assert [item["command"] for item in candidate["invocations"]] == ["sbt", "sbt"]
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] is None
    assert "missing generated source: Cpu.v" in candidate["errors"]
    assert config["is_simulable"] is False
    assert not (output / "demo.json").exists()
