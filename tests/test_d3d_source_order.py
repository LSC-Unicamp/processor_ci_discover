"""Focused behavioral tests for the D3-D source-order planner.

Three tests covering:

1. Trusted manifest order plus duplicate diagnosis.
2. SystemVerilog and VHDL package-before-consumer ordering with exact
   edge evidence.
3. Missing-include diagnostics and cycle diagnostic with stable
   retained input order.
"""

from __future__ import annotations

from pathlib import Path
import pytest
from processor_discover.sources.source_order import order_sources, SourcePlan


# ---------------------------------------------------------------------------
# Test 1 — trusted manifest order plus duplicate
# ---------------------------------------------------------------------------


def test_trusted_manifest_order_preserves_authoring_and_diagnoses_duplicates(
    tmp_path: Path,
) -> None:
    """When trust_manifest_order=True the planner preserves first-occurrence
    order and diagnoses duplicates without silently changing other order."""
    # Create four source files in non-package order
    files: dict[str, str] = {
        "rtl/consumer.v": "module consumer; endmodule\n",
        "rtl/top.sv":     "module top; endmodule\n",
        "rtl/util.v":     "module util; endmodule\n",
        "rtl/common.v":   "module common; endmodule\n",
    }
    for name, content in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content)

    # Present in consumer -> top -> util -> common order with a duplicate
    source_files = [
        "rtl/consumer.v",
        "rtl/top.sv",
        "rtl/util.v",
        "rtl/common.v",
        "rtl/top.sv",  # duplicate
    ]

    plan = order_sources(
        str(tmp_path),
        source_files,
        trust_manifest_order=True,
    )

    # Effective files: first-occurrence order preserved, duplicate removed
    assert plan.effective_files == (
        "rtl/consumer.v",
        "rtl/top.sv",
        "rtl/util.v",
        "rtl/common.v",
    )
    assert plan.ordered_include_dirs == ()
    assert plan.ordered_defines == ()

    # No edges in trusted mode
    assert plan.edges == ()

    # Exactly one diagnostic for the duplicate
    assert len(plan.diagnostics) == 1
    diag = plan.diagnostics[0]
    assert diag.code == "duplicate_path"
    assert diag.path == "rtl/top.sv"
    assert "duplicate" in diag.details.lower()


def test_trusted_order_with_include_and_defines_passthrough(
    tmp_path: Path,
) -> None:
    """Include dirs and defines pass through unchanged in trusted mode."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rtl/top.v").write_text('`include "header.svh"\nmodule top; endmodule\n')
    (tmp_path / "rtl/header.svh").write_text("`define FEATURE 1\n")

    plan = order_sources(
        str(tmp_path),
        ["rtl/top.v"],
        trust_manifest_order=True,
        include_dirs=("rtl", "include"),
        defines=("SIMULATION=1", "WIDTH=32"),
    )

    assert plan.effective_files == ("rtl/top.v",)
    assert plan.ordered_include_dirs == ("rtl", "include")
    assert plan.ordered_defines == ("SIMULATION=1", "WIDTH=32")
    assert not any(d.code == "missing_include" for d in plan.diagnostics)


def test_heuristic_include_uses_unique_parent_of_observed_header_dir(tmp_path: Path) -> None:
    (tmp_path / "src/common").mkdir(parents=True)
    (tmp_path / "src/top").mkdir(parents=True)
    (tmp_path / "src/common/Define.v").write_text("`define WIDTH 32\n")
    (tmp_path / "src/top/Core.v").write_text(
        '`include "../src/common/Define.v"\nmodule Core; endmodule\n'
    )

    plan = order_sources(
        str(tmp_path), ["src/top/Core.v"], include_dirs=["src/common"]
    )
    assert plan.ordered_include_dirs == ("src/common", "src")
    assert plan.diagnostics == ()

    authored = order_sources(
        str(tmp_path), ["src/top/Core.v"], trust_manifest_order=True,
        include_dirs=["src/common"],
    )
    assert authored.ordered_include_dirs == ("src/common",)
    assert any(d.code == "missing_include" for d in authored.diagnostics)


def test_heuristic_include_does_not_choose_ambiguous_parent(tmp_path: Path) -> None:
    for directory in ("x/headers", "y/headers", "x/a", "y/a", "rtl"):
        (tmp_path / directory).mkdir(parents=True)
    (tmp_path / "x/headers/def.v").write_text("`define WIDTH 8\n")
    (tmp_path / "y/headers/def.v").write_text("`define WIDTH 16\n")
    (tmp_path / "rtl/top.v").write_text(
        '`include "headers/def.v"\nmodule top; endmodule\n'
    )

    plan = order_sources(str(tmp_path), ["rtl/top.v"], include_dirs=["x/a", "y/a"])
    assert plan.ordered_include_dirs == ("x/a", "y/a")
    assert any(d.code == "missing_include" for d in plan.diagnostics)


# ---------------------------------------------------------------------------
# Test 2 — SV and VHDL package-before-consumer order and edge evidence
# ---------------------------------------------------------------------------


def test_sv_package_import_orders_package_before_consumer(
    tmp_path: Path,
) -> None:
    """SystemVerilog package import edges cause the package file to sort
    before the consumer file."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    pkg_content = "package math_pkg; parameter P = 16; endpackage\n"
    consumer_content = (
        "module alu; localparam P = math_pkg::P; endmodule\n"
    )
    (tmp_path / "rtl/math_pkg.sv").write_text(pkg_content)
    (tmp_path / "rtl/alu.sv").write_text(consumer_content)

    # Present consumer first — planner must reorder
    plan = order_sources(
        str(tmp_path),
        ["rtl/alu.sv", "rtl/math_pkg.sv"],
        trust_manifest_order=False,
    )

    # Package must come before consumer
    idx_pkg = plan.effective_files.index("rtl/math_pkg.sv")
    idx_alu = plan.effective_files.index("rtl/alu.sv")
    assert idx_pkg < idx_alu, "package must precede consumer"

    # Exactly one edge with correct provenance
    assert len(plan.edges) == 1
    edge = plan.edges[0]
    assert edge.prerequisite == "rtl/math_pkg.sv"
    assert edge.consumer == "rtl/alu.sv"
    assert edge.kind == "sv_package_import"
    assert "math_pkg" in edge.evidence


def test_vhdl_package_use_orders_package_before_entity(
    tmp_path: Path,
) -> None:
    """VHDL package use edges cause the package file to sort before the
    entity file."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    pkg_content = "package util_pkg is\n  function add(a : integer) return integer;\nend package;\n"
    entity_content = (
        "use work.util_pkg.all;\n"
        "entity adder is\n  port (a, b : integer);\nend entity;\n"
    )
    (tmp_path / "rtl/util_pkg.vhd").write_text(pkg_content)
    (tmp_path / "rtl/adder.vhd").write_text(entity_content)

    plan = order_sources(
        str(tmp_path),
        ["rtl/adder.vhd", "rtl/util_pkg.vhd"],
        trust_manifest_order=False,
    )

    idx_pkg = plan.effective_files.index("rtl/util_pkg.vhd")
    idx_ent = plan.effective_files.index("rtl/adder.vhd")
    assert idx_pkg < idx_ent, "VHDL package must precede entity"

    assert len(plan.edges) == 1
    edge = plan.edges[0]
    assert edge.prerequisite == "rtl/util_pkg.vhd"
    assert edge.consumer == "rtl/adder.vhd"
    assert edge.kind == "vhdl_package_use"


def test_vhdl_direct_entity_instantiation_orders_provider_before_consumer(tmp_path: Path) -> None:
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/top.vhd").write_text(
        "entity top is end; architecture rtl of top is begin "
        "child: entity work.worker port map(); end;\n"
    )
    (tmp_path / "rtl/worker.vhd").write_text("entity worker is end; architecture rtl of worker is begin end;\n")
    plan = order_sources(str(tmp_path), ["rtl/top.vhd", "rtl/worker.vhd"])
    assert plan.effective_files == ("rtl/worker.vhd", "rtl/top.vhd")
    assert [(e.prerequisite, e.consumer, e.kind) for e in plan.edges] == [
        ("rtl/worker.vhd", "rtl/top.vhd", "vhdl_direct_entity")
    ]


def test_vhdl_comments_and_strings_do_not_invent_entity_edges(tmp_path: Path) -> None:
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/a.vhd").write_text(
        'entity top is end; architecture rtl of top is begin '
        'report "entity work.worker"; -- entity work.worker\n end;\n'
    )
    (tmp_path / "rtl/z.vhd").write_text("entity worker is end;\n")
    plan = order_sources(str(tmp_path), ["rtl/a.vhd", "rtl/z.vhd"])
    assert not any(edge.kind == "vhdl_direct_entity" for edge in plan.edges)


def test_no_edges_when_no_packages_present(
    tmp_path: Path,
) -> None:
    """Plain Verilog files without edges use normalized path tie order."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rtl/a.v").write_text("module a; endmodule\n")
    (tmp_path / "rtl/b.v").write_text("module b; endmodule\n")

    plan = order_sources(
        str(tmp_path),
        ["rtl/b.v", "rtl/a.v"],
        trust_manifest_order=False,
    )

    assert plan.effective_files == ("rtl/a.v", "rtl/b.v")
    assert plan.edges == ()


# ---------------------------------------------------------------------------
# Test 3 — missing include and cycle diagnostic with stable retained order
# ---------------------------------------------------------------------------


def test_missing_include_diagnostic_and_cycle_retains_input_order(
    tmp_path: Path,
) -> None:
    """Missing include paths produce diagnostics, and a cycle among
    package edges causes the planner to retain the original input order."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    # Create files where A imports pkg1, B imports pkg2, and pkg1 imports
    # pkg2 while pkg2 imports pkg1 — creating a cycle.
    pkg1_content = (
        "package pkg1;\n  import pkg2::*;\n"  # cycle: pkg1 -> pkg2
        "endpackage\n"
    )
    pkg2_content = (
        "package pkg2;\n  import pkg1::*;\n"  # cycle: pkg2 -> pkg1
        "endpackage\n"
    )
    consumer_content = (
        "import pkg1::*;\n"
        "`include \"missing_header.svh\"\n"
        "module consumer; endmodule\n"
    )
    (tmp_path / "rtl/pkg1.sv").write_text(pkg1_content)
    (tmp_path / "rtl/pkg2.sv").write_text(pkg2_content)
    (tmp_path / "rtl/consumer.sv").write_text(consumer_content)

    plan = order_sources(
        str(tmp_path),
        [
            "rtl/consumer.sv",
            "rtl/pkg1.sv",
            "rtl/pkg2.sv",
        ],
        trust_manifest_order=False,
    )

    # Cycle diagnostic present
    cycle_diags = [d for d in plan.diagnostics if d.code == "cycle_detected"]
    assert len(cycle_diags) >= 1, "cycle diagnostic must be present"

    # Missing include diagnostic present
    missing_diags = [d for d in plan.diagnostics if d.code == "missing_include"]
    assert len(missing_diags) >= 1, "missing include diagnostic must be present"
    assert "missing_header.svh" in missing_diags[0].details

    # Input order is retained (cycle → no topo sort applied)
    assert plan.effective_files == (
        "rtl/consumer.sv",
        "rtl/pkg1.sv",
        "rtl/pkg2.sv",
    ), "input order must be retained on cycle"


def test_path_escape_rejected_with_diagnostic(tmp_path: Path) -> None:
    """Paths that escape the repository root are rejected and diagnosed."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rtl/top.v").write_text("module top; endmodule\n")

    plan = order_sources(
        str(tmp_path),
        ["../outside/top.v", "rtl/top.v"],
        trust_manifest_order=False,
    )

    escape_diags = [d for d in plan.diagnostics if d.code == "path_escape"]
    assert len(escape_diags) == 1
    assert escape_diags[0].path == "../outside/top.v"
    assert "escapes" in escape_diags[0].details.lower()

    # Only the valid file survives
    assert plan.effective_files == ("rtl/top.v",)


def test_missing_source_file_diagnosed(tmp_path: Path) -> None:
    """A source file that does not exist on disk is diagnosed but the
    ordering logic still runs for the files that do exist."""
    (tmp_path / "rtl").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rtl/existing.v").write_text("module existing; endmodule\n")

    plan = order_sources(
        str(tmp_path),
        ["rtl/existing.v", "rtl/nonexistent.v"],
        trust_manifest_order=False,
    )

    missing_diags = [d for d in plan.diagnostics if d.code == "missing_source_file"]
    assert len(missing_diags) == 1
    assert missing_diags[0].path == "rtl/nonexistent.v"
    assert "not exist" in missing_diags[0].details.lower()

    # Only the existing file is in effective list
    assert plan.effective_files == ("rtl/existing.v",)


@pytest.mark.parametrize(
    ("source", "header", "include", "include_dir"),
    [
        # Pinned RV32i-Verilog: src/core/core_execution_unit/core_execution_unit.v.
        ("src/core/core_execution_unit/core_execution_unit.v", "src/defines.vh", "../../defines.vh", "src"),
        # Pinned yarvi: target/DE4/DE4.v.
        ("target/DE4/DE4.v", "rtl/yarvi.h", "../../rtl/yarvi.h", "rtl"),
    ],
)
def test_source_relative_parent_include_ignores_unselected_escape(
    tmp_path: Path, source: str, header: str, include: str, include_dir: str,
) -> None:
    (tmp_path / source).parent.mkdir(parents=True)
    (tmp_path / header).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / source).write_text(f'`include "{include}"\nmodule top; endmodule\n')
    (tmp_path / header).write_text("`define PRESENT 1\n")

    plan = order_sources(str(tmp_path), [source], include_dirs=[include_dir])

    assert plan.effective_files == (source,)
    assert plan.diagnostics == ()


def test_selected_outside_include_and_symlink_are_path_escapes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    outside = tmp_path / "outside.vh"
    outside.write_text("`define OUTSIDE 1\n")
    (root / "rtl/traversal.v").write_text('`include "../../outside.vh"\n')
    (root / "rtl/link.vh").symlink_to(outside)
    (root / "rtl/symlink.v").write_text('`include "link.vh"\n')

    plan = order_sources(str(root), ["rtl/traversal.v", "rtl/symlink.v"])

    assert [(d.code, d.path) for d in plan.diagnostics] == [
        ("path_escape", "rtl/traversal.v"),
        ("path_escape", "rtl/symlink.v"),
    ]


def test_absolute_and_missing_includes_remain_diagnosed(tmp_path: Path) -> None:
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/top.v").write_text(
        '`include "/etc/passwd"\n`include "missing.vh"\n'
    )

    plan = order_sources(str(tmp_path), ["rtl/top.v"])

    assert [d.code for d in plan.diagnostics] == ["path_escape", "missing_include"]


def test_nonexistent_outside_include_is_still_an_escape(tmp_path: Path) -> None:
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/top.v").write_text('`include "../../not-created.vh"\n')

    plan = order_sources(str(tmp_path), ["rtl/top.v"])

    assert [d.code for d in plan.diagnostics] == ["path_escape"]
