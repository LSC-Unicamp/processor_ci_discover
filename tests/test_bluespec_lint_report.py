"""Generated Bluespec RTL lint and report-write failure evidence."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import PreparationCommandResult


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
        if tool == "bsc":
            return "/usr/bin/bsc"
        if tool == "verilator":
            return None if verilator_missing else "/usr/bin/verilator"
        return None

    def fake_preparation(argv, **kwargs):
        (kwargs["scratch_root"] / "mkTop.v").write_text("module mkTop; endmodule\n")
        return PreparationCommandResult("success", 0, b"generated\n", 10, 0.01, True, tuple(argv))

    with patch("subprocess.run", side_effect=fake_run), patch("shutil.which", side_effect=fake_which), patch(
        "processor_discover.core.config_generator.run_preparation_command", side_effect=fake_preparation
    ):
        if save_error:
            with patch("processor_discover.core.config_generator.save_discovery_report", side_effect=ValueError("report write failed")):
                config = generate_processor_config("https://example.invalid/demo", str(output), local_repo=str(tmp_path), core_name="demo", add_to_config=False)
        else:
            config = generate_processor_config("https://example.invalid/demo", str(output), local_repo=str(tmp_path), core_name="demo", add_to_config=False)
    return config, output, calls


def test_blocked_bsc_preserves_checkout_and_published_config(tmp_path):
    import hashlib
    import jsonschema

    source = tmp_path / "Top.bsv"
    source.write_text("module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    output.mkdir()
    published = output / "demo.json"
    published.write_text("prior config\n")

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    before = (digest(source), digest(published))
    with patch("shutil.which", side_effect=lambda name: "/usr/bin/bsc" if name == "bsc" else None), patch(
        "processor_discover.core.config_generator.run_preparation_command",
        return_value=PreparationCommandResult("blocked", None, b"", 0, 0.0, False, ()),
    ):
        assert generate_processor_config("https://example.invalid/demo", str(output),
                                         local_repo=str(tmp_path), core_name="demo") == {}
    assert (digest(source), digest(published)) == before
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    schema = json.loads((Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    assert report["candidates"][0]["invocations"][0]["outcome"] == "unavailable"


def test_unsafe_bsc_artifact_keeps_checkout_and_prior_config(tmp_path):
    import hashlib
    import jsonschema

    source = tmp_path / "Top.bsv"
    source.write_text("module mkTop() ; endmodule\n")
    outside = tmp_path.parent / "outside.v"
    outside.write_text("module outside; endmodule\n")
    output = tmp_path / "output"
    output.mkdir()
    prior = output / "demo.json"
    prior.write_text("prior config\n")

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    before = (digest(source), digest(outside), digest(prior))

    def fake_preparation(argv, **kwargs):
        (kwargs["scratch_root"] / "mkTop.v").symlink_to(outside)
        return PreparationCommandResult("success", 0, b"generated\n", 10, 0.01, True, tuple(argv))

    with patch("shutil.which", side_effect=lambda name: "/usr/bin/bsc" if name == "bsc" else None), patch(
        "processor_discover.core.config_generator.run_preparation_command", side_effect=fake_preparation
    ):
        assert generate_processor_config("https://example.invalid/demo", str(output),
                                         local_repo=str(tmp_path), core_name="demo") == {}
    assert (digest(source), digest(outside), digest(prior)) == before
    assert not (tmp_path / "mkTop.v").exists()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    schema = json.loads((Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    invocations = report["candidates"][0]["invocations"]
    assert len(invocations) == 1
    assert invocations[0]["argv"][0] == "bsc"
    assert invocations[0]["exit_code"] == 0
    assert invocations[0]["outcome"] == "failure"
    assert "rejected" in invocations[0]["reason"]


def test_bsc_success_lint_failure_has_final_invocation_and_exit(tmp_path):
    config, output, calls = _run_bluespec(tmp_path, lint_code=1)
    candidate = json.loads((output / "discovery" / "demo" / "report.json").read_text())["candidates"][0]
    assert [i["command"] for i in candidate["invocations"]] == ["bsc", "verilator"]
    assert candidate["invocations"][0]["artifact_digests"]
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
