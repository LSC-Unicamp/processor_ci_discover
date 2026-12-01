"""Canonical successful output follows the neutral v1 contract."""

import json
from pathlib import Path

import pytest
from jsonschema import validate

from processor_discover.core.config import save_usable_config
from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.config_generator import _validated_vhdl_libraries
from processor_discover.core.output import create_output_json


SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas/core-config-v1.json").read_text())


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
    assert document["schema_version"] == "1.0.0"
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


def test_distinct_flat_files_and_sim_files_become_a_stage_delta(tmp_path):
    flat = _validated()
    flat["files"] = ["pkg.v", "cpu.v"]
    flat["sim_files"] = ["pkg.v", "tb.v"]
    path = save_usable_config(str(tmp_path), flat, "demo")
    document = json.loads(Path(path).read_text())
    assert document["source_sets"]["files"] == ["pkg.v", "cpu.v"]
    assert document["source_sets"]["stages"]["simulation"] == {
        "exclude": ["cpu.v"], "include": ["tb.v"],
    }


def test_unreviewed_simulation_reorder_uses_validated_closure_as_base(tmp_path):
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


def test_invalid_neutral_projection_does_not_replace_existing_config(tmp_path):
    path = Path(save_usable_config(str(tmp_path), _validated(), "demo"))
    original = path.read_bytes()
    invalid = _validated()
    invalid["sim_files"] = ["cpu.v", "cpu.v"]
    with pytest.raises(ValueError, match="neutral core-config/v1 validation failed"):
        save_usable_config(str(tmp_path), invalid, "demo")
    assert path.read_bytes() == original
