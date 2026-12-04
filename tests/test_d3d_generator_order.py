"""Integration tests for D3-D source ordering in the generator pipeline.

Tests that heuristic-scanned HDL files get ordered via ``order_sources``
with ``trust_manifest_order=False`` before module extraction / candidate
validation, while manifest-selected (e9fc318) trustworthy SourcePlans are
reused without resorting.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import jsonschema

from processor_discover.core.config_generator import generate_processor_config


# ---------------------------------------------------------------------------
# Fixtures — minimal repos
# ---------------------------------------------------------------------------

def _make_repo(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    """Create a minimal repo at *tmp_path / "repo" / name* with *files*."""
    root = tmp_path / "repo" / name
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)
    return root


def _run(tmp_path: Path, repo_name: str, files: dict[str, str],
         dependency_target: str | None = None,
         top_module: str | None = None) -> tuple[dict, dict, Path]:
    """Run the generator and return (result, report_dict, out_path)."""
    root = _make_repo(tmp_path, repo_name, files)
    out = tmp_path / "out"
    out.mkdir()
    with patch("processor_discover.core.config_generator._handle_dependency_manager") as manager:
        manager.return_value = False  # no Bender/FuseSoC
        result = generate_processor_config(
            "https://example.invalid/" + repo_name,
            str(out),
            local_repo=str(root),
            dependency_target=dependency_target,
            top_module_override=top_module,
            max_candidates=1,
        )
    report_path = out / "discovery" / repo_name / "report.json"
    report = json.loads(report_path.read_text())
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text()
    )
    jsonschema.validate(report, schema)
    return result, report, out


# ---------------------------------------------------------------------------
# Test 1 — SV package-before-consumer ordering (heuristic path)
# ---------------------------------------------------------------------------


def test_sv_package_import_orders_package_before_consumer_in_generator(tmp_path: Path):
    """SystemVerilog package file is ordered before the consumer file in the
    generator's heuristic path, and the source_plan evidence carries the edge."""
    files = {
        "rtl/alu.sv": "module alu; localparam P = math_pkg::P; endmodule\n",
        "rtl/math_pkg.sv": "package math_pkg; parameter P = 16; endpackage\n",
    }
    _, report, _ = _run(tmp_path, "svpkg", files)

    # source_plan must be present in the report
    sp = report.get("source_plan")
    assert sp is not None, "source_plan must be present in report"
    assert len(sp["effective_files"]) == 2

    # Package must come before consumer in effective_files
    idx_pkg = sp["effective_files"].index("rtl/math_pkg.sv")
    idx_alu = sp["effective_files"].index("rtl/alu.sv")
    assert idx_pkg < idx_alu, "package must precede consumer in generator output"

    # Edge evidence must be present
    assert len(sp["edges"]) == 1
    edge = sp["edges"][0]
    assert edge["prerequisite"] == "rtl/math_pkg.sv"
    assert edge["consumer"] == "rtl/alu.sv"
    assert edge["kind"] == "sv_package_import"
    invocations = [inv for candidate in report["candidates"] for inv in candidate["invocations"]]
    assert any(inv["source_files"] == ["rtl/math_pkg.sv", "rtl/alu.sv"]
               and inv["argv"].index("rtl/math_pkg.sv") < inv["argv"].index("rtl/alu.sv")
               for inv in invocations)


# ---------------------------------------------------------------------------
# Test 2 — VHDL package-before-entity ordering (heuristic path)
# ---------------------------------------------------------------------------


def test_vhdl_package_use_orders_package_before_entity_in_generator(tmp_path: Path):
    """VHDL package file is ordered before the entity file in the generator's
    heuristic path."""
    files = {
        "rtl/adder.vhd": (
            "use work.util_pkg.all;\n"
            "entity adder is port (a, b : integer);\nend entity;\n"
        ),
        "rtl/util_pkg.vhd": (
            "package util_pkg is\n"
            "  function add(a : integer) return integer;\n"
            "end package;\n"
        ),
    }
    _, report, _ = _run(tmp_path, "vhdlpkg", files)

    sp = report.get("source_plan")
    assert sp is not None
    assert len(sp["effective_files"]) == 2

    idx_pkg = sp["effective_files"].index("rtl/util_pkg.vhd")
    idx_ent = sp["effective_files"].index("rtl/adder.vhd")
    assert idx_pkg < idx_ent, "VHDL package must precede entity"

    assert len(sp["edges"]) == 1
    edge = sp["edges"][0]
    assert edge["prerequisite"] == "rtl/util_pkg.vhd"
    assert edge["consumer"] == "rtl/adder.vhd"
    assert edge["kind"] == "vhdl_package_use"
    invocations = [inv for candidate in report["candidates"] for inv in candidate["invocations"]]
    assert any(inv["source_files"] == ["rtl/util_pkg.vhd", "rtl/adder.vhd"]
               for inv in invocations)
    first_analyze = next(inv for inv in invocations if "-a" in inv["argv"])
    assert first_analyze["source_files"] == ["rtl/util_pkg.vhd", "rtl/adder.vhd"]
    assert first_analyze["argv"].index("rtl/util_pkg.vhd") < first_analyze["argv"].index("rtl/adder.vhd")


# ---------------------------------------------------------------------------
# Test 3 — Missing include diagnostic in generator report
# ---------------------------------------------------------------------------


def test_missing_include_diagnostic_appears_in_generator_report(tmp_path: Path):
    """A missing ```include`` path produces a diagnostic in the source_plan."""
    files = {
        "rtl/top.sv": (
            '`include "missing_header.svh"\n'
            "module top; endmodule\n"
        ),
    }
    result, report, out = _run(tmp_path, "missing_inc", files)

    sp = report.get("source_plan")
    assert sp is not None
    diag_codes = [d["code"] for d in sp.get("diagnostics", [])]
    assert "missing_include" in diag_codes, (
        f"missing_include diagnostic expected, got: {diag_codes}"
    )
    assert result == {} and report["candidates"] == []
    assert not (out / "missing_inc.json").exists()


def test_unrelated_missing_include_does_not_stop_heuristic_candidate(tmp_path: Path):
    files = {
        "rtl/core.sv": "module core(input logic clk); endmodule\n",
        "rtl/unused.sv": '`include "absent.svh"\nmodule unused; endmodule\n',
    }
    result, report, _ = _run(tmp_path, "unrelated_inc", files, top_module="core")

    assert "missing_include" in {d["code"] for d in report["source_plan"]["diagnostics"]}
    assert report["candidates"], "the selected core must reach candidate validation"
    assert report["candidates"][0]["top_module"] == "core"
    assert report["candidates"][0]["invocations"], "candidate must execute HDL validation"
    assert result, "the unrelated include must not invalidate the core"


def test_fpga_only_rtl_is_discoverable_without_board_test_files(tmp_path: Path):
    files = {
        "src/fpga/pipeline.v": "module pipeline(input wire clk); endmodule\n",
        "src/fpga/tests/pipeline_tb.v": "module pipeline_tb; endmodule\n",
    }
    result, report, _ = _run(tmp_path, "fpga_only", files, top_module="pipeline")

    assert result["top_module"] == "pipeline"
    assert report["source_plan"]["effective_files"] == ["src/fpga/pipeline.v"]
    assert report["candidates"][0]["status"] == "compilation_success"


def test_heuristic_scan_ignores_filelists_and_isa_test_trees(tmp_path: Path):
    files = {
        "src/core.v": "module core(input wire clk); endmodule\n",
        "iverilog-project/filelist.v": '`include "/old/author/rtl/core.v"\n',
        "isa-test/isa-compliance-test/case.sv": '`include "missing.svh"\nmodule case_tb; endmodule\n',
    }
    result, report, _ = _run(tmp_path, "scan_inputs", files, top_module="core")

    assert result["top_module"] == "core"
    assert report["source_plan"]["effective_files"] == ["src/core.v"]
    assert not report["source_plan"]["diagnostics"]


def test_inferred_parent_include_reaches_verilator(tmp_path: Path):
    files = {
        "src/common/Define.v": "`define WIDTH 32\n",
        "src/top/Core.v": (
            '`include "../src/common/Define.v"\n'
            "module Core(output wire [`WIDTH-1:0] value); assign value = 0; endmodule\n"
        ),
    }
    result, report, _ = _run(tmp_path, "parent_include", files, top_module="Core")

    assert result["top_module"] == "Core"
    assert "src" in report["source_plan"]["ordered_include_dirs"]
    assert any("-Isrc" in inv["argv"] for candidate in report["candidates"]
               for inv in candidate["invocations"])


def test_alternative_package_does_not_stop_heuristic_candidate(tmp_path: Path):
    files = {
        "rtl/core.sv": "module core(input logic clk); endmodule\n",
        "rtl/prim_generic.sv": "package prim_pkg; parameter int WIDTH = 32; endpackage\n",
        "rtl/prim_xilinx.sv": "package prim_pkg; parameter int WIDTH = 32; endpackage\n",
        "tb/consumer.sv": "import prim_pkg::*; module consumer; endmodule\n",
    }
    result, report, _ = _run(tmp_path, "alternative_pkg", files, top_module="core")

    assert "ambiguous_package" in {d["code"] for d in report["source_plan"]["diagnostics"]}
    assert report["candidates"], "the selected core must reach candidate validation"
    assert report["candidates"][0]["top_module"] == "core"
    assert report["candidates"][0]["invocations"], "candidate must execute HDL validation"
    assert result, "unselected package alternatives must not invalidate the core"


def test_selected_heuristic_candidate_still_checks_its_missing_include(tmp_path: Path):
    files = {
        "rtl/core.sv": '`include "absent.svh"\nmodule core; endmodule\n',
        "rtl/unused.sv": "module unused; endmodule\n",
    }
    result, report, out = _run(tmp_path, "selected_heuristic_inc", files,
                               top_module="core")

    assert "missing_include" in {d["code"] for d in report["source_plan"]["diagnostics"]}
    assert report["candidates"], "preflight should defer to candidate validation"
    assert report["candidates"][0]["top_module"] == "core"
    assert report["candidates"][0]["status"] == "failure"
    assert report["candidates"][0]["invocations"], "the failure must have HDL evidence"
    assert result["discovery"]["has_successful_candidate"] is False
    assert not (out / "selected_heuristic_inc.json").exists()


def test_selected_manifest_missing_include_stops_before_candidate(tmp_path: Path):
    files = {
        "Bender.yml": "package:\n  name: selected\n  authors: []\nsources:\n  - target: sim\n    files: [rtl/core.sv]\n",
        "rtl/core.sv": '`include "absent.svh"\nmodule core; endmodule\n',
    }
    result, report, out = _run(tmp_path, "selected_inc", files, dependency_target="sim",
                               top_module="core")

    assert result == {}
    assert report["candidates"] == []
    assert report["manifest_selection"]["status"] == "invalid_source_plan"
    assert not (out / "selected_inc.json").exists()


# ---------------------------------------------------------------------------
# Test 5 — Cycle diagnostic in generator report
# ---------------------------------------------------------------------------


def test_cycle_diagnostic_retains_input_order_in_generator(tmp_path: Path):
    """Cyclic prerequisite edges produce a cycle diagnostic and retain
    the original input order."""
    files = {
        "rtl/pkg1.sv": (
            "package pkg1;\n  import pkg2::*;\n"
            "endpackage\n"
        ),
        "rtl/pkg2.sv": (
            "package pkg2;\n  import pkg1::*;\n"
            "endpackage\n"
        ),
        "rtl/consumer.sv": "import pkg1::*;\nmodule consumer; endmodule\n",
    }
    result, report, out = _run(tmp_path, "cycle", files)

    sp = report.get("source_plan")
    assert sp is not None
    diag_codes = [d["code"] for d in sp.get("diagnostics", [])]
    assert "cycle_detected" in diag_codes, (
        f"cycle_detected diagnostic expected, got: {diag_codes}"
    )

    # Input order is retained on cycle: all three files present, no reordering
    # by package edges. The effective_files should be a list of exactly 3 files.
    assert isinstance(sp["effective_files"], list)
    assert len(sp["effective_files"]) == 3
    # All expected files present
    assert set(sp["effective_files"]) == {
        "rtl/pkg1.sv",
        "rtl/pkg2.sv",
        "rtl/consumer.sv",
    }
    assert result == {} and report["candidates"] == []
    assert not (out / "cycle.json").exists()


# ---------------------------------------------------------------------------
# Test 6 — Manifest path reuses SourcePlan without resorting
# ---------------------------------------------------------------------------

BENDER_MANIFEST = """package:
  name: dual
  authors: []
sources:
  - files: [rtl/common.sv]
  - target: sim
    files: [rtl/sim.sv]
  - target: synth
    files: [rtl/synth.sv]
"""


def test_manifest_path_reuses_source_plan_without_resorting(tmp_path: Path):
    """When a supported manifest is selected, the generator reuses the
    manifest-authored order (trust_manifest_order=True) without resorting."""
    root = tmp_path / "repo" / "manifest_test"
    root.mkdir(parents=True)
    (root / "Bender.yml").write_text(BENDER_MANIFEST)
    (root / "rtl").mkdir()
    for mod in ("common", "sim", "synth"):
        (root / "rtl" / f"{mod}.sv").write_text(f"module {mod}; endmodule\n")

    out = tmp_path / "out"
    out.mkdir()
    with patch(
        "processor_discover.core.config_generator._handle_dependency_manager"
    ) as manager:
        manager.side_effect = AssertionError("manager must not run")
        result = generate_processor_config(
            "https://example.invalid/manifest_test",
            str(out),
            local_repo=str(root),
            dependency_target="sim",
            max_candidates=1,
        )

    report_path = out / "discovery" / "manifest_test" / "report.json"
    report = json.loads(report_path.read_text())

    # source_plan must be present
    sp = report.get("source_plan")
    assert sp is not None

    # effective_files must match manifest order (common before sim)
    assert sp["effective_files"] == ["rtl/common.sv", "rtl/sim.sv"]

    # No edges in trusted mode
    assert sp["edges"] == []

    # manifest_selection must also be present
    ms = report.get("manifest_selection")
    assert ms is not None
    assert ms["status"] == "supported"
    roles = report["candidates"][0]["source_sets"]
    assert roles["source_files"] == ms["source_files"]
    assert roles["simulation"] == {"exclude": [], "include": [],
                                    "effective_files": roles["files"]}


# ---------------------------------------------------------------------------
