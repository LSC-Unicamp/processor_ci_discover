"""Real, bounded 7D selections through the independent 7A runner."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
NEUTRAL_SRC = Path("/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src")


def _run(tmp_path, source, kind, selections, cap=2, catalog=None, neutral=True):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / ("Cpu.vhd" if kind == "vhdl_generic" else "Cpu.sv")).write_text(source)
    catalog = catalog or {"parameters": [{"name": "WIDTH", "type": "int", "default": 8,
               "application": {"kind": kind, "target": "WIDTH"}}]}
    request = {"schema_version": "1.0", "sweep": {
        "family": "cpu", "catalog": catalog, "top_module": "Cpu", "selections": selections}}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    output = tmp_path / "output"
    env = os.environ.copy()
    if neutral:
        env["PYTHONPATH"] = str(NEUTRAL_SRC) + os.pathsep + str(ROOT)
    else:
        # A globally installed optional package must not change this test of
        # the unavailable-contract path.
        blocker = tmp_path / "without_contract" / "processor_ci_configuration_contracts"
        blocker.mkdir(parents=True)
        (blocker / "__init__.py").write_text(
            "raise ModuleNotFoundError('contracts unavailable', name='processor_ci_configuration_contracts')\n")
        env["PYTHONPATH"] = str(blocker.parent) + os.pathsep + str(ROOT)
    completed = subprocess.run(
        [sys.executable, "-m", "processor_discover.cli", "-u", "https://example.invalid/cpu",
         "-l", str(repo), "-p", str(output), "--core-name", "cpu", "--output-mode", "json",
         "--variant-request", str(path), "--max-variants", str(cap)],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    return completed, json.loads(completed.stdout), output


@pytest.mark.skipif(shutil.which("verilator") is None or not NEUTRAL_SRC.exists(),
                    reason="Verilator or neutral contract unavailable")
def test_verilog_bounded_dedup_and_authored_values(tmp_path):
    run, result, output = _run(tmp_path,
        "module Cpu #(parameter int WIDTH = 8)(); logic [WIDTH-1:0] data; endmodule\n",
        "verilog_top_param", [
            {"choices": [{"name": "WIDTH", "value": 8}]},
            {"selected_values": {"WIDTH": 8}},
            {"preset_id": "wide", "selected_values": {"WIDTH": 16}},
            {"selected_values": {"WIDTH": 32}}], cap=2)
    assert run.returncode == 0, run.stderr
    assert result["duplicate_indices"] == [1]
    assert len(result["variants"]) == 2 and len(result["untried"]) == 1
    for row, width in zip(result["variants"], (8, 16)):
        assert row["status"] == "validated"
        config = json.loads(Path(row["config_path"]).read_text())
        report = json.loads(Path(row["report_path"]).read_text())
        assert config["design"]["selected_values"] == {"WIDTH": width}
        assert any(f"-GWIDTH={width}" in call["argv"]
                   for call in report["successful_candidate"]["invocations"])
    assert result["untried"][0]["status"] == "untried"
    assert not (output / "cpu.json").exists()


@pytest.mark.skipif(shutil.which("ghdl") is None or not NEUTRAL_SRC.exists(),
                    reason="GHDL or neutral contract unavailable")
def test_vhdl_selected_generic_real_validation(tmp_path):
    source = ("entity Cpu is generic (WIDTH : integer := 8); end Cpu;\n"
              "architecture rtl of Cpu is begin process begin "
              "assert WIDTH = 8 report \"wrong WIDTH\" severity failure; wait; "
              "end process; end rtl;\n")
    run, result, _ = _run(tmp_path, source, "vhdl_generic", [
        {"selected_values": {"WIDTH": 8}}, {"selected_values": {"WIDTH": 16}}])
    assert run.returncode == 14, run.stderr
    assert [row["status"] for row in result["variants"]] == ["validated", "no_success"]
    good, bad = result["variants"]
    assert json.loads(Path(good["config_path"]).read_text())["design"]["selected_values"] == {"WIDTH": 8}
    assert bad["config_path"] is None
    assert any("-gWIDTH=16" in call["argv"] for call in
               json.loads(Path(bad["report_path"]).read_text())["candidates"][0]["invocations"])


@pytest.mark.skipif(not NEUTRAL_SRC.exists(), reason="neutral contract unavailable")
def test_generator_selected_choice_is_explicitly_blocked(tmp_path):
    catalog = {"parameters": [{"name": "STAGES", "type": "int",
               "application": {"kind": "private_recipe", "recipe": "cpu"}}]}
    run, result, _ = _run(tmp_path, "module Cpu(); endmodule\n", "private_recipe",
                          [{"selected_values": {"STAGES": 2}}], cap=1, catalog=catalog)
    assert run.returncode != 0
    assert result["variants"][0]["status"] == "blocked"
    row = result["variants"][0]
    assert row["config_path"] is None
    report = json.loads(Path(row["report_path"]).read_text())
    candidate = report["candidates"][0]
    assert candidate["build_context"]["selected_binding"]["generator_inputs"] == {"STAGES": 2}
    assert candidate["invocations"][0]["outcome"] == "skipped"


@pytest.mark.skipif(not NEUTRAL_SRC.exists(), reason="neutral contract unavailable")
def test_invalid_later_choice_fails_before_any_tool_or_output(tmp_path):
    run, result, output = _run(tmp_path, "module Cpu(); endmodule\n", "verilog_top_param", [
        {"selected_values": {"WIDTH": 8}}, {"selected_values": {"WIDTH": "bad"}}], cap=1)
    assert run.returncode == 2 and result["status"] == "input_error"
    assert not output.exists()


@pytest.mark.skipif(not NEUTRAL_SRC.exists(), reason="neutral contract unavailable")
@pytest.mark.parametrize("catalog,selection", [
    ({"parameters": [{"name": "WIDTH", "type": "int"}]}, {"WIDTH": 8}),
    ({"parameters": [{"name": name, "type": "int", "application":
       {"kind": "verilog_top_param", "target": "WIDTH"}} for name in ("A", "B")]},
     {"A": 8, "B": 16}),
])
def test_unsupported_or_conflicting_binding_fails_before_output(tmp_path, catalog, selection):
    run, result, output = _run(tmp_path, "module Cpu(); endmodule\n", "verilog_top_param",
                               [{"selected_values": selection}], catalog=catalog)
    assert run.returncode == 2 and result["status"] == "input_error"
    assert not output.exists()


def test_missing_neutral_package_fails_before_output(tmp_path):
    run, result, output = _run(tmp_path, "module Cpu(); endmodule\n", "verilog_top_param",
                               [{"selected_values": {"WIDTH": 8}}], neutral=False)
    assert run.returncode == 2 and result["status"] == "input_error"
    assert "neutral_contract_unavailable" in run.stderr
    assert not output.exists()
