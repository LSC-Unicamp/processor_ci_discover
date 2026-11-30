"""Failed Chisel generation still emits ordered command evidence."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from jsonschema import validate
from unittest.mock import Mock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.lang.chisel_manager import emit_verilog


@pytest.mark.parametrize(
    "first_outcome,first_exit,last_outcome,last_exit,expected_status",
    [
        ("failure", 2, "failure", 7, "failure"),
        ("failure", 2, "timeout", None, "inconclusive"),
        ("timeout", None, "failure", 7, "inconclusive"),
    ],
)
def test_all_chisel_generator_attempts_fail_with_saved_report(
    tmp_path, first_outcome, first_exit, last_outcome, last_exit, expected_status
):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    first_reason = "first App stopped" if first_outcome == "timeout" else "first App failed"

    def generate(_directory, _repo_name, invocation_evidence=None, execution_runner=None):
        assert invocation_evidence is not None
        for argv, exit_code, outcome, reason in (
            (["sbt", "runMain pkg.Bad"], first_exit, first_outcome, first_reason),
            (["sbt", "runMain pkg.Top"], last_exit, last_outcome, "second App stopped"),
        ):
            invocation_evidence.append({
                "command": "sbt", "argv": argv, "cwd": str(tmp_path),
                "input_files": ["Top.scala"], "raw_log": reason + "\n",
                "exit_code": exit_code, "outcome": outcome, "reason": reason,
            })
        return None

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate), patch(
        "subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="")
    ), patch("shutil.which", return_value=None):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    candidate = report["candidates"][0]
    assert result == {}
    assert report["successful_candidate"] is None
    assert report["output_json"] is None
    assert [inv["command"] for inv in candidate["invocations"]] == ["sbt", "sbt"]
    assert [inv["invocation_index"] for inv in candidate["invocations"]] == [1, 2]
    assert [inv["outcome"] for inv in candidate["invocations"]] == [first_outcome, last_outcome]
    assert [inv["exit_code"] for inv in candidate["invocations"]] == [first_exit, last_exit]
    assert [inv["source_files"] for inv in candidate["invocations"]] == [["Top.scala"], ["Top.scala"]]
    assert [inv["cwd"] for inv in candidate["invocations"]] == [str(tmp_path), str(tmp_path)]
    assert first_reason in candidate["invocations"][0]["raw_log"]
    assert candidate["status"] == expected_status
    assert candidate["top_module"] is None
    assert candidate["roles"] == []
    assert candidate["heuristic_rank"] == 0
    assert candidate["exit_code"] is None
    assert candidate["compile_command"] == []
    assert candidate["files"] == []
    assert candidate["build_context"] == {
        "generator_commands": [["sbt", "runMain pkg.Bad"], ["sbt", "runMain pkg.Top"]],
        "generator_inputs": [["Top.scala"], ["Top.scala"]],
    }
    recipes = report["catalog_proposals"]["recipes"]
    assert [recipe["argv"] for recipe in recipes] == [["sbt", "runMain pkg.Bad"], ["sbt", "runMain pkg.Top"]]
    assert all(recipe["source_files"] == ["Top.scala"] and
               recipe["review_state"] == "unreviewed" and
               recipe["review_reference"] is None for recipe in recipes)
    assert first_reason in candidate["errors"]
    assert "second App stopped" in candidate["errors"]
    assert not (output / "demo.json").exists()


def test_chisel_without_any_generator_invocation_explains_failure(tmp_path):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    with patch("processor_discover.core.config_generator.process_chisel_project", return_value=None), patch(
        "subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="")
    ), patch("shutil.which", return_value=None):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    candidate = report["candidates"][0]
    assert result == {}
    assert candidate["invocations"] == []
    assert candidate["status"] == "failure"
    assert candidate["roles"] == []
    assert candidate["exit_code"] is None
    assert candidate["errors"]
    assert report["successful_candidate"] is None
    assert report["output_json"] is None


def test_blocked_chisel_sandbox_preserves_prior_published_config(tmp_path):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    output.mkdir()
    prior = output / "demo.json"
    prior.write_text('{"prior": true}\n')
    before = prior.read_bytes()

    def blocked(_directory, _repo_name, invocation_evidence=None, execution_runner=None):
        assert execution_runner is not None
        invocation_evidence.append({
            "command": "sbt", "argv": ["sbt", "runMain Top"],
            "input_files": ["Top.scala"], "outcome": "blocked", "exit_code": None,
            "reason": "sandbox start blocked", "isolation_mode": "blocked",
        })
        return None

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=blocked):
        assert generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        ) == {}

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert prior.read_bytes() == before
    assert report["output_json"] is None
    assert report["candidates"][0]["status"] == "inconclusive"
    assert report["candidates"][0]["invocations"][0]["isolation_mode"] == "blocked"


def test_failed_chisel_report_write_error_is_visible(tmp_path, capsys):
    (tmp_path / "Top.scala").write_text("object Top\n")
    with patch("processor_discover.core.config_generator.process_chisel_project", return_value=None), patch(
        "processor_discover.core.config_generator.save_discovery_report",
        side_effect=ValueError("report write failed"),
    ), patch("subprocess.run", return_value=Mock(returncode=1, stdout="", stderr="")), patch(
        "shutil.which", return_value=None
    ):
        result = generate_processor_config(
            "https://example.invalid/demo", str(tmp_path / "output"),
            local_repo=str(tmp_path), core_name="demo", add_to_config=False,
        )

    assert result == {}
    assert "report write failed" in capsys.readouterr().err


def test_failed_generator_captures_partial_rtl_without_publishing(tmp_path):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"
    partial = b"module Partial;\n"

    def generate(directory, _repo_name, invocation_evidence=None, execution_runner=None):
        (Path(directory) / "Partial.v").write_bytes(partial)
        invocation_evidence.append({
            "command": "sbt", "argv": ["sbt", "runMain Top"],
            "input_files": ["Top.scala"], "outcome": "failure",
            "exit_code": 7, "reason": "generation failed",
        })
        return None

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate):
        assert generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        ) == {}

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    validate(report, json.loads(Path("schemas/report-schema-v1.json").read_text()))
    invocation = report["candidates"][0]["invocations"][0]
    assert invocation["artifact_digests"] == {"Partial.v": sha256(partial).hexdigest()}
    assert invocation["artifact_inputs"] == {"Partial.v": ["Top.scala"]}
    assert report["artifact_references"][0]["source_inputs"] == ["Top.scala"]
    assert report["output_json"] is None
    assert not (output / "demo.json").exists()
    assert not (tmp_path / "Partial.v").exists()


def test_failed_retry_keeps_its_partial_artifact_before_next_attempt(tmp_path):
    (tmp_path / "Main.scala").write_text("object Main extends App\n")
    output = tmp_path / "output"
    partial = b"module Partial;\n"
    calls = 0

    def sandbox(_argv, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            (kwargs["scratch_root"] / "Partial.v").write_bytes(partial)
        return SimpleNamespace(outcome="failure", exit_code=7, output=b"failed\n",
                               output_bytes_seen=7, elapsed_seconds=0.1,
                               sandbox_started=True)

    def generate(directory, _repo_name, invocation_evidence=None, execution_runner=None):
        for main_class in ("First", "Second"):
            emit_verilog(directory, str(Path(directory) / "Main.scala"),
                         main_class_override=main_class, invocation_evidence=invocation_evidence,
                         repo_root=directory, execution_runner=execution_runner)
        return None

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate), patch(
        "processor_discover.core.config_generator.run_preparation_command", side_effect=sandbox
    ), patch(
        "processor_discover.core.config_generator.shutil.which",
        side_effect=lambda tool, path=None: "/usr/bin/sbt" if tool == "sbt" else None,
    ):
        assert generate_processor_config("https://example.invalid/demo", str(output),
                                         local_repo=str(tmp_path), core_name="demo", add_to_config=False) == {}

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    invocations = report["candidates"][0]["invocations"]
    assert calls == 2
    assert invocations[0]["artifact_digests"] == {"Partial.v": sha256(partial).hexdigest()}
    assert invocations[0]["artifact_inputs"] == {"Partial.v": ["Main.scala"]}
    assert "artifact_digests" not in invocations[1]
    assert not (tmp_path / "Partial.v").exists()
    assert not (output / "demo.json").exists()
