"""Assembled opt-in selected-binding evidence using local HDL tools."""

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config

pytest.importorskip("processor_ci_configuration_contracts")

SCHEMA = Path(__file__).parents[1] / "schemas" / "report-schema-v1.json"


def _run(repo, out, selected, catalog, top="CpuCore"):
    config = generate_processor_config(
        "https://example.invalid/demo", str(out), local_repo=str(repo),
        top_module_override=top, selected_values=selected,
        selection_family="cpu", selection_catalog=catalog,
    )
    report = json.loads((out / "discovery" / "demo" / "report.json").read_text())
    jsonschema.validate(report, json.loads(SCHEMA.read_text()))
    return config, report


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_verilog_selected_value_changes_real_argv_and_candidate_id(tmp_path):
    repo = tmp_path / "rtl"
    repo.mkdir()
    (repo / "CpuCore.sv").write_text(
        "module CpuCore #(parameter int WIDTH = 8)();\n"
        "  logic [WIDTH-1:0] data;\n"
        "endmodule\n"
    )
    catalog = {"parameters": [{"name": "WIDTH", "type": "int",
               "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]}
    results = [_run(repo, tmp_path / f"out{value}", {"WIDTH": value}, catalog)
               for value in (8, 16)]
    ids = []
    for value, (config, report) in zip((8, 16), results):
        assert config["is_simulable"] is True
        assert len(report["candidates"]) == 1
        candidate = report["candidates"][0]
        assert candidate["status"] == "compilation_success"
        assert candidate["build_context"]["selected_binding"]["selected_values"] == {"WIDTH": value}
        assert candidate["extra_flags"][-1] == f"-GWIDTH={value}"
        assert any(f"-GWIDTH={value}" in invocation["argv"]
                   for invocation in candidate["invocations"] if invocation["argv"])
        ids.append(candidate["candidate_id"])
    assert ids[0] != ids[1]


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_vhdl_selected_generic_is_executed_and_failure_is_not_published(tmp_path):
    repo = tmp_path / "rtl"
    repo.mkdir()
    (repo / "CpuCore.vhd").write_text(
        "entity CpuCore is generic (WIDTH : integer := 8); end CpuCore;\n"
        "architecture rtl of CpuCore is begin\n"
        "  process begin assert WIDTH = 8 report \"wrong WIDTH\" severity failure; wait; end process;\n"
        "end rtl;\n"
    )
    catalog = {"parameters": [{"name": "WIDTH", "type": "int",
               "application": {"kind": "vhdl_generic", "target": "WIDTH"}}]}
    good, good_report = _run(repo, tmp_path / "good", {"WIDTH": 8}, catalog)
    bad, bad_report = _run(repo, tmp_path / "bad", {"WIDTH": 16}, catalog)
    assert good["is_simulable"] is True
    assert any("-gWIDTH=8" in item["argv"] for item in good_report["candidates"][0]["invocations"])
    assert bad["is_simulable"] is False
    assert bad_report["candidates"][0]["status"] == "failure"
    assert any("-gWIDTH=16" in item["argv"] for item in bad_report["candidates"][0]["invocations"])
    assert not (tmp_path / "bad" / "demo.json").exists()


def test_invalid_selected_value_fails_before_repo_or_config_access(tmp_path):
    catalog = {"parameters": [{"name": "WIDTH", "type": "int",
               "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]}
    with pytest.raises(ValueError, match="unknown_parameter"):
        _run(tmp_path / "missing", tmp_path / "out", {"UNKNOWN": 1}, catalog)
    assert not (tmp_path / "out").exists()


def test_binding_for_wrong_frontend_cannot_publish_config(tmp_path):
    repo = tmp_path / "rtl"
    repo.mkdir()
    (repo / "CpuCore.sv").write_text("module CpuCore(); endmodule\n")
    catalog = {"parameters": [{"name": "WIDTH", "type": "int",
               "application": {"kind": "vhdl_generic", "target": "WIDTH"}}]}
    config, report = _run(repo, tmp_path / "out", {"WIDTH": 8}, catalog)
    assert not config or config["is_simulable"] is False
    assert report["candidates"][0]["status"] == "failure"
    assert "do not apply to Verilator" in report["candidates"][0]["errors"][0]
    assert report["candidates"][0]["invocations"][0]["outcome"] == "skipped"
    assert not (tmp_path / "out" / "demo.json").exists()


def test_private_recipe_selection_has_distinct_blocked_identity_without_execution(tmp_path):
    repo = tmp_path / "rtl"
    repo.mkdir()
    catalog = {"parameters": [{"name": "STAGES", "type": "int",
               "application": {"kind": "private_recipe", "recipe": "cpu"}}]}
    ids = []
    for stages in (2, 3):
        out = tmp_path / f"out{stages}"
        config, report = _run(repo, out, {"STAGES": stages}, catalog)
        assert config == {}
        assert report["final_status"] == "blocked"
        candidate = report["candidates"][0]
        assert candidate["status"] == "inconclusive"
        assert candidate["build_context"]["selected_binding"]["generator_inputs"] == {"STAGES": stages}
        assert candidate["invocations"][0]["outcome"] == "skipped"
        assert "exact reviewed value-to-recipe mapping" in candidate["errors"][0]
        assert not (out / "demo.json").exists()
        ids.append(candidate["candidate_id"])
    assert ids[0] != ids[1]
    assert list(repo.iterdir()) == []


def test_invalid_private_value_precedes_reviewed_recipe_git_probe(tmp_path):
    catalog = {"parameters": [{"name": "STAGES", "type": "int",
               "application": {"kind": "private_recipe", "recipe": "cpu"}}]}
    with patch("processor_discover.core.config_generator.subprocess.run") as command:
        with pytest.raises(ValueError):
            generate_processor_config(
                "https://example.invalid/cpu", str(tmp_path / "out"),
                local_repo=str(tmp_path / "absent"), core_name="cpu",
                top_module_override="Cpu", selected_values={"STAGES": "bad"},
                selection_family="cpu", selection_catalog=catalog,
                reviewed_chisel_sbt={"profile": "rv_bench_rtl_validation"},
            )
    command.assert_not_called()
    assert not (tmp_path / "out").exists()
