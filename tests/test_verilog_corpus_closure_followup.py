"""Observed source/compile recovery cases from the native Verilog corpus."""

from pathlib import Path

from processor_discover.core.api import RunContext
from processor_discover.runners.verilator_runner import (
    _detect_language_for_files,
    _find_global_typedef_source,
    _selected_sources_have_literal_delay,
    _source_parameter_macro_default,
    compile_incremental,
)


def _put(root: Path, name: str, source: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def _lint(root: Path, top_file: str, *, includes=(), flags=None, iterations=7):
    context = RunContext(repo_root=root, include_dirs=[root / p for p in includes])
    selected_flags = list(flags if flags is not None else ["-Wno-fatal"])
    rc, log, files, _dirs, cmd = compile_incremental(
        str(root), "top", top_file, {}, extra_flags=selected_flags,
        max_iterations=iterations, timeout=15, context=context,
    )
    return rc, log, files, cmd, selected_flags


def test_undefined_macro_recovers_literal_same_name_top_parameter(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "module top #(parameter WIDTH = 8)(output [WIDTH-1:0] y); "
         "assign y = `WIDTH; endmodule\n")
    rc, _log, files, cmd, flags = _lint(tmp_path, "rtl/top.v")
    assert rc == 0
    assert files == ["rtl/top.v"]
    assert "-DWIDTH=8" in cmd and "-DWIDTH=8" in flags


def test_macro_default_requires_unambiguous_literal_top_declaration(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "module other #(parameter WIDTH = 8)(); endmodule\n"
         "module top #(parameter WIDTH = UNKNOWN)(); endmodule\n")
    assert _source_parameter_macro_default(str(tmp_path), "rtl/top.v", "top", "WIDTH") is None
    assert _source_parameter_macro_default(str(tmp_path), "rtl/top.v", "other", "WIDTH") == "8"


def test_literal_delay_selects_timing_and_is_saved_in_candidate_flags(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "module top(input clk, output reg q); "
         "always @(posedge clk) q <= #1 1'b1; endmodule\n")
    rc, _log, _files, cmd, flags = _lint(tmp_path, "rtl/top.v")
    assert rc == 0
    assert "--timing" in cmd and "--no-timing" not in cmd
    assert "--timing" in flags


def test_comments_strings_and_parameter_overrides_do_not_select_timing(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", 'module top; // #20\n'
         'initial $display("#30"); child #(.WIDTH(8)) c(); endmodule\n')
    assert not _selected_sources_have_literal_delay(str(tmp_path), ["rtl/top.v"])


def test_selected_variant_include_directory_precedes_sibling(tmp_path: Path) -> None:
    _put(tmp_path, "pipeline/dep.v", "module wrong( ; endmodule\n")
    _put(tmp_path, "single/dep.v", "module dep; endmodule\n")
    _put(tmp_path, "single/top.v", '`include "dep.v"\nmodule top; dep u(); endmodule\n')

    rc, _log, _files, cmd, _flags = _lint(
        tmp_path, "single/top.v", includes=("pipeline", "single"),
    )
    assert rc == 0
    assert cmd.index("-Isingle") < cmd.index("-Ipipeline")


def test_missing_define_uses_positional_local_hdl_header(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/cpu_cfig.h", "`define WIDTH 8\n")
    _put(tmp_path, "rtl/top.v", "module top(output [`WIDTH-1:0] y); assign y=0; endmodule\n")

    rc, _log, files, cmd, _flags = _lint(tmp_path, "rtl/top.v")
    assert rc == 0
    assert files.index("rtl/cpu_cfig.h") < files.index("rtl/top.v")
    assert cmd.index("rtl/cpu_cfig.h") < cmd.index("rtl/top.v")


def test_local_config_precedes_nearest_conditional_macro_provider(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/cpu/cpu_cfig.h", "`define MODE_A\n")
    _put(tmp_path, "rtl/defs/width.h", "`ifdef MODE_A\n`define WIDTH 8\n`endif\n")
    _put(tmp_path, "tests/width.vh", "`define WIDTH 4\nmodule broken( ;\n")
    _put(tmp_path, "rtl/cpu/top.v", "module top(output [`WIDTH-1:0] y); assign y=0; endmodule\n")

    rc, _log, files, _cmd, _flags = _lint(tmp_path, "rtl/cpu/top.v")
    assert rc == 0
    assert files[:2] == ["rtl/cpu/cpu_cfig.h", "rtl/defs/width.h"]
    assert "tests/width.vh" not in files


def test_unqualified_typedef_comes_from_selected_source_tree(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/types.sv", "typedef struct packed { logic a; } item_t;\n")
    _put(tmp_path, "tb/types_pkg.sv", "package types_pkg; typedef struct packed { logic a; } item_t; endpackage\n")
    _put(tmp_path, "rtl/top.sv", "module top(input item_t x, output logic y); assign y=x.a; endmodule\n")

    rc, _log, files, _cmd, _flags = _lint(tmp_path, "rtl/top.sv")
    assert rc == 0
    assert files.index("rtl/types.sv") < files.index("rtl/top.sv")
    assert "tb/types_pkg.sv" not in files


def test_global_typedef_probe_does_not_read_linked_external_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _put(repo, "rtl/top.sv", "module top(input item_t x); endmodule\n")
    external = tmp_path / "external"
    _put(external, "types.sv", "typedef struct packed { logic a; } item_t;\n")
    (repo / "rtl" / "linked").symlink_to(external, target_is_directory=True)
    assert _find_global_typedef_source(str(repo), "item_t", "rtl/top.sv") is None


def test_comment_only_systemverilog_tokens_do_not_upgrade_verilog(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "// logic is a word in documentation\nmodule top; endmodule\n")
    _put(tmp_path, "rtl/dep.v", 'reg [7:0] bit; // "interface"\n')
    assert _detect_language_for_files(str(tmp_path), ["rtl/top.v"], {}) == "1364-2005"


def test_systemverilog_constructs_in_v_files_select_systemverilog(tmp_path: Path) -> None:
    examples = (
        'module top; initial $fatal("invalid parameter"); endmodule\n',
        'module top; integer i; initial for (i=0; i<32; i++) $display(i); endmodule\n',
        "module top; wire [4:0] x = 5'(7); endmodule\n",
    )
    for source in examples:
        _put(tmp_path, "rtl/top.v", source)
        assert _detect_language_for_files(str(tmp_path), ["rtl/top.v"], {}) == "1800-2023"


def test_comment_only_new_sv_constructs_do_not_upgrade_verilog(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "// $fatal(1); for(i=0;i<1;i++) 5'(1)\nmodule top; endmodule\n")
    assert _detect_language_for_files(str(tmp_path), ["rtl/top.v"], {}) == "1364-2005"


def test_sole_assignin_retry_records_waiver_and_preserves_other_errors(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.sv", "module top(input logic x, output logic y); assign x=1'b0; assign y=x; endmodule\n")
    rc, _log, _files, cmd, flags = _lint(tmp_path, "rtl/top.sv")
    assert rc == 0
    assert "-Wno-ASSIGNIN" in cmd and "-Wno-ASSIGNIN" in flags

    _put(tmp_path, "rtl/top.sv", "module top(input logic x); assign x=1'b0; bad syntax here; endmodule\n")
    rc, _log, _files, cmd, flags = _lint(tmp_path, "rtl/top.sv", iterations=2)
    assert rc != 0
    assert "-Wno-ASSIGNIN" not in cmd and "-Wno-ASSIGNIN" not in flags


def test_contassreg_diagnostic_retries_same_sources_in_systemverilog(tmp_path: Path) -> None:
    _put(tmp_path, "rtl/top.v", "module top(output wire y); reg x; assign x=1'b1; assign y=x; endmodule\n")
    rc, _log, files, cmd, _flags = _lint(tmp_path, "rtl/top.v")
    assert rc == 0
    assert files == ["rtl/top.v"]
    assert cmd[cmd.index("--language") + 1] == "1800-2023"
    assert "--sv" in cmd

    _put(tmp_path, "rtl/top.v", "module top(output wire y); reg x; assign x=1'b1; missing syntax here; endmodule\n")
    rc, _log, _files, cmd, _flags = _lint(tmp_path, "rtl/top.v")
    assert rc != 0
    assert cmd[cmd.index("--language") + 1] == "1364-2005"


def test_deep_source_backed_package_chain_extends_only_with_deadline(tmp_path: Path) -> None:
    for index in range(9):
        body = (f"package p{index}; import p{index + 1}::*; "
                f"typedef p{index + 1}::T T; endpackage\n" if index < 8
                else "package p8; typedef logic [3:0] T; endpackage\n")
        # Package names deliberately differ from filenames so Verilator
        # cannot load the next declaration without Discover adding it.
        _put(tmp_path, f"file{index}.sv", body)
    _put(tmp_path, "top.sv", "module top(input p0::T x); endmodule\n")

    bounded = RunContext(repo_root=tmp_path, run_timeout=10)
    rc, _log, files, _dirs, _cmd = compile_incremental(
        str(tmp_path), "top", "top.sv", {}, max_iterations=7,
        timeout=10, context=bounded,
    )
    assert rc != 0 and len(files) == 8

    extended = RunContext(repo_root=tmp_path, run_timeout=10)
    extended.start_deadline()
    rc, _log, files, _dirs, _cmd = compile_incremental(
        str(tmp_path), "top", "top.sv", {}, max_iterations=7,
        timeout=10, context=extended,
    )
    assert rc == 0 and len(files) == 10


def test_autoloaded_module_with_unit_import_becomes_ordered_source(tmp_path: Path) -> None:
    _put(tmp_path, "pkg.sv", "package pkg; localparam int WIDTH=4; endpackage\n")
    _put(tmp_path, "dep.sv", "import pkg::*; module dep #(parameter int N=WIDTH) (); endmodule\n")
    _put(tmp_path, "top.v", "module top; dep u(); endmodule\n")
    rc, _log, files, cmd, _flags = _lint(tmp_path, "top.v", includes=(".",))
    assert rc == 0
    assert files.index("pkg.sv") < files.index("dep.sv")
    assert "dep.sv" in cmd

    # A syntax error in a different autoloaded module is not an import-order
    # reason to add that module as a compilation unit.
    _put(tmp_path, "dep.sv", "module dep( ; endmodule\n")
    rc, _log, files, _cmd, _flags = _lint(tmp_path, "top.v", includes=(".",))
    assert rc != 0 and "dep.sv" not in files
