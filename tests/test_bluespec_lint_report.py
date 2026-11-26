"""Generated Bluespec RTL lint and report-write failure evidence."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

from processor_discover.core.config_generator import generate_processor_config


def _run_bluespec(
    tmp_path: Path,
    lint_code: int = 0,
    *,
    save_error: bool = False,
    lint_timeout: bool = False,
    verilator_missing: bool = False,
):
    (tmp_path / "Top.bsv").write_text("module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs.get("cwd")))
        if argv[0] == "bsc":
            (tmp_path / "mkTop.v").write_text("module mkTop; endmodule\n")
            return Mock(returncode=0, stdout="generated\n", stderr="")
        if argv[0] == "git":
            return Mock(returncode=1, stdout="", stderr="")
        if "--version" in argv:
            return Mock(returncode=0, stdout="tool 1.0\n", stderr="")
        assert argv[0] == "verilator"
        if lint_timeout:
            raise subprocess.TimeoutExpired(argv, 240, output=b"partial lint output\n")
        return Mock(returncode=lint_code, stdout="", stderr="lint failed\n" if lint_code else "")

    def fake_which(tool):
        if tool == "verilator":
            return None if verilator_missing else "/usr/bin/verilator"
        return None

    with patch("subprocess.run", side_effect=fake_run), patch("shutil.which", side_effect=fake_which):
        if save_error:
            with patch("processor_discover.core.config_generator.save_discovery_report", side_effect=ValueError("report write failed")):
                config = generate_processor_config("https://example.invalid/demo", str(output), local_repo=str(tmp_path), core_name="demo", add_to_config=False)
        else:
            config = generate_processor_config("https://example.invalid/demo", str(output), local_repo=str(tmp_path), core_name="demo", add_to_config=False)
    return config, output, calls


def test_bsc_success_lint_failure_has_final_invocation_and_exit(tmp_path):
    config, output, calls = _run_bluespec(tmp_path, lint_code=1)
    candidate = json.loads((output / "discovery" / "demo" / "report.json").read_text())["candidates"][0]
    assert [i["command"] for i in candidate["invocations"]] == ["bsc", "verilator"]
    tool_calls = [(argv, cwd) for argv, cwd in calls if argv[0] == "bsc" or (argv[0] == "verilator" and "--version" not in argv)]
    assert [(i["argv"], i["cwd"]) for i in candidate["invocations"]] == tool_calls
    assert candidate["invocations"][1]["outcome"] == "failure"
    assert candidate["invocations"][1]["exit_code"] == 1
    assert "lint failed" in candidate["invocations"][1]["raw_log"]
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] == 1
    assert config["is_simulable"] is False
    assert "_lint_exit_code" not in config
    assert not (output / "demo.json").exists()


def test_bsc_success_lint_success_records_both_gates(tmp_path):
    config, output, _ = _run_bluespec(tmp_path, lint_code=0)
    candidate = json.loads((output / "discovery" / "demo" / "report.json").read_text())["candidates"][0]
    assert [i["command"] for i in candidate["invocations"]] == ["bsc", "verilator"]
    assert [i["outcome"] for i in candidate["invocations"]] == ["success", "success"]
    assert candidate["status"] == "compilation_success"
    assert candidate["exit_code"] == 0
    assert config["is_simulable"] is True
    assert "_lint_exit_code" not in config


def test_bsc_success_lint_timeout_keeps_partial_output_and_null_exit(tmp_path):
    config, output, _ = _run_bluespec(tmp_path, lint_code=0, lint_timeout=True)
    candidate = json.loads((output / "discovery" / "demo" / "report.json").read_text())["candidates"][0]
    lint = candidate["invocations"][-1]
    assert lint["command"] == "verilator"
    assert lint["outcome"] == "timeout"
    assert lint["raw_log"] == "partial lint output\n"
    assert lint["exit_code"] is None
    assert candidate["status"] == "inconclusive"
    assert candidate["exit_code"] is None
    assert config["is_simulable"] is False


def test_report_write_failure_is_visible(tmp_path, capsys):
    _run_bluespec(tmp_path, lint_code=1, save_error=True)
    assert "report write failed" in capsys.readouterr().err


def test_bsc_success_verilator_unavailable(tmp_path):
    config, output, calls = _run_bluespec(tmp_path, lint_code=0, verilator_missing=True)
    candidate = json.loads((output / "discovery" / "demo" / "report.json").read_text())["candidates"][0]
    invocations = candidate["invocations"]
    assert [i["command"] for i in invocations] == ["bsc", "verilator"]
    lint = invocations[1]
    assert lint["outcome"] == "unavailable"
    assert lint["exit_code"] is None
    assert lint["raw_log"] == ""
    assert lint["reason"] == "Verilator is unavailable for generated RTL validation"
    assert lint["argv"] == [
        "verilator", "--lint-only", "--no-timing", "-Wno-fatal",
        "--top-module", "mkTop", "./mkTop.v",
    ]
    assert lint["input_files"] == ["./mkTop.v"]
    assert lint["include_dirs"] == []
    assert lint["cwd"] == str(tmp_path)
    assert candidate["status"] == "inconclusive"
    assert candidate["exit_code"] is None
    assert config["is_simulable"] is False
    discovery = config["discovery"]
    assert discovery["has_successful_candidate"] is False
    assert discovery["validation_gate"]["passed"] is False
    assert discovery["validation_gate"]["level"] == "verilator_lint"
    assert discovery["validation_gate"]["evidence"] == "Verilator is unavailable for generated RTL validation"
    assert not (output / "demo.json").exists()
    # No lint subprocess should have been called
    lint_calls = [c for c in calls if c[0][0] == "verilator" and "--version" not in c[0]]
    assert len(lint_calls) == 0
