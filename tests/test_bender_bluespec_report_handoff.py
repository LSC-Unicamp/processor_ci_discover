"""Bender preparation evidence survives both Bluespec report paths."""

import json
from hashlib import sha256
from unittest.mock import patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.mark.parametrize("producer_result", ["empty", "bsc_error"])
def test_bluespec_report_retains_bender_preparation(tmp_path, producer_result):
    manifest = tmp_path / "Bender.yml"
    manifest.write_bytes(b"package:\n  name: demo\n")
    (tmp_path / "Top.bsv").write_text("module mkTop() ; endmodule\n")
    output = tmp_path / "out"

    def prepare(destination, repo_name, top_override=None, target=None, invocation_evidence=None):
        if invocation_evidence is not None:
            invocation_evidence.append({
                "command": "bender", "argv": ["bender", "--version"],
                "cwd": None, "input_files": ["Bender.yml"],
                "raw_log": "bender not found", "exit_code": None,
                "outcome": "unavailable", "reason": "bender executable not found",
            })
        return False

    result = None if producer_result == "empty" else {
        "name": "demo", "folder": "demo", "files": [],
        "top_module": "mkTop", "is_simulable": False,
        "error": "Compilation failed: bsc failed",
    }
    with patch("processor_discover.core.config_generator._handle_dependency_manager", side_effect=prepare), patch(
        "processor_discover.core.config_generator.process_bluespec_project", return_value=result
    ):
        generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    assert not (output / "demo.json").exists()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert report["successful_candidate"] is None
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["status"] == "failure"
    preparation = report["preparation_invocations"]
    assert len(preparation) == 1
    assert preparation[0]["argv"] == ["bender", "--version"]
    assert preparation[0]["source_files"] == ["Bender.yml"]
    assert preparation[0]["outcome"] == "unavailable"
    assert preparation[0]["invocation_index"] == 1
    assert report["provenance"]["source_digests"]["Bender.yml"] == sha256(manifest.read_bytes()).hexdigest()
