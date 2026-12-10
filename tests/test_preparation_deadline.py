"""Remaining run budget applies at preparation and generated RTL boundaries."""
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from processor_discover.core.api import RunContext
from processor_discover.core.config_generator import _handle_dependency_manager, normalize_generated_config
from processor_discover.generation.preparation_execution import PreparationCommandResult
from processor_discover.lang.chisel_manager import emit_verilog


def _context(root, remaining):
    context = RunContext(repo_root=root, run_timeout=10)
    context.deadline = time.monotonic() + remaining
    return context


def test_bender_expired_before_version_does_not_launch(tmp_path):
    (tmp_path / "Bender.yml").write_text("name: demo\n")
    context = _context(tmp_path, -1)
    evidence = []
    with patch("processor_discover.core.config_generator.subprocess.run") as run:
        assert not _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence, context=context)
    run.assert_not_called()
    assert context.stop_reason == "run_timeout"
    assert [(e["argv"], e["outcome"], e["raw_log"]) for e in evidence] == [(["bender", "--version"], "skipped", "")]


def test_bender_partial_checkout_timeout_keeps_prior_probe(tmp_path):
    (tmp_path / "Bender.yml").write_text("name: demo\n")
    context = _context(tmp_path, 1)
    evidence = []
    def run(argv, **kwargs):
        assert kwargs["timeout_seconds"] <= 1
        return PreparationCommandResult("timeout", None, b"partial\n", 8, 0.1, True, ())
    with patch("processor_discover.core.config_generator.subprocess.run",
               return_value=subprocess.CompletedProcess([], 0, "v1\n", "")), \
         patch("processor_discover.core.config_generator.run_preparation_command", side_effect=run):
        assert not _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence, context=context)
    assert [e["outcome"] for e in evidence] == ["success", "timeout"]
    assert evidence[1]["raw_log"] == "partial\n"
    assert context.stop_reason == "run_timeout"


def test_bender_output_limit_records_the_stopping_limit(tmp_path):
    (tmp_path / "Bender.yml").write_text("name: demo\n")
    context = _context(tmp_path, 5)
    evidence = []
    result = PreparationCommandResult("output_limit", None, b"x", 1024 * 1024 + 1,
                                      0.1, True, ())
    with patch("processor_discover.core.config_generator.subprocess.run",
               return_value=subprocess.CompletedProcess([], 0, "v1\n", "")), \
         patch("processor_discover.core.config_generator.run_preparation_command",
               return_value=result):
        assert not _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence,
                                              context=context)
    assert [entry["outcome"] for entry in evidence] == ["success", "output_limit"]
    assert context.stop_reason == "output_limit"
    assert not (tmp_path / ".bender_flist").exists()


def test_chisel_expired_before_generator_keeps_no_launch_evidence(tmp_path):
    app = tmp_path / "Main.scala"
    app.write_text("object Main extends App\n")
    context = _context(tmp_path, -1)
    evidence = []
    with patch("subprocess.run") as run:
        result = emit_verilog(str(tmp_path), str(app), invocation_evidence=evidence, context=context)
    run.assert_not_called()
    assert result[0] is False
    assert evidence[0]["outcome"] == "skipped"
    assert context.stop_reason == "run_timeout"


def test_generated_lint_expired_preserves_inconclusive_evidence(tmp_path):
    (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
    context = _context(tmp_path, -1)
    evidence = []
    config = {"is_simulable": True, "files": ["Cpu.v"], "top_module": "Cpu"}
    with patch("shutil.which", return_value="/bin/verilator"), patch("subprocess.run") as run:
        normalize_generated_config(config, str(tmp_path), evidence, context=context)
    run.assert_not_called()
    assert config["discovery"]["candidate_status"] == "inconclusive"
    assert not config["discovery"]["has_successful_candidate"]
    assert evidence[0]["outcome"] == "skipped"
    assert context.stop_reason == "run_timeout"


def test_prior_preparation_timeout_cannot_promote_generated_config(tmp_path):
    (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
    context = _context(tmp_path, 5)
    context.stop_reason = "command_timeout"
    evidence = []
    config = {"is_simulable": True, "files": ["Cpu.v"], "top_module": "Cpu"}
    with patch("subprocess.run") as run:
        normalize_generated_config(config, str(tmp_path), evidence, context=context)
    run.assert_not_called()
    assert config["discovery"]["candidate_status"] == "inconclusive"
    assert not config["discovery"]["has_successful_candidate"]
    assert evidence[0]["outcome"] == "skipped"
