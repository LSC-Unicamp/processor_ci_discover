"""Generated Bluespec RTL lint and report-write failure evidence."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

from processor_discover.core.config_generator import generate_processor_config


def _run_bluespec(tmp_path: Path, lint_code: int, *, save_error: bool = False):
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
        return Mock(returncode=lint_code, stdout="", stderr="lint failed\n" if lint_code else "")

    with patch("subprocess.run", side_effect=fake_run), patch("shutil.which", return_value="/usr/bin/verilator"):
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
    assert [(i["argv"], i["cwd"]) for i in candidate["invocations"]] == calls
    assert candidate["invocations"][1]["outcome"] == "failure"
    assert candidate["invocations"][1]["exit_code"] == 1
    assert "lint failed" in candidate["invocations"][1]["raw_log"]
    assert candidate["status"] == "failure"
    assert candidate["exit_code"] == 1
    assert config["is_simulable"] is False
    assert not (output / "demo.json").exists()


def test_report_write_failure_is_visible(tmp_path, capsys):
    _run_bluespec(tmp_path, lint_code=1, save_error=True)
    assert "report write failed" in capsys.readouterr().err
