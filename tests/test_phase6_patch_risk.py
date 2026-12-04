"""Focused tests for Phase 6E conservative patch risk classifier.

Covers:
  - build-file-only → build-only
  - HDL interface changes → interface
  - HDL reset/tieoff behavior → behavior
  - include-only unknown
  - mixed/ambiguous unknown
  - malformed headers
  - forged touched-path evidence
"""

import pytest

from processor_discover.core.phase6_patch_risk import (
    PatchRiskResult,
    classify_patch_risk,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_diff(path: str, added: list[str], removed: list[str] | None = None) -> str:
    """Build a minimal unified diff for *path*.

    *added* and *removed* are raw diff content lines (without +/- prefix);
    the helper adds the diff line prefix.
    """
    removed = removed or []
    lines = [f"diff --git a/{path} b/{path}"]
    lines.append(f"--- a/{path}")
    lines.append(f"+++ b/{path}")
    lines.append(f"@@ -1,{len(removed)} +1,{len(added)} @@")
    for line in removed:
        lines.append(f"-{line}")
    for line in added:
        lines.append(f"+{line}")
    return "\n".join(lines) + "\n"


def _make_report(touched: list[str], before: dict[str, str] | None = None,
                 after: dict[str, str] | None = None, *, auto_fill: bool = True) -> dict:
    """Build a minimal trusted revalidation report.

    When *auto_fill* is True (default), missing SHA entries for touched
    paths are populated with dummy values.  Set to ``False`` when the test
    needs to verify that missing SHA entries are rejected.
    """
    if before is None:
        before = {}
    if after is None:
        after = {}
    if auto_fill:
        for p in touched:
            if p not in before:
                before[p] = "a" * 64
            if p not in after:
                after[p] = "b" * 64
    return {
        "touched_paths": touched,
        "before_sha256": before,
        "after_sha256": after,
    }


def _allowed(paths: list[str]) -> set[str]:
    return set(paths)


def _assert_result(result: PatchRiskResult, *, risk_class: str, reason_contains: str) -> None:
    """Assert key result fields."""
    assert result.risk_class == risk_class
    assert reason_contains in result.reason
    assert isinstance(result.touched_paths, tuple)


# ---------------------------------------------------------------------------
# (a) build-file-only → build-only
# ---------------------------------------------------------------------------

def test_makefile_only_build_only():
    """A Makefile-only patch is build-only."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    result = classify_patch_risk(diff, _allowed(["Makefile"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_gnumakefile_only_build_only():
    """A GNUmakefile-only patch is build-only."""
    diff = _make_diff("GNUmakefile", ["NEW_RULE:"])
    report = _make_report(["GNUmakefile"])
    result = classify_patch_risk(diff, _allowed(["GNUmakefile"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_mk_file_under_build_dir_build_only():
    """A *.mk file under build/ is build-only."""
    diff = _make_diff("build/rules.mk", ["NEW_TARGET:"])
    report = _make_report(["build/rules.mk"])
    result = classify_patch_risk(diff, _allowed(["build/rules.mk"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_flist_file_under_tool_dir_build_only():
    """A *.flist file under tool/ is build-only."""
    diff = _make_diff("tool/sources.flist", ["rtl/top.sv"])
    report = _make_report(["tool/sources.flist"])
    result = classify_patch_risk(diff, _allowed(["tool/sources.flist"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_core_file_under_build_dir_build_only():
    """A *.core file under build/ is build-only."""
    diff = _make_diff("build/ip.core", ["NEW_IP:"])
    report = _make_report(["build/ip.core"])
    result = classify_patch_risk(diff, _allowed(["build/ip.core"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_yml_under_build_dir_build_only():
    """A *.yml file under build/ is build-only."""
    diff = _make_diff("build/config.yml", ["new_key: value"])
    report = _make_report(["build/config.yml"])
    result = classify_patch_risk(diff, _allowed(["build/config.yml"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_yaml_under_tool_dir_build_only():
    """A *.yaml file under tool/ is build-only."""
    diff = _make_diff("tool/toolchain.yaml", ["new_setting: true"])
    report = _make_report(["tool/toolchain.yaml"])
    result = classify_patch_risk(diff, _allowed(["tool/toolchain.yaml"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_multiple_build_files_build_only():
    """Multiple build metadata files → build-only."""
    diff = (
        _make_diff("Makefile", ["NEW_RULE:"])
        + _make_diff("build/rules.mk", ["ANOTHER_RULE:"])
    )
    report = _make_report(["Makefile", "build/rules.mk"])
    result = classify_patch_risk(diff, _allowed(["Makefile", "build/rules.mk"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_f_file_under_build_dir_build_only():
    """A *.f file under build/ is build-only."""
    diff = _make_diff("build/sources.f", ["rtl/top.sv"])
    report = _make_report(["build/sources.f"])
    result = classify_patch_risk(diff, _allowed(["build/sources.f"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


# ---------------------------------------------------------------------------
# (b) HDL interface changes → interface
# ---------------------------------------------------------------------------

def test_module_declaration_change_interface():
    """A module declaration change is interface."""
    diff = _make_diff("rtl/top.sv", ["module top", "  input  clk", "  output data"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_entity_declaration_change_interface():
    """An entity declaration change is interface."""
    diff = _make_diff("rtl/top.vhd", ["entity top is", "  port (", "    clk: in std_logic"])
    report = _make_report(["rtl/top.vhd"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.vhd"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_port_direction_change_interface():
    """A port direction change (input/output/inout) is interface."""
    diff = _make_diff("rtl/top.sv", ["  input  [7:0] data_in", "  output [7:0] data_out"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_generic_change_interface():
    """A generic declaration change is interface."""
    diff = _make_diff("rtl/top.vhd", ["  generic (", "    WIDTH: integer := 8"])
    report = _make_report(["rtl/top.vhd"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.vhd"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_parameter_change_interface():
    """A parameter declaration change is interface."""
    diff = _make_diff("rtl/top.sv", ["  parameter int WIDTH = 8", "  parameter real DELAY = 0.0"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_interface_declaration_change():
    """An interface declaration change is interface."""
    diff = _make_diff("rtl/axi_if.sv", ["interface axi_if", "  logic [31:0] addr"])
    report = _make_report(["rtl/axi_if.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/axi_if.sv"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


# ---------------------------------------------------------------------------
# (c) HDL reset / tieoff behavior → behavior
# ---------------------------------------------------------------------------

def test_reset_change_behavior():
    """A reset signal change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  if (rst_n === 1'b0) begin", "    q <= 0", "  end"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_tieoff_change_behavior():
    """A tie-off change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  assign unused_port = 1'b0"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_assign_change_behavior():
    """An assignment change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  q <= d"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_always_block_change_behavior():
    """An always block change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  always_ff @(posedge clk) begin", "    q <= d", "  end"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_generate_block_change_behavior():
    """A generate block change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  genvar i", "  for (i = 0; i < 8; i++) begin"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_logic_operator_change_behavior():
    """A logic operator change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  assign out = a & b"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


# ---------------------------------------------------------------------------
# (d) include-only → unknown
# ---------------------------------------------------------------------------

def test_include_directive_unknown():
    """Include directive changes in HDL source are unknown."""
    diff = _make_diff("rtl/top.sv", ['`include "defs.svh"', "`define VALUE 1'b1"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    assert result.risk_class == "unknown"


def test_include_only_unknown():
    """An include directive change alone is unknown."""
    diff = _make_diff("rtl/defs.svh", ["`define WIDTH 32"])
    report = _make_report(["rtl/defs.svh"])
    result = classify_patch_risk(diff, _allowed(["rtl/defs.svh"]), report)
    assert result.risk_class == "unknown"


# ---------------------------------------------------------------------------
# (e) mixed / ambiguous → unknown
# ---------------------------------------------------------------------------

def test_mixed_interface_and_behavior_unknown():
    """A patch mixing interface and behavior is unknown."""
    diff = _make_diff(
        "rtl/top.sv",
        ["module top", "  input  clk", "  always_ff @(posedge clk) begin", "    q <= d", "  end"],
    )
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    assert result.risk_class == "unknown"


def test_hdl_and_build_mixed_unknown():
    """A patch mixing HDL and build metadata is unknown."""
    diff = (
        _make_diff("rtl/top.sv", ["module top"])
        + _make_diff("Makefile", ["NEW_RULE:"])
    )
    report = _make_report(["rtl/top.sv", "Makefile"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv", "Makefile"]), report)
    assert result.risk_class == "unknown"


def test_script_path_unknown():
    """A script path change is unknown."""
    diff = _make_diff("scripts/build.py", ["import subprocess"])
    report = _make_report(["scripts/build.py"])
    result = classify_patch_risk(diff, _allowed(["scripts/build.py"]), report)
    assert result.risk_class == "unknown"


def test_unsupported_extension_unknown():
    """An unsupported extension is unknown."""
    diff = _make_diff("build/output.bin", ["binary data"])
    report = _make_report(["build/output.bin"])
    result = classify_patch_risk(diff, _allowed(["build/output.bin"]), report)
    assert result.risk_class == "unknown"


def test_documentation_only_unknown():
    """Documentation-only changes are not build-only → unknown."""
    diff = _make_diff("docs/README.md", ["## New Section"])
    report = _make_report(["docs/README.md"])
    result = classify_patch_risk(diff, _allowed(["docs/README.md"]), report)
    assert result.risk_class == "unknown"


def test_yaml_outside_build_tool_unknown():
    """A *.yml file outside build/ or tool/ is unknown."""
    diff = _make_diff("config.yml", ["new_key: value"])
    report = _make_report(["config.yml"])
    result = classify_patch_risk(diff, _allowed(["config.yml"]), report)
    assert result.risk_class == "unknown"


def test_hdl_no_patterns_unknown():
    """HDL file with no recognizable patterns is unknown."""
    diff = _make_diff("rtl/top.sv", ["  // just a comment"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    assert result.risk_class == "unknown"


# ---------------------------------------------------------------------------
# (f) malformed headers / evidence
# ---------------------------------------------------------------------------

def test_malformed_diff_header():
    """A malformed diff header raises ValueError."""
    diff = "diff --git a/x c/x\n--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+x\n"
    report = _make_report(["x"])
    with pytest.raises(ValueError, match="unsupported diff header"):
        classify_patch_risk(diff, _allowed(["x"]), report)


def test_null_bytes_in_diff():
    """A diff with null bytes raises ValueError."""
    diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+\x00"
    report = _make_report(["x"])
    with pytest.raises(ValueError, match="null bytes"):
        classify_patch_risk(diff, _allowed(["x"]), report)


def test_diff_exceeds_byte_cap():
    """A diff exceeding the byte cap raises ValueError."""
    large_body = "x" * 300_000
    diff = _make_diff("x", [large_body])
    report = _make_report(["x"])
    with pytest.raises(ValueError, match="exceeds maximum"):
        classify_patch_risk(diff, _allowed(["x"]), report)


def test_allowed_paths_not_a_set():
    """allowed_paths that is not a set raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    with pytest.raises(ValueError, match="allowed_paths must be a set"):
        classify_patch_risk(diff, ["Makefile"], report)  # type: ignore[arg-type]


def test_allowed_paths_empty():
    """Empty allowed_paths raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    with pytest.raises(ValueError, match="non-empty"):
        classify_patch_risk(diff, set(), report)


def test_trusted_report_not_mapping():
    """A non-mapping trusted_report raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    with pytest.raises(ValueError, match="trusted_report must be a mapping"):
        classify_patch_risk(diff, _allowed(["Makefile"]), "not a mapping")  # type: ignore[arg-type]


def test_report_missing_touched_paths():
    """A report without touched_paths raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"before_sha256": {}, "after_sha256": {}}
    with pytest.raises(ValueError, match="touched_paths"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_report_missing_before_sha256():
    """A report without before_sha256 raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"touched_paths": ["Makefile"], "after_sha256": {}}
    with pytest.raises(ValueError, match="before_sha256"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_report_missing_after_sha256():
    """A report without after_sha256 raises ValueError."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"touched_paths": ["Makefile"], "before_sha256": {}}
    with pytest.raises(ValueError, match="after_sha256"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


# ---------------------------------------------------------------------------
# (g) forged touched-path evidence
# ---------------------------------------------------------------------------

def test_forged_extra_path_in_diff():
    """Diff has a path not in report → ValueError."""
    diff = _make_diff("rtl/top.sv", ["module top"])
    report = _make_report(["rtl/other.sv"])  # different path
    with pytest.raises(ValueError, match="touched-path mismatch"):
        classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)


def test_forged_extra_path_in_report():
    """Report has a path not in diff → ValueError."""
    diff = _make_diff("rtl/top.sv", ["module top"])
    report = _make_report(["rtl/top.sv", "rtl/extra.sv"])
    with pytest.raises(ValueError, match="touched-path mismatch"):
        classify_patch_risk(diff, _allowed(["rtl/top.sv", "rtl/extra.sv"]), report)


def test_missing_before_sha256_for_path():
    """A diff path missing from before_sha256 → ValueError."""
    diff = _make_diff("rtl/top.sv", ["module top"])
    report = _make_report(["rtl/top.sv"], before={}, after={"rtl/top.sv": "b" * 64}, auto_fill=False)
    with pytest.raises(ValueError, match="before_sha256"):
        classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)


def test_missing_after_sha256_for_path():
    """A diff path missing from after_sha256 → ValueError."""
    diff = _make_diff("rtl/top.sv", ["module top"])
    report = _make_report(["rtl/top.sv"], before={"rtl/top.sv": "a" * 64}, after={}, auto_fill=False)
    with pytest.raises(ValueError, match="after_sha256"):
        classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)


def test_out_of_scope_path():
    """A diff path not in allowed_paths → ValueError."""
    diff = _make_diff("rtl/top.sv", ["module top"])
    report = _make_report(["rtl/top.sv"])
    with pytest.raises(ValueError, match="out-of-scope"):
        classify_patch_risk(diff, _allowed(["rtl/other.sv"]), report)


# ---------------------------------------------------------------------------
# (h) result immutability
# ---------------------------------------------------------------------------

def test_result_is_immutable():
    """PatchRiskResult is frozen (immutable)."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    result = classify_patch_risk(diff, _allowed(["Makefile"]), report)
    with pytest.raises(Exception):
        result.risk_class = "unknown"


def test_result_touched_paths_is_tuple():
    """touched_paths is a tuple."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    result = classify_patch_risk(diff, _allowed(["Makefile"]), report)
    assert isinstance(result.touched_paths, tuple)


# ---------------------------------------------------------------------------
# (i) diff path count cap
# ---------------------------------------------------------------------------

def test_diff_path_count_cap():
    """Diff exceeding _MAX_CHANGED_FILES raises ValueError."""
    max_files = 32
    paths = [f"file{i}.mk" for i in range(max_files + 1)]
    diff_parts = [f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -0,0 +1 @@\n+line" for p in paths]
    diff = "\n".join(diff_parts)
    report = _make_report(paths)
    with pytest.raises(ValueError, match="cap exceeded"):
        classify_patch_risk(diff, set(paths), report)


# ---------------------------------------------------------------------------
# (j) valid diff structure tests
# ---------------------------------------------------------------------------

def test_valid_diff_structure():
    """A valid diff with correct structure parses correctly."""
    diff = (
        "diff --git a/Makefile b/Makefile\n"
        "new file mode 100644\n"
        "index 0000000..1234567\n"
        "--- /dev/null\n"
        "+++ b/Makefile\n"
        "@@ -0,0 +1 @@\n"
        "+NEW_RULE:\n"
    )
    report = _make_report(["Makefile"])
    result = classify_patch_risk(diff, _allowed(["Makefile"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_new_file_mode_diff():
    """A new file mode diff is handled correctly."""
    diff = (
        "diff --git a/build/new.mk b/build/new.mk\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/build/new.mk\n"
        "@@ -0,0 +1 @@\n"
        "+NEW_TARGET:\n"
    )
    report = _make_report(["build/new.mk"])
    result = classify_patch_risk(diff, _allowed(["build/new.mk"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_deleted_file_mode_diff():
    """A deleted file mode diff is handled correctly."""
    diff = (
        "diff --git a/build/old.mk b/build/old.mk\n"
        "deleted file mode 100644\n"
        "--- a/build/old.mk\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-OLD_TARGET:\n"
    )
    report = _make_report(["build/old.mk"])
    result = classify_patch_risk(diff, _allowed(["build/old.mk"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_no_newline_at_end_of_file_marker():
    """A diff with '\\ No newline at end of file' marker is handled."""
    diff = (
        "diff --git a/Makefile b/Makefile\n"
        "--- a/Makefile\n"
        "+++ b/Makefile\n"
        "@@ -0,0 +1 @@\n"
        "+NEW_RULE:\n"
        "\\ No newline at end of file\n"
    )
    report = _make_report(["Makefile"])
    result = classify_patch_risk(diff, _allowed(["Makefile"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_rename_detected():
    """A rename in diff raises ValueError."""
    diff = "diff --git a/old.sv b/new.sv\n--- a/old.sv\n+++ b/new.sv\n@@ -0,0 +1 @@\n+module\n"
    report = _make_report(["old.sv"])
    with pytest.raises(ValueError, match="rename"):
        classify_patch_risk(diff, _allowed(["old.sv"]), report)


def test_duplicate_path_in_diff():
    """A duplicate path in diff raises ValueError."""
    diff = (
        "diff --git a/Makefile b/Makefile\n--- a/Makefile\n+++ b/Makefile\n@@ -0,0 +1 @@\n+line\n"
        "diff --git a/Makefile b/Makefile\n--- a/Makefile\n+++ b/Makefile\n@@ -0,0 +1 @@\n+line2\n"
    )
    report = _make_report(["Makefile"])
    with pytest.raises(ValueError, match="duplicate"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_empty_diff_raises():
    """An empty diff raises ValueError."""
    report = _make_report([])
    with pytest.raises(ValueError, match="no file paths"):
        classify_patch_risk("", _allowed(["x"]), report)


def test_malformed_diff_hunk():
    """A malformed diff hunk raises ValueError."""
    diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1 @@\nrandom garbage\n"
    report = _make_report(["x"])
    with pytest.raises(ValueError, match="malformed"):
        classify_patch_risk(diff, _allowed(["x"]), report)


# ---------------------------------------------------------------------------
# (k) edge cases
# ---------------------------------------------------------------------------

def test_makefile_not_under_build_dir():
    """A Makefile in any directory is build-only."""
    diff = _make_diff("subdir/Makefile", ["NEW_RULE:"])
    report = _make_report(["subdir/Makefile"])
    result = classify_patch_risk(diff, _allowed(["subdir/Makefile"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_yml_in_wrong_directory_unknown():
    """A *.yml file not under build/ or tool/ is unknown."""
    diff = _make_diff("src/config.yml", ["new_key: value"])
    report = _make_report(["src/config.yml"])
    result = classify_patch_risk(diff, _allowed(["src/config.yml"]), report)
    assert result.risk_class == "unknown"


def test_vhd_file_interface():
    """A VHDL file with entity/port changes is interface."""
    diff = _make_diff("rtl/top.vhd", ["entity top is", "  port (", "    clk: in std_logic"])
    report = _make_report(["rtl/top.vhd"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.vhd"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_vhdl_file_behavior():
    """A VHDL file with process/assignment changes is behavior."""
    diff = _make_diff("rtl/top.vhd", ["process(clk)", "  if rising_edge(clk) then", "    q <= d"])
    report = _make_report(["rtl/top.vhd"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.vhd"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_svh_include_unknown():
    """An SVH include directive change is unknown."""
    diff = _make_diff("rtl/params.svh", ["`define WIDTH 32", "`define DEPTH 1024"])
    report = _make_report(["rtl/params.svh"])
    result = classify_patch_risk(diff, _allowed(["rtl/params.svh"]), report)
    assert result.risk_class == "unknown"


def test_tieoff_with_underscore_behavior():
    """A tie_off change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  assign unused = tie_off"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_rst_n_reset_behavior():
    """A rst_n reset change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  if (!rst_n) begin", "    q <= 0", "  end"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_tie_high_behavior():
    """A tie_high change is behavior."""
    diff = _make_diff("rtl/top.sv", ["  assign unused = 1'b1"])
    report = _make_report(["rtl/top.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_core_file_build_only():
    """A *.core file under build/ is build-only."""
    diff = _make_diff("build/ip.core", ["NEW_IP:"])
    report = _make_report(["build/ip.core"])
    result = classify_patch_risk(diff, _allowed(["build/ip.core"]), report)
    _assert_result(result, risk_class="build-only", reason_contains="build metadata")


def test_multiple_hdl_files_interface():
    """Multiple HDL files with interface changes → interface."""
    diff = (
        _make_diff("rtl/top.sv", ["module top", "  input clk"])
        + _make_diff("rtl/sub.sv", ["module sub", "  input data"])
    )
    report = _make_report(["rtl/top.sv", "rtl/sub.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv", "rtl/sub.sv"]), report)
    _assert_result(result, risk_class="interface", reason_contains="interface")


def test_multiple_hdl_files_behavior():
    """Multiple HDL files with behavior changes → behavior."""
    diff = (
        _make_diff("rtl/top.sv", ["  always_ff @(posedge clk) begin", "    q <= d"])
        + _make_diff("rtl/sub.sv", ["  assign out = a & b"])
    )
    report = _make_report(["rtl/top.sv", "rtl/sub.sv"])
    result = classify_patch_risk(diff, _allowed(["rtl/top.sv", "rtl/sub.sv"]), report)
    _assert_result(result, risk_class="behavior", reason_contains="behavior")


def test_tcl_script_unknown():
    """A Tcl script change is unknown."""
    diff = _make_diff("scripts/config.tcl", ["set_property SEVERITY Warning"])
    report = _make_report(["scripts/config.tcl"])
    result = classify_patch_risk(diff, _allowed(["scripts/config.tcl"]), report)
    assert result.risk_class == "unknown"


def test_hex_file_unknown():
    """A hex file change is unknown."""
    diff = _make_diff("build/data.hex", ["00000000"])
    report = _make_report(["build/data.hex"])
    result = classify_patch_risk(diff, _allowed(["build/data.hex"]), report)
    assert result.risk_class == "unknown"


# ---------------------------------------------------------------------------
# (l) Publication-boundary trust checks (High review regressions)
# ---------------------------------------------------------------------------

def test_empty_before_sha256_rejected():
    """Empty before_sha256 map for a touched path is rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"touched_paths": ["Makefile"], "before_sha256": {}, "after_sha256": {"Makefile": "b" * 64}}
    with pytest.raises(ValueError, match="before_sha256 key mismatch"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_empty_after_sha256_rejected():
    """Empty after_sha256 map for a touched path is rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"touched_paths": ["Makefile"], "before_sha256": {"Makefile": "a" * 64}, "after_sha256": {}}
    with pytest.raises(ValueError, match="after_sha256 key mismatch"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_no_hunk_no_changed_lines_rejected():
    """A diff with only headers and no @@ hunk or changed lines is rejected."""
    diff = "diff --git a/Makefile b/Makefile\n--- a/Makefile\n+++ b/Makefile\n"
    report = _make_report(["Makefile"])
    with pytest.raises(ValueError, match="no @@ hunk or changed lines"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_changed_lines_without_hunk_rejected():
    diff = "diff --git a/Makefile b/Makefile\n--- a/Makefile\n+++ b/Makefile\n-old\n+new\n"
    with pytest.raises(ValueError, match="diff metadata"):
        classify_patch_risk(diff, {"Makefile"}, _make_report(["Makefile"]))


def test_malformed_hunk_header_rejected():
    diff = "diff --git a/Makefile b/Makefile\n--- a/Makefile\n+++ b/Makefile\n@@ nonsense @@\n-old\n+new\n"
    with pytest.raises(ValueError, match="hunk header"):
        classify_patch_risk(diff, {"Makefile"}, _make_report(["Makefile"]))


def test_path_traversal_rejected():
    """Path with dotdot component is rejected."""
    diff = _make_diff("../../Makefile", ["NEW_RULE:"])
    report = _make_report(["../../Makefile"])
    with pytest.raises(ValueError, match="dotdot"):
        classify_patch_risk(diff, _allowed(["../../Makefile"]), report)


def test_absolute_path_rejected():
    """Absolute path is rejected."""
    diff = _make_diff("/etc/Makefile", ["NEW_RULE:"])
    report = _make_report(["/etc/Makefile"])
    with pytest.raises(ValueError, match="not absolute"):
        classify_patch_risk(diff, _allowed(["/etc/Makefile"]), report)


def test_backslash_in_path_rejected():
    """Backslash in path is rejected."""
    diff = _make_diff("build\\Makefile", ["NEW_RULE:"])
    report = _make_report(["build\\Makefile"])
    with pytest.raises(ValueError, match="backslash"):
        classify_patch_risk(diff, _allowed(["build\\Makefile"]), report)


def test_dot_component_rejected():
    """Path with dot component is rejected."""
    diff = _make_diff("build/./Makefile", ["NEW_RULE:"])
    report = _make_report(["build/./Makefile"])
    with pytest.raises(ValueError, match="dot component"):
        classify_patch_risk(diff, _allowed(["build/./Makefile"]), report)


def test_git_metadata_path_rejected():
    """Path containing .git metadata is rejected."""
    diff = _make_diff(".git/config", ["NEW_RULE:"])
    report = _make_report([".git/config"])
    with pytest.raises(ValueError, match="\\.git"):
        classify_patch_risk(diff, _allowed([".git/config"]), report)


def test_uppercase_sha256_rejected():
    """Uppercase SHA-256 digest is rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    report["before_sha256"]["Makefile"] = "A" * 64
    with pytest.raises(ValueError, match="not a lowercase"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_short_sha256_rejected():
    """SHA-256 digest that is not 64 hex chars is rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    report["before_sha256"]["Makefile"] = "abc"
    with pytest.raises(ValueError, match="not a lowercase"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_duplicate_touched_path_rejected():
    """Duplicate entries in touched_paths are rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = {"touched_paths": ["Makefile", "Makefile"], "before_sha256": {"Makefile": "a" * 64}, "after_sha256": {"Makefile": "b" * 64}}
    with pytest.raises(ValueError, match="duplicate touched paths"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_identical_digests_rejected():
    """Identical before/after digests for a path are rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    report["after_sha256"]["Makefile"] = report["before_sha256"]["Makefile"]
    with pytest.raises(ValueError, match="identical"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)


def test_non_string_sha_value_rejected():
    """Non-string value in SHA map is rejected."""
    diff = _make_diff("Makefile", ["NEW_RULE:"])
    report = _make_report(["Makefile"])
    report["before_sha256"]["Makefile"] = 123
    with pytest.raises(ValueError, match="not a string"):
        classify_patch_risk(diff, _allowed(["Makefile"]), report)
