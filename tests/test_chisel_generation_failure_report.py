"""Failed Chisel generation still emits ordered command evidence."""

import json
from unittest.mock import Mock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.mark.parametrize(
    "last_outcome,last_exit,expected_status",
    [("failure", 7, "failure"), ("timeout", None, "inconclusive")],
)
def test_all_chisel_generator_attempts_fail_with_saved_report(
    tmp_path, last_outcome, last_exit, expected_status
):
    (tmp_path / "Top.scala").write_text("object Top\n")
    output = tmp_path / "output"

    def generate(_directory, _repo_name, invocation_evidence=None):
        assert invocation_evidence is not None
        for argv, exit_code, outcome, reason in (
            (["sbt", "runMain pkg.Bad"], 2, "failure", "first App failed"),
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
    assert [inv["outcome"] for inv in candidate["invocations"]] == ["failure", last_outcome]
    assert [inv["exit_code"] for inv in candidate["invocations"]] == [2, last_exit]
    assert [inv["source_files"] for inv in candidate["invocations"]] == [["Top.scala"], ["Top.scala"]]
    assert [inv["cwd"] for inv in candidate["invocations"]] == [str(tmp_path), str(tmp_path)]
    assert "first App failed" in candidate["invocations"][0]["raw_log"]
    assert candidate["status"] == expected_status
    assert candidate["exit_code"] is None
    assert candidate["compile_command"] == []
    assert candidate["files"] == []
    assert "first App failed" in candidate["errors"]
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
    assert candidate["exit_code"] is None
    assert candidate["errors"]
    assert report["successful_candidate"] is None
    assert report["output_json"] is None
