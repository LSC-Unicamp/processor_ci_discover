"""Bender commands run only in disposable preparation sandboxes."""

import hashlib
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from processor_discover.core.config_generator import _handle_dependency_manager
from processor_discover.generation.preparation_execution import PreparationCommandResult


def _result(output=b"", outcome="success", started=True):
    return PreparationCommandResult(outcome, 0 if outcome == "success" else None,
                                    output, len(output), 0.01, started, ())


def _fixture(tmp_path):
    (tmp_path / "Bender.yml").write_text("package:\n  name: demo\n")
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl" / "Cpu.sv").write_text("module Cpu; endmodule\n")


def test_bender_stages_and_records_ordered_inner_commands(tmp_path):
    _fixture(tmp_path)
    before = hashlib.sha256((tmp_path / "Bender.yml").read_bytes()).hexdigest()
    calls = []

    def execute(argv, **kwargs):
        calls.append((list(argv), kwargs))
        scratch = kwargs["scratch_root"]
        assert scratch != tmp_path
        assert (scratch / "Bender.yml").read_bytes() == (tmp_path / "Bender.yml").read_bytes()
        assert kwargs["repo_root"] == tmp_path
        return _result(b"checked out\n" if argv[1] == "checkout" else b"rtl/Cpu.sv\n")

    evidence = []
    with patch("processor_discover.core.config_generator.subprocess.run",
               return_value=subprocess.CompletedProcess([], 0, "bender v1\n", "")), \
         patch("processor_discover.core.config_generator.run_preparation_command", side_effect=execute):
        assert _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)
    assert [e["argv"] for e in evidence] == [
        ["bender", "--version"], ["bender", "checkout", "--dir", "."],
        ["bender", "script", "flist", "--dir", ".", "--relative-path"]]
    assert len(calls) == 2
    assert [e["outcome"] for e in evidence] == ["success"] * 3
    assert (tmp_path / ".bender_flist").read_text() == "rtl/Cpu.sv\n"
    assert hashlib.sha256((tmp_path / "Bender.yml").read_bytes()).hexdigest() == before


def test_bender_blocked_and_escape_leave_checkout_unchanged(tmp_path):
    _fixture(tmp_path)
    for output, started in [(b"", False), (b"../outside.sv\n", True),
                            (b"rtl/Cpu.sv\n", True)]:
        evidence = []
        def execute(argv, **kwargs):
            if not started:
                return _result(started=False)
            if argv[1] == "checkout":
                return _result()
            if output == b"rtl/Cpu.sv\n":
                (kwargs["scratch_root"] / "rtl" / "Cpu.sv").unlink()
                (kwargs["scratch_root"] / "rtl" / "Cpu.sv").symlink_to("/etc/passwd")
            return _result(output)
        with patch("processor_discover.core.config_generator.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, "v1\n", "")), \
             patch("processor_discover.core.config_generator.run_preparation_command", side_effect=execute):
            assert not _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)
        assert not (tmp_path / ".bender_flist").exists()
        assert (tmp_path / "rtl" / "Cpu.sv").read_text() == "module Cpu; endmodule\n"
        assert evidence[-1]["outcome"] == ("blocked" if not started else "failure")


def test_bender_publication_does_not_write_through_existing_links(tmp_path):
    _fixture(tmp_path)
    sentinel = tmp_path.parent / "outside.txt"
    sentinel.write_text("KEEP\n")
    output = tmp_path / ".bender_flist"

    def execute(argv, **kwargs):
        data = b"" if argv[1] == "checkout" else b"rtl/Cpu.sv\n"
        return _result(data)

    def prepare(evidence):
        with patch("processor_discover.core.config_generator.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, "v1\n", "")), \
             patch("processor_discover.core.config_generator.run_preparation_command",
                   side_effect=execute):
            return _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    os.link(sentinel, output)
    evidence = []
    assert prepare(evidence)
    assert sentinel.read_text() == "KEEP\n"
    assert output.read_text() == "rtl/Cpu.sv\n"
    assert evidence[-1]["outcome"] == "success"

    output.unlink()
    output.symlink_to(sentinel)
    evidence = []
    assert not prepare(evidence)
    assert sentinel.read_text() == "KEEP\n"
    assert output.is_symlink()
    assert [item["argv"][1] for item in evidence] == ["--version", "checkout", "script"]
    assert evidence[-1]["outcome"] == "failure"
