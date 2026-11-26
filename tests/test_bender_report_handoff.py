"""Phase 2A Bender preparation evidence reaches a failed HDL report."""

import json
from hashlib import sha256
from unittest.mock import patch

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.config_generator import generate_processor_config


def test_bender_preparation_is_report_level_and_keeps_lint_identity(tmp_path):
    manifest = tmp_path / "Bender.yml"
    manifest.write_bytes(b"package:\n  name: demo\n")
    (tmp_path / "Top.sv").write_text("module Top; Missing child(); endmodule\n")
    output = tmp_path / "out"
    output.mkdir()

    def prepare(destination, repo_name, top_override=None, target=None, invocation_evidence=None):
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

    def simulate(**kwargs):
        lint = CandidateInvocationRecord(
            command="verilator", argv=["verilator", "--lint-only", "Top.sv"],
            input_files=["Top.sv"], source_files=["Top.sv"],
            raw_log="missing module\n", exit_code=1, outcome="failure",
        )
        kwargs["context"].candidates.append(CandidateResult(
            top_module="Top", files=["Top.sv"], status="failure",
            invocations=[lint], repo_root=kwargs["repo_root"],
        ))
        return ["Top.sv"], [], "missing module\n", "Top", False

    with patch("processor_discover.core.config_generator._handle_dependency_manager", side_effect=prepare), patch(
        "processor_discover.core.config_generator.interactive_simulate_and_minimize", side_effect=simulate
    ):
        generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", top_module_override="Top", add_to_config=False,
        )

    assert not (output / "demo.json").exists()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    preparation = report["preparation_invocations"]
    assert [record["argv"] for record in preparation] == [
        ["bender", "--version"], ["bender", "checkout", "--dir", "."],
    ]
    assert [record["invocation_index"] for record in preparation] == [1, 2]
    assert [record["outcome"] for record in preparation] == ["success", "failure"]
    assert preparation[1]["raw_log"] == "fetch failed\n"
    assert preparation[1]["cwd"] == str(tmp_path)
    assert all(record["source_files"] == ["Bender.yml"] for record in preparation)
    lint = report["candidates"][0]["invocations"]
    assert len(lint) == 1
    assert lint[0]["invocation_index"] == 1
    assert lint[0]["argv"] == ["verilator", "--lint-only", "Top.sv"]
    assert lint[0]["invocation_id"] not in {record["invocation_id"] for record in preparation}
    assert report["provenance"]["source_digests"]["Bender.yml"] == sha256(manifest.read_bytes()).hexdigest()
