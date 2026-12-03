"""Authored target inputs survive Verilator execution and retry evidence."""

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.api import RunContext
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.verilator_runner import compile_incremental, _record_invocation


def _sources(argv):
    return [arg for arg in argv if arg.endswith((".sv", ".v"))]


def _includes(argv):
    return [arg for arg in argv if arg.startswith("-I")]


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_explicit_bender_target_uses_authored_files_in_saved_argv(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    (root / "inc_z").mkdir()
    (root / "inc_a").mkdir()
    (root / "rtl/z.sv").write_text("module Z; endmodule\n")
    (root / "rtl/a.sv").write_text("module Cpu; endmodule\n")
    (root / "Bender.yml").write_text(
        "package:\n  name: demo\n  authors: []\n"
        "export_include_dirs: [inc_z, inc_a]\n"
        "sources:\n  - files: [rtl/z.sv]\n    defines: [FIRST=1, SECOND=2]\n"
        "  - target: synth\n    files: [rtl/a.sv]\n"
    )
    out = tmp_path / "out"
    out.mkdir()
    generate_processor_config("https://example.invalid/demo", str(out),
                              local_repo=str(root), dependency_target="synth",
                              top_module_override="Cpu", max_candidates=1)
    report = json.loads((out / "discovery/demo/report.json").read_text())
    assert report["manifest_selection"]["effective_files"] == ["rtl/z.sv", "rtl/a.sv"]
    effective = report["effective_compilation_inputs"]
    assert effective["candidate_id"] == report["successful_candidate"]["candidate_id"]
    assert effective["authored"]["source_ref"] == "manifest_selection"
    assert effective["authored"]["files"] == ["rtl/z.sv", "rtl/a.sv"]
    assert effective["authored"]["define_flags"] == ["+define+FIRST=1", "+define+SECOND=2"]
    assert effective["status"] == "unknown"  # discovered rtl include has no authored origin
    for job in effective["jobs"]:
        assert job["argv"] == next(i["argv"] for i in report["successful_candidate"]["invocations"]
                                   if i["invocation_id"] == job["invocation_id"])
        assert job["source_files"] == ["rtl/z.sv", "rtl/a.sv"]
        assert job["include_dirs"] == ["inc_z", "inc_a", "rtl"]
        assert job["defines"][-2:] == effective["authored"]["define_flags"]
        assert job["language"][:2] == ["--language", "1800-2023"]
        assert any(s["token"] == "-Irtl" and s["origin"] == "unknown" for s in job["switches"])
    invocations = [inv for candidate in report["candidates"] for inv in candidate["invocations"]]
    assert invocations
    for inv in invocations:
        assert _sources(inv["argv"]) == inv["source_files"] == ["rtl/z.sv", "rtl/a.sv"]
        assert _includes(inv["argv"])[:2] == ["-Iinc_z", "-Iinc_a"]
        assert inv["include_dirs"] == [arg[2:] for arg in _includes(inv["argv"])]
        assert inv["argv"].index("+define+FIRST=1") < inv["argv"].index("+define+SECOND=2")
    assert report["preparation_invocations"] == []
    if report["output_json"] is not None:
        assert report["output_json"]["include_dirs"][:2] == ["inc_z", "inc_a"]


def test_retry_records_same_authored_inputs_and_its_own_argv(tmp_path: Path):
    for source in ("z.sv", "a.sv"):
        (tmp_path / source).write_text("module Cpu; endmodule\n" if source == "a.sv"
                                       else "module Z; endmodule\n")
    (tmp_path / "inc_z").mkdir()
    (tmp_path / "inc_a").mkdir()
    context = RunContext(repo_root=tmp_path, dependency_target="synth")
    context.cache["manifest_selection"] = {"status": "supported"}
    context.cache["source_plan"] = {
        "effective_files": ["z.sv", "a.sv"],
        "ordered_include_dirs": ["inc_z", "inc_a"],
    }
    records = []
    calls = []

    def fake_run(argv, cwd, timeout, invocations=None, source_files=None):
        calls.append(list(argv))
        rc, output = ((1, "%Error: syntax error, unexpected dist, expecting IDENTIFIER")
                      if len(calls) == 1 else (0, ""))
        _record_invocation(argv, output, rc, "failure" if rc else "success", "",
                           invocations, source_files)
        return rc, output

    with patch("processor_discover.runners.verilator_runner._run", side_effect=fake_run):
        rc, _, files, _, last = compile_incremental(
            str(tmp_path), "Cpu", "a.sv", {}, max_iterations=2,
            context=context, invocations=records,
        )
    assert rc == 0 and files == ["z.sv", "a.sv"]
    assert len(calls) == len(records) == 2
    assert last == calls[-1]
    for argv, record in zip(calls, records):
        assert _sources(argv) == record.source_files == ["z.sv", "a.sv"]
        assert _includes(argv)[:2] == ["-Iinc_z", "-Iinc_a"]
        assert record.argv == argv


def test_failed_manifest_lint_does_not_add_unlisted_repository_files(tmp_path: Path):
    (tmp_path / "cpu.sv").write_text("module Cpu; Missing child(); endmodule\n")
    (tmp_path / "other.sv").write_text("module Missing; endmodule\n")
    context = RunContext(repo_root=tmp_path, dependency_target="synth")
    context.cache["manifest_selection"] = {"status": "supported"}
    context.cache["source_plan"] = {
        "effective_files": ["cpu.sv"], "ordered_include_dirs": [],
    }
    records = []

    def failed_run(argv, cwd, timeout, invocations=None, source_files=None):
        output = "%Error: Cannot find file containing module: Missing"
        _record_invocation(argv, output, 1, "failure", "", invocations, source_files)
        return 1, output

    with patch("processor_discover.runners.verilator_runner._run", side_effect=failed_run) as run:
        rc, _, files, _, _ = compile_incremental(
            str(tmp_path), "Cpu", "cpu.sv", {}, max_iterations=3,
            context=context, invocations=records,
        )
    assert rc != 0 and files == ["cpu.sv"]
    assert run.call_count == len(records) == 1
    assert records[0].source_files == ["cpu.sv"]
