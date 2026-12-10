"""Focused safe fixture for generated candidate lineage and report fields."""
import json
import shutil
from pathlib import Path
from unittest.mock import patch

from jsonschema import validate

from processor_discover.core.config_generator import _verify_generated_lineage
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.reporting.output import build_discovery_report
from processor_discover.core.api import CandidateResult, CandidateInvocationRecord


def test_two_ordered_chisel_outputs_and_missing_bluespec_report(tmp_path):
    authored = tmp_path / "authored"
    stage = tmp_path / "scratch"
    authored.mkdir()
    stage.mkdir()
    (authored / "Top.scala").write_text("object Top\n")
    (authored / "Top.bsv").write_text("module mkTop(); endmodule\n")
    (stage / "Cpu.v").write_text("module Cpu; endmodule\n")
    (stage / "Helper.v").write_text("module Helper; endmodule\n")
    import hashlib
    names = ["Cpu.v", "Helper.v"]
    digests = {n: hashlib.sha256((stage / n).read_bytes()).hexdigest() for n in names}
    evidence = [{"command": "sbt", "argv": ["sbt", "runMain Top"],
                 "input_files": ["Top.scala"], "outcome": "success", "exit_code": 0,
                 "artifact_digests": digests}]
    lineage = _verify_generated_lineage(authored, stage, ["Top.scala"], names,
                                        evidence, "chisel-reviewed-sbt-mill-v1")
    assert lineage.publishable
    assert [f.path for f in lineage.generated_files] == names
    alternate_command = [dict(evidence[0], argv=["sbt", "runMain Alternate"])]
    assert _verify_generated_lineage(
        authored, stage, ["Top.scala"], names, alternate_command,
        "chisel-reviewed-sbt-mill-v1",
    ).lineage_id != lineage.lineage_id
    inv = CandidateInvocationRecord(command="sbt", argv=evidence[0]["argv"],
                                    outcome="success", artifact_digests=digests)
    candidate = CandidateResult(top_module="Cpu", files=names, invocations=[inv],
                                status="compilation_success")
    report = build_discovery_report(repo_name="fake", repository_url="local",
                                    candidates=[candidate], repo_root=str(authored))
    report.generated_lineage = lineage.to_dict()
    data = report.to_dict()
    assert data["source_sets"] == {"files": names, "source_files": ["Top.scala"]}
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    validate(data, schema)

    failed = _verify_generated_lineage(authored, stage, ["Top.bsv"], ["Missing.v"],
        [{"command": "bsc", "argv": ["bsc", "-verilog"], "input_files": ["Top.bsv"],
          "outcome": "failure", "exit_code": 1, "raw_log": "missing output"}],
        "bluespec-reviewed-bsc-v1")
    assert not failed.publishable
    assert "missing generated file evidence: Missing.v" in failed.errors
    assert failed.edges[0].outcome == "failure"


def test_chisel_two_generated_files_reach_real_lint_and_report(tmp_path):
    if not shutil.which("verilator"):
        import pytest
        pytest.skip("Verilator unavailable")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Top.scala").write_text("object Top\n")
    out = tmp_path / "out"
    out.mkdir()

    def producer(stage, _name, invocation_evidence=None, execution_runner=None, **_kwargs):
        root = Path(stage)
        (root / "Helper.v").write_text("module Helper; endmodule\n")
        (root / "Cpu.v").write_text("module Cpu; Helper u(); endmodule\n")
        invocation_evidence.append({
            "command": "sbt", "argv": ["sbt", "runMain Top"],
            "input_files": ["Top.scala"], "outcome": "success",
            "exit_code": 0, "raw_log": "generated two RTL files",
        })
        return {
            "name": "demo", "folder": "demo",
            "files": ["Helper.v", "Cpu.v"], "source_files": ["Top.scala"],
            "top_module": "Cpu", "is_simulable": True,
        }

    with patch("processor_discover.core.config_generator.process_chisel_project",
               side_effect=producer):
        config = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(repo),
            core_name="demo",
        )
    report = json.loads((out / "discovery/demo/report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    validate(report, schema)
    assert config["discovery"]["has_successful_candidate"] is True
    assert report["source_sets"] == {
        "files": ["Helper.v", "Cpu.v"], "source_files": ["Top.scala"],
    }
    assert [edge["command"] for edge in report["generated_lineage"]["edges"]] == ["sbt"]
    assert report["generated_lineage"]["errors"] == []
    assert report["successful_candidate"]["files"] == ["Helper.v", "Cpu.v"]
    assert report["successful_candidate"]["source_sets"]["files"] == ["Helper.v", "Cpu.v"]
    assert report["successful_candidate"]["source_sets"]["source_files"] == ["Top.scala"]
    assert report["successful_candidate"]["source_sets"]["status"] == "proposed"
    assert [inv["command"] for inv in report["successful_candidate"]["invocations"]] == [
        "sbt", "verilator",
    ]
    assert (out / "demo.json").exists()


def test_bluespec_failed_generator_does_not_publish_partial_artifact(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Top.bsv").write_text("module mkTop(); endmodule\n")
    out = tmp_path / "out"
    out.mkdir()

    def producer(stage, _name, invocation_evidence=None, execution_runner=None, **_kwargs):
        (Path(stage) / "mkTop.v").write_text("module mkTop; endmodule\n")
        invocation_evidence.append({
            "command": "bsc", "argv": ["bsc", "-verilog", "Top.bsv"],
            "input_files": ["Top.bsv"], "outcome": "failure",
            "exit_code": 7, "raw_log": "generation failed",
            "reason": "generation failed",
        })
        return {
            "name": "demo", "folder": "demo", "files": [],
            "source_files": ["Top.bsv"], "top_module": "mkTop",
            "is_simulable": False, "error": "generation failed",
        }

    with patch("processor_discover.core.config_generator.process_bluespec_project",
               side_effect=producer):
        result = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(repo),
            core_name="demo",
        )
    report = json.loads((out / "discovery/demo/report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    validate(report, schema)
    assert result["discovery"]["has_successful_candidate"] is False
    assert report["successful_candidate"] is None
    assert report["generated_lineage"]["edges"][0]["outcome"] == "failure"
    assert report["source_sets"]["source_files"] == ["Top.bsv"]
    assert report["source_sets"]["files"] == []
    assert report["generated_lineage"]["generated_files"] == []
    assert not (out / "demo.json").exists()


def test_bluespec_verified_output_reaches_real_lint(tmp_path):
    if not shutil.which("verilator"):
        import pytest
        pytest.skip("Verilator unavailable")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Top.bsv").write_text("module mkTop(); endmodule\n")
    out = tmp_path / "out"
    out.mkdir()

    def producer(stage, _name, invocation_evidence=None, execution_runner=None, **_kwargs):
        (Path(stage) / "mkTop.v").write_text("module mkTop; endmodule\n")
        invocation_evidence.append({
            "command": "bsc", "argv": ["bsc", "-verilog", "Top.bsv"],
            "input_files": ["Top.bsv"], "outcome": "success",
            "exit_code": 0, "raw_log": "generated",
        })
        return {
            "name": "demo", "folder": "demo", "files": ["mkTop.v"],
            "source_files": ["Top.bsv"], "top_module": "mkTop",
            "is_simulable": True,
        }

    with patch("processor_discover.core.config_generator.process_bluespec_project",
               side_effect=producer):
        config = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(repo),
            core_name="demo",
        )
    report = json.loads((out / "discovery/demo/report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    validate(report, schema)
    assert config["discovery"]["has_successful_candidate"] is True
    assert report["source_sets"] == {
        "files": ["mkTop.v"], "source_files": ["Top.bsv"],
    }
    assert report["generated_lineage"]["errors"] == []
    assert [item["command"] for item in report["successful_candidate"]["invocations"]] == [
        "bsc", "verilator",
    ]
    assert (out / "demo.json").exists()
