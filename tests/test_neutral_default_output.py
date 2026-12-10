"""Canonical successful output follows the neutral v1 contract."""

import json
from pathlib import Path

import pytest
from jsonschema import validate

from processor_discover.core.config import save_usable_config
from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.config_generator import _validated_tool_options, _validated_vhdl_libraries
from processor_discover.reporting.output import create_output_json


SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas/core-config-v1.1.json").read_text())


def _validated():
    config = create_output_json(
        "demo", "https://example.invalid/demo", ["cpu.v"], ["rtl"],
        "CpuCore", "1364-2005", True,
    )
    config["discovery"] = {
        "has_successful_candidate": True,
        "candidate_status": "compilation_success",
        "validation_gate": {"passed": True},
    }
    return config


def test_neutral_v1_is_default_and_does_not_promote_compatibility_assumptions(tmp_path):
    flat = _validated()
    path = save_usable_config(str(tmp_path), flat, "demo")
    document = json.loads(Path(path).read_text())
    validate(document, SCHEMA)
    assert document["schema_version"] == "1.1.0"
    assert document["source_sets"] == {"files": ["cpu.v"], "include_dirs": ["rtl"]}
    assert document["elaboration"] == {"top": "CpuCore"}
    assert "isa" not in document and "integration" not in document
    assert "discovery" not in document and "execution" not in document
    assert flat["schema_version"] == "2.0"  # report input is not mutated


def test_neutral_v1_preserves_authored_sources_recipe_and_explicit_selection(tmp_path):
    flat = _validated()
    flat.update(files=["cpu.v"], source_files=["src/Cpu.scala", "src/Cpu.scala"],
                pre_script='sbt "runMain CpuMain"')
    path = save_usable_config(str(tmp_path), flat, "demo", family="demo",
                              selected_values={"WIDTH": 32})
    document = json.loads(Path(path).read_text())
    validate(document, SCHEMA)
    assert document["source_sets"]["source_files"] == ["src/Cpu.scala", "src/Cpu.scala"]
    assert document["preparation"]["generator"]["command"] == flat["pre_script"]
    assert document["design"] == {"family": "demo", "selected_values": {"WIDTH": 32}}


def test_distinct_flat_files_do_not_expand_validated_neutral_closure(tmp_path):
    flat = _validated()
    flat["files"] = ["pkg.v", "cpu.v"]
    flat["sim_files"] = ["pkg.v", "tb.v"]
    path = save_usable_config(str(tmp_path), flat, "demo")
    document = json.loads(Path(path).read_text())
    assert document["source_sets"]["files"] == ["pkg.v", "tb.v"]
    assert "stages" not in document["source_sets"]


def test_unreviewed_simulation_reorder_keeps_only_executed_order(tmp_path):
    flat = _validated()
    flat["files"] = ["pkg.v", "cpu.v"]
    flat["sim_files"] = ["cpu.v", "pkg.v"]
    path = save_usable_config(str(tmp_path), flat, "demo")
    document = json.loads(Path(path).read_text())
    assert document["source_sets"] == {"files": ["cpu.v", "pkg.v"], "include_dirs": ["rtl"]}


def test_selected_ghdl_library_is_preserved_in_neutral_sources(tmp_path):
    flat = _validated()
    flat["sim_files"] = ["pkg.vhd", "cpu.vhd"]
    candidate = CandidateResult(top_module="CpuCore", files=flat["sim_files"],
        invocations=[CandidateInvocationRecord(
            command="ghdl", argv=["ghdl", "-a", "--work=corelib", "pkg.vhd"],
            input_files=["pkg.vhd"], source_files=["pkg.vhd"], outcome="success", exit_code=0,
        ), CandidateInvocationRecord(
            command="ghdl", argv=["ghdl", "-a", "--work=corelib", "cpu.vhd"],
            input_files=["cpu.vhd"], source_files=["cpu.vhd"], outcome="success", exit_code=0,
        )])
    vhdl = _validated_vhdl_libraries(candidate, str(tmp_path))
    path = save_usable_config(str(tmp_path), flat, "demo", vhdl=vhdl)
    document = json.loads(Path(path).read_text())
    assert document["source_sets"]["vhdl"]["default_library"] == "corelib"
    assert document["source_sets"]["files"] == [
        {"file": "pkg.vhd", "library": "corelib"},
        {"file": "cpu.vhd", "library": "corelib"},
    ]


def test_selected_mixed_vhdl_libraries_and_simulation_options(tmp_path):
    flat = _validated()
    flat["sim_files"] = ["pkg.vhd", "cpu.vhd"]
    candidate = CandidateResult(top_module="CpuCore", files=flat["sim_files"],
        extra_flags=["--std=08", "-frelaxed"],
        invocations=[CandidateInvocationRecord(
            command="ghdl", argv=["ghdl", "-a", "--std=08", "-frelaxed",
                                  "--work=support", "pkg.vhd"],
            input_files=["pkg.vhd"], source_files=["pkg.vhd"],
            outcome="success", exit_code=0,
        ), CandidateInvocationRecord(
            command="ghdl", argv=["ghdl", "-a", "--std=08", "-frelaxed",
                                  "--work=core", "cpu.vhd"],
            input_files=["cpu.vhd"], source_files=["cpu.vhd"],
            outcome="success", exit_code=0,
        )])
    options = _validated_tool_options(candidate)
    assert options == {"simulation": {"flags": {"ghdl": ["--std=08", "-frelaxed"]}}}
    path = save_usable_config(str(tmp_path), flat, "demo",
        vhdl=_validated_vhdl_libraries(candidate, str(tmp_path)), tool_options=options)
    document = json.loads(Path(path).read_text())
    validate(document, SCHEMA)
    assert document["source_sets"]["files"] == [
        {"file": "pkg.vhd", "library": "support"},
        {"file": "cpu.vhd", "library": "core"},
    ]
    assert document["tool_options"] == options


def test_selected_verilator_defines_are_separate_from_warning_flags():
    candidate = CandidateResult(top_module="CpuCore", files=["cpu.sv"],
        extra_flags=["-DSIMULATION", "-DFEATURE=1", "-Wno-fatal"],
        invocations=[CandidateInvocationRecord(
            command="verilator", argv=["verilator", "-DSIMULATION", "-DFEATURE=1",
                                        "-Wno-fatal", "cpu.sv"],
            input_files=["cpu.sv"], source_files=["cpu.sv"],
            outcome="success", exit_code=0,
        )])
    assert _validated_tool_options(candidate) == {"simulation": {
        "defines": ["SIMULATION", "FEATURE=1"],
        "flags": {"verilator": ["-Wno-fatal"]},
    }}


def test_invalid_neutral_projection_does_not_replace_existing_config(tmp_path):
    path = Path(save_usable_config(str(tmp_path), _validated(), "demo"))
    original = path.read_bytes()
    invalid = _validated()
    invalid["sim_files"] = ["cpu.v", "cpu.v"]
    with pytest.raises(ValueError, match="neutral core-config/v1 validation failed"):
        save_usable_config(str(tmp_path), invalid, "demo")
    assert path.read_bytes() == original
