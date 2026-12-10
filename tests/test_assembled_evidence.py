"""Focused assembled target evidence and publication checks."""

import json
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import generate_processor_config, _save_report_with_context


SCHEMA = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())


def _run(tmp_path, manifest_name, manifest, sources, target, top="Cpu"):
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    for name, content in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    (root / manifest_name).write_text(manifest)
    output = tmp_path / "output"
    output.mkdir()
    config = generate_processor_config(
        "https://example.invalid/demo", str(output), local_repo=str(root),
        dependency_target=target, top_module_override=top, max_candidates=1,
    )
    report = json.loads((output / "discovery/demo/report.json").read_text())
    jsonschema.validate(report, SCHEMA)
    canonical = output / "demo.json"
    return config, report, json.loads(canonical.read_text()) if canonical.exists() else None


@pytest.mark.parametrize("manifest_name,manifest", [
    ("Bender.yml", """package: {name: demo, authors: []}
export_include_dirs: [inc]
sources:
  - files: [rtl/Pkg.sv]
    defines: [WIDTH=2]
  - target: synth
    files: [rtl/Cpu.sv]
"""),
    ("cpu.core", """CAPI=2:
name: local:demo:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/Pkg.sv, rtl/Cpu.sv]
    include_dirs: [inc]
    define: {WIDTH: 2}
targets:
  synth: {filesets: [rtl]}
"""),
])
def test_selected_target_job_and_neutral_closure(tmp_path, manifest_name, manifest):
    (tmp_path / "repo/inc").mkdir(parents=True)
    _, report, canonical = _run(tmp_path, manifest_name, manifest, {
        "rtl/Pkg.sv": "package Pkg; parameter WIDTH = 2; endpackage\n",
        "rtl/Cpu.sv": "module Cpu; localparam int N = Pkg::WIDTH; endmodule\n",
    }, "synth")
    assert canonical is not None
    selected = report["successful_candidate"]
    evidence = selected["source_sets"]["selected_target_evidence"]
    expected = ["rtl/Pkg.sv", "rtl/Cpu.sv"]
    assert evidence["job_matches_plan"] is True
    assert evidence["planned_files"] == evidence["job_files"] == expected
    assert [entry["path"] for entry in evidence["source_proposals"]] == expected
    assert [entry["order"] for entry in evidence["source_proposals"]] == [0, 1]
    assert evidence["authored_include_dirs"] == ["inc"]
    assert evidence["authored_defines"] == ["WIDTH=2"]
    assert evidence["job_frontends"] == ["verilator"]
    assert evidence["job_invocation_ids"]
    assert "+define+WIDTH=2" in evidence["job_define_flags"]
    assert evidence["stage_attribution"] == "unproven"
    assert selected["source_sets"]["files"] == canonical["source_sets"]["files"] == expected
    assert canonical["source_sets"]["source_files"] == expected
    assert canonical["tool_options"]["simulation"]["defines"] == ["WIDTH=2"]
    assert "stages" not in canonical["source_sets"]


def test_vhdl_target_preserves_job_library_and_order(tmp_path):
    manifest = """package: {name: demo, authors: []}
sources:
  - target: sim
    files: [rtl/Pkg.vhd, rtl/Cpu.vhd]
"""
    _, report, canonical = _run(tmp_path, "Bender.yml", manifest, {
        "rtl/Pkg.vhd": "package Pkg is constant N : integer := 2; end package;\n",
        "rtl/Cpu.vhd": "use work.Pkg.all;\nentity Cpu is end entity;\narchitecture rtl of Cpu is begin end architecture;\n",
    }, "sim")
    assert canonical is not None
    selected = report["successful_candidate"]
    expected = ["rtl/Pkg.vhd", "rtl/Cpu.vhd"]
    assert selected["source_sets"]["files"] == expected
    assert selected["source_sets"]["selected_target_evidence"]["job_files"] == expected
    assert selected["source_sets"]["selected_target_evidence"]["job_frontends"] == ["ghdl"]
    assert selected["source_sets"]["vhdl"]["default_library"] == "work"
    assert [item["library"] for item in selected["source_sets"]["file_languages"]] == ["work", "work"]
    assert canonical["source_sets"]["vhdl"] == {"default_library": "work"}
    assert canonical["source_sets"]["files"] == [
        {"file": "rtl/Pkg.vhd", "library": "work"},
        {"file": "rtl/Cpu.vhd", "library": "work"},
    ]
    assert "stages" not in canonical["source_sets"]


@pytest.mark.parametrize("source,target,status", [
    ("rtl/Missing.sv", "synth", "invalid_source_plan"),
    ("rtl/Cpu.sv", "absent", "invalid_explicit_target"),
])
def test_explicit_failure_has_no_usable_config(tmp_path, source, target, status):
    manifest = f"""package: {{name: demo, authors: []}}
sources:
  - target: synth
    files: [{source}]
"""
    _, report, canonical = _run(tmp_path, "Bender.yml", manifest, {
        "rtl/Cpu.sv": "module Cpu; endmodule\n",
    }, target)
    assert canonical is None
    assert report["manifest_selection"]["status"] == status
    assert report["successful_candidate"] is None


def test_mismatched_successful_job_cannot_publish(tmp_path):
    manifest = """package: {name: demo, authors: []}
sources:
  - target: synth
    files: [rtl/Cpu.sv]
"""
    from processor_discover.core import config_generator as generator
    real = generator._selected_hdl_job

    def mismatched(candidate):
        files, includes = real(candidate)
        return (["rtl/Other.sv"] if files else []), includes

    with patch.object(generator, "_selected_hdl_job", side_effect=mismatched):
        _, report, canonical = _run(tmp_path, "Bender.yml", manifest, {
            "rtl/Cpu.sv": "module Cpu; endmodule\n",
            "rtl/Other.sv": "module Other; endmodule\n",
        }, "synth")
    assert canonical is None
    assert report["successful_candidate"] is None
    assert any("selected target closure differs" in error
               for candidate in report["candidates"] for error in candidate["errors"])


@pytest.mark.parametrize("manifest,expected", [
    ("""package: {name: demo, authors: []}
sources:
  - target: "synth|sim"
    files: [rtl/Cpu.sv]
""", "target expression"),
    ("""package: {name: demo, authors: []}
sources:
  - target: synth
    files: [rtl/Cpu.sv]
    include_dirs: [missing]
""", "include directory"),
])
def test_unsupported_expression_or_include_is_explicit_and_unpublished(tmp_path, manifest, expected):
    _, report, canonical = _run(tmp_path, "Bender.yml", manifest, {
        "rtl/Cpu.sv": "module Cpu; endmodule\n",
    }, "synth")
    assert canonical is None
    assert report["manifest_selection"]["status"] in {"unsupported_manifest", "invalid_source_plan"}
    assert expected in report["manifest_selection"]["reason"]
    assert report["successful_candidate"] is None


def test_unselected_candidate_source_set_keeps_existing_closure(tmp_path):
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/A.sv").write_text("module A; endmodule\n")
    (tmp_path / "rtl/Cpu.sv").write_text("module Cpu; endmodule\n")
    candidate = CandidateResult(
        top_module="Cpu", files=["rtl/A.sv", "rtl/Cpu.sv"],
        invocations=[CandidateInvocationRecord(
            command="verilator", argv=["verilator", "rtl/A.sv"],
            source_files=["rtl/A.sv"], outcome="success",
        )],
    )
    report = DiscoveryReport(repo_name="demo", candidates=[candidate])
    context = RunContext(repo_root=tmp_path)
    _save_report_with_context(report, str(tmp_path / "out"), "demo", context)
    assert candidate.source_sets["files"] == ["rtl/A.sv", "rtl/Cpu.sv"]
