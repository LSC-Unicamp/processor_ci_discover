"""Bender preparation evidence reaches a failed HDL report."""

import json
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from jsonschema import validate

from processor_discover.core.config_generator import generate_processor_config


def test_bender_preparation_failure_reports_without_lint_or_config(tmp_path):
    manifest = tmp_path / "Bender.yml"
    manifest.write_bytes(b"package:\n  name: demo\nsources:\n  - Top.sv\n")
    (tmp_path / "Top.sv").write_text("module Top; Missing child(); endmodule\n")
    output = tmp_path / "out"
    output.mkdir()

    def prepare(destination, repo_name, top_override=None, target=None, invocation_evidence=None, **kwargs):
        if invocation_evidence is not None:
            invocation_evidence.extend([
                {
                    "command": "bender", "argv": ["bender", "--version"],
                    "cwd": None, "input_files": ["Bender.yml"],
                    "raw_log": "bender 0.29\n", "exit_code": 0,
                    "outcome": "success", "reason": "",
                },
                {
                    "command": "bender", "argv": ["bender", "checkout", "--dir", "."],
                    "cwd": str(tmp_path), "input_files": ["Bender.yml"],
                    "raw_log": "fetch failed\n", "exit_code": 7,
                    "outcome": "failure", "reason": "bender checkout returned non-zero exit code",
                },
            ])
        return False

    with patch("processor_discover.core.config_generator._handle_dependency_manager", side_effect=prepare):
        generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", top_module_override="Top", add_to_config=False,
        )

    assert not (output / "demo.json").exists()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    validate(report, json.loads(Path("schemas/report-schema-v1.json").read_text()))
    preparation = report["preparation_invocations"]
    assert [record["argv"] for record in preparation] == [
        ["bender", "--version"], ["bender", "checkout", "--dir", "."],
    ]
    assert [record["invocation_index"] for record in preparation] == [1, 2]
    assert [record["outcome"] for record in preparation] == ["success", "failure"]
    assert preparation[1]["raw_log"] == "fetch failed\n"
    assert preparation[1]["cwd"] == str(tmp_path)
    assert all(record["source_files"] == ["Bender.yml"] for record in preparation)
    assert report["candidates"] == []
    assert report["provenance"]["source_digests"]["Bender.yml"] == sha256(manifest.read_bytes()).hexdigest()

    assert report["core_input_digest"] == sha256(manifest.read_bytes()).hexdigest()
