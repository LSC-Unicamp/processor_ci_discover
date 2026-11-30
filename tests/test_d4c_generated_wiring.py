"""Focused safe fixture for generated candidate lineage and report fields."""
import json
from pathlib import Path

from jsonschema import validate

from processor_discover.core.config_generator import _verify_generated_lineage
from processor_discover.core.output import build_discovery_report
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
