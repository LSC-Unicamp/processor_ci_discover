"""A real Verilator failure must leave usable diagnostic evidence."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.verilator_runner import _run, _build_verilator_cmd


def test_shared_lint_flag_and_zero_exit_error_diagnostic(tmp_path):
    argv = _build_verilator_cmd(str(tmp_path), [], [], "CpuCore")
    assert argv.count("-Wno-fatal") == 1
    invocations = []
    rc, log = _run(
        [sys.executable, "-c", "print('%Error: unresolved module')"],
        str(tmp_path), invocations=invocations,
    )
    assert rc != 0
    assert "%Error:" in log
    assert invocations[0].outcome == "failure"


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator is unavailable")
def test_real_verilator_failure_preserves_source_set_and_log(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CpuCore.sv").write_text("module CpuCore; missing_module child(); endmodule\n")
    output = tmp_path / "configs"
    generate_processor_config(
        "https://example.invalid/demo.git", str(output),
        local_repo=str(repo), top_module_override="CpuCore", max_candidates=2,
    )
    report = json.loads((output / "discovery/demo/report.json").read_text())
    failed = report["candidates"][0]
    assert failed["status"] == "failure"
    assert failed["validation_level"] == "lint"
    assert failed["files"] == ["CpuCore.sv"]
    assert failed["compile_command"][:2] == ["verilator", "--lint-only"]
    assert "error" in Path(failed["log_file"]).read_text().lower()
    from jsonschema import validate
    schema = json.loads(Path("schemas/report-schema-v1.json").read_text())
    validate(report, schema)
    assert failed["diagnostics"]
    invocation_ids = {item["invocation_id"] for item in failed["invocations"]}
    assert all(d["candidate_id"] == failed["candidate_id"] and
               d["invocation_id"] in invocation_ids and
               d["severity"] in ("error", "warning", "unknown")
               for d in failed["diagnostics"])
    assert any(d["severity"] == "error" for d in failed["diagnostics"])
    assert not (output / "demo.json").exists()
