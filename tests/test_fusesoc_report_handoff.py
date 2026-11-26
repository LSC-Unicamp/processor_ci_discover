"""Phase 2A FuseSoC preparation evidence reaches a failed HDL report."""

import json
import subprocess
from hashlib import sha256
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import jsonschema

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.config_generator import generate_processor_config


def test_fusesoc_failure_reaches_report_with_provenance(tmp_path):
    """A failed FuseSoC setup produces one report-level preparation invocation
    with correct fields, and the report provenance digest covers demo.core."""
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    manifest = repo / "demo.core"
    manifest.write_text(
        "CAPI=2:\n---\nname: demo\n"
        "targets:\n"
        "  default:\n"
        "    toplevel: Top\n"
    )
    (repo / "Top.sv").write_text("module Top; Missing child(); endmodule\n")
    output = tmp_path / "out"
    output.mkdir()

    executed_argv: list = []
    _orig_subprocess_run = subprocess.run

    def fake_run(argv, **kwargs):
        # Only the FuseSoC setup call should return failure; delegate
        # everything else (e.g. version probes) to the real subprocess.run.
        if len(argv) >= 2 and argv[1] == "--cores-root" and "run" in argv and "--setup" in argv:
            executed_argv.append(list(argv))
            return CompletedProcess(argv, 7, "", "setup failed\n")
        return _orig_subprocess_run(argv, **kwargs)

    def simulate(**kwargs):
        lint = CandidateInvocationRecord(
            command="verilator",
            argv=["verilator", "--lint-only", "Top.sv"],
            input_files=["Top.sv"],
            source_files=["Top.sv"],
            raw_log="missing module\n",
            exit_code=1,
            outcome="failure",
        )
        kwargs["context"].candidates.append(CandidateResult(
            top_module="Top",
            files=["Top.sv"],
            status="failure",
            invocations=[lint],
            repo_root=kwargs["repo_root"],
        ))
        return ["Top.sv"], [], "missing module\n", "Top", False

    with patch(
        "processor_discover.core.config_generator.shutil.which",
        side_effect=lambda cmd: "/usr/bin/fusesoc" if cmd == "fusesoc" else None,
    ):
        with patch(
            "processor_discover.core.config_generator.subprocess.run",
            side_effect=fake_run,
        ):
            with patch(
                "processor_discover.core.config_generator.interactive_simulate_and_minimize",
                side_effect=simulate,
            ):
                generate_processor_config(
                    "https://example.invalid/demo",
                    str(output),
                    local_repo=str(repo),
                    core_name="demo",
                    top_module_override="Top",
                    add_to_config=False,
                )

    # No usable candidate config should exist
    assert not (output / "demo.json").exists()

    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)

    # --- preparation_invocations ---
    preparation = report["preparation_invocations"]
    assert len(preparation) == 1
    prep = preparation[0]
    assert prep["command"] == "fusesoc"
    assert prep["outcome"] == "failure"
    assert prep["exit_code"] == 7
    assert "setup failed" in prep["raw_log"]
    assert prep["input_files"] == ["demo.core"]
    assert prep["source_files"] == ["demo.core"]
    assert prep["argv"] == executed_argv[0]
    assert prep["invocation_index"] == 1

    # --- candidate invocations ---
    candidates = report["candidates"]
    assert len(candidates) == 1
    lint_invocations = candidates[0]["invocations"]
    assert len(lint_invocations) == 1
    lint = lint_invocations[0]
    assert lint["command"] == "verilator"
    assert lint["invocation_index"] == 1
    # Lint invocation_id must be distinct from preparation invocation_id
    assert lint["invocation_id"] != prep["invocation_id"]

    # --- provenance ---
    source_digests = report["provenance"]["source_digests"]
    assert "demo.core" in source_digests
    assert source_digests["demo.core"] == sha256(manifest.read_bytes()).hexdigest()
