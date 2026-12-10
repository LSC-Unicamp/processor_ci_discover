"""Selected CAPI 2 file libraries reach the real GHDL job and report."""

import contextlib
import io
import json
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config


SCHEMA = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())


def _run(tmp_path, entries, *, extra="", contract=None):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pkg.vhd").write_text(
        "package Pkg is constant N : integer := 2; end package Pkg;\n")
    (repo / "top.vhd").write_text(
        "library special; use special.Pkg.all;\n"
        "entity Cpu is end entity Cpu;\n"
        "architecture rtl of Cpu is constant C : integer := N; begin end architecture;\n")
    (repo / "cpu.core").write_text(
        "CAPI=2:\nname: local:demo:cpu:1.0\n"
        "filesets:\n  rtl:\n    file_type: vhdlSource\n    files:\n"
        + entries + "\n" + extra + "targets:\n  selected: {filesets: [rtl]}\n")
    output = tmp_path / "out"
    with contextlib.redirect_stdout(io.StringIO()):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(repo),
            dependency_target="selected", top_module_override="Cpu", max_candidates=1,
            vhdl_source_contract=contract)
    report = json.loads((output / "discovery/demo/report.json").read_text())
    jsonschema.validate(report, SCHEMA)
    canonical = output / "demo.json"
    return result, report, json.loads(canonical.read_text()) if canonical.exists() else None


@pytest.mark.skipif(__import__("shutil").which("ghdl") is None, reason="GHDL unavailable")
def test_selected_capi_libraries_bind_package_and_top(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    _, report, canonical = _run(tmp_path,
        "      - pkg.vhd: {vhdl_library: special}\n"
        "      - top.vhd")
    assert report["final_status"] == "success"
    assert canonical is not None
    selected = report["successful_candidate"]
    assert selected["source_sets"]["selected_target_evidence"]["job_matches_plan"] is True
    assert selected["source_sets"]["vhdl"] == {
        "default_library": "work", "library_overrides": {"pkg.vhd": "special"}}
    assert canonical["source_sets"]["files"] == [
        {"file": "pkg.vhd", "library": "special"},
        {"file": "top.vhd", "library": "work"},
    ]
    assert canonical["source_sets"]["vhdl"] == {"default_library": "work"}
    analyzes = [call for call in selected["invocations"] if call["command"] == "ghdl"
               and "-a" in call["argv"]]
    assert [call["source_files"] for call in analyzes] == [["pkg.vhd"], ["top.vhd"]]
    assert "--work=special" in analyzes[0]["argv"]
    assert "--work=special" not in analyzes[1]["argv"]


@pytest.mark.parametrize("entries,extra,reason", [
    ("      - pkg.vhd: {vhdl_library: ''}\n"
     "      - top.vhd: {vhdl_library: ''}",
     "", "no bindable VHDL library metadata"),
    ("      - pkg.vhd: {vhdl_library: special}\n"
     "      - pkg.vhd: {vhdl_library: work}\n"
     "      - top.vhd: {vhdl_library: work}", "", "repeats a source path"),
    ("      - pkg.vhd: {vhdl_library: special}\n"
     "      - top.vhd: {vhdl_library: work}",
     "    generate: [dynamic]\n", "fileset dependency or generator resolution"),
])
def test_invalid_capi_library_metadata_stops_before_config(tmp_path, entries, extra, reason):
    _, report, canonical = _run(tmp_path, entries, extra=extra)
    assert canonical is None
    assert report["successful_candidate"] is None
    assert reason in report["manifest_selection"]["reason"]
    assert not report["candidates"]


def test_caller_contract_mismatch_cannot_replace_selected_libraries(tmp_path):
    _, report, canonical = _run(
        tmp_path,
        "      - pkg.vhd: {vhdl_library: special}\n"
        "      - top.vhd: {vhdl_library: work}",
        contract={"source_sets": {"files": ["pkg.vhd", "top.vhd"],
                   "vhdl": {"default_library": "work", "library_overrides": {}}}},
    )
    assert canonical is None
    assert report["manifest_selection"]["status"] == "unsupported_manifest"
    assert "conflicts with selected CAPI 2 libraries" in report["manifest_selection"]["reason"]
    assert not report["candidates"]
