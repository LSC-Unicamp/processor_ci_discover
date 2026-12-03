"""Phase 7B — FuseSoC/CAPI 2 target and stage source proposal tests.

Tests cover the pure static adapter: target enumeration, fileset closure,
VHDL library metadata, language/stage classification, unsupported feature
detection, and path safety.  No execution of build tools occurs.
"""

from pathlib import Path

import pytest

from processor_discover.core.phase7_fusesoc_targets import (
    Phase7FuseSoCResult,
    TargetProposal,
    FileEntry,
    classify_target_status,
    extract_vhdl_libraries,
    list_fusesoc_targets,
    propose_fusesoc_targets,
    _MissingTarget,
    _Unsupported,
    _Unsafe,
)


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

_MINIMAL_CORE = """CAPI=2:
name: local:demo:cpu:1.0
filesets:
  common:
    file_type: systemVerilogSource
    files: [rtl/common.sv]
targets:
  default:
    filesets: [common]
"""

_MULTI_TARGET_CORE = """CAPI=2:
name: local:demo:cpu:1.0
filesets:
  common:
    file_type: systemVerilogSource
    files: [rtl/common.sv]
  sim:
    file_type: systemVerilogSource
    files: [rtl/sim.sv]
  synth:
    file_type: verilogSource
    files: [rtl/alu.v, rtl/ctrl.v]
targets:
  sim:
    filesets: [common, sim]
  synth:
    filesets: [common, synth]
"""

_VERILOG_ONLY_CORE = """CAPI=2:
name: local:verilog:cpu:1.0
filesets:
  rtl:
    file_type: verilogSource
    files: [rtl/alu.v, rtl/ctrl.v]
targets:
  default:
    filesets: [rtl]
"""

_VHDL_CORE = """CAPI=2:
name: local:vhd:cpu:1.0
filesets:
  rtl:
    file_type: vhdlSource
    files:
      - rtl/top.vhd
      - rtl/alu.vhd: {vhdl_library: mylib}
targets:
  default:
    filesets: [rtl]
"""

_MIXED_CORE = """CAPI=2:
name: local:mixed:cpu:1.0
filesets:
  rtl:
    file_type: vhdlSource
    files:
      - rtl/top.vhd
      - rtl/alu.sv: {file_type: systemVerilogSource}
targets:
  default:
    filesets: [rtl]
"""

_PROVIDER_CORE = """CAPI=2:
name: local:prov:cpu:1.0
provider: verilator
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""

_GENERATE_CORE = """CAPI=2:
name: local:gen:cpu:1.0
generate:
  - target: default
    tools: [verilator]
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""

_PARAMS_CORE = """CAPI=2:
name: local:param:cpu:1.0
parameters:
  - id: width
    datatype: int
    default: 32
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""

_INCLUDES_DEFINES_CORE = """CAPI=2:
name: local:incdef:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    include_dirs: [include, rtl/inc]
    define: [SIM=1, DEBUG]
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""

_FILESET_DEP_CORE = """CAPI=2:
name: local:dep:cpu:1.0
filesets:
  base:
    file_type: systemVerilogSource
    files: [rtl/base.sv]
  ext:
    depend: [base]
    file_type: systemVerilogSource
    files: [rtl/ext.sv]
targets:
  default:
    filesets: [base, ext]
"""

_CORE_LEVEL_GENERATE = """CAPI=2:
name: local:cg:cpu:1.0
generate:
  - tools: [verilator]
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""

_EMPTY_TARGETS_CORE = """CAPI=2:
name: local:empty:cpu:1.0
filesets: {}
targets: {}
"""


def _write_core(tmp_path: Path, name: str, content: str) -> Path:
    """Write a CAPI 2 manifest and return the repo root."""
    root = tmp_path / "repo"
    root.mkdir()
    # Create source files so path validation passes
    (root / "rtl").mkdir(exist_ok=True)
    (root / "rtl" / "inc").mkdir(exist_ok=True)
    (root / "include").mkdir(exist_ok=True)
    (root / "rtl").joinpath("common.sv").write_text("module common; endmodule\n")
    (root / "rtl").joinpath("sim.sv").write_text("module sim; endmodule\n")
    (root / "rtl").joinpath("alu.v").write_text("module alu; endmodule\n")
    (root / "rtl").joinpath("ctrl.v").write_text("module ctrl; endmodule\n")
    (root / "rtl").joinpath("main.sv").write_text("module main; endmodule\n")
    (root / "rtl").joinpath("base.sv").write_text("module base; endmodule\n")
    (root / "rtl").joinpath("ext.sv").write_text("module ext; endmodule\n")
    (root / "rtl").joinpath("top.vhd").write_text("package top; endpackage\n")
    (root / "rtl").joinpath("alu.vhd").write_text("package alu; endpackage\n")
    (root / "rtl").joinpath("alu.sv").write_text("module alu_sv; endmodule\n")
    (root / "rtl").joinpath("a.sv").write_text("module a; endmodule\n")
    (root / "rtl").joinpath("b.sv").write_text("module b; endmodule\n")
    (root / "rtl").joinpath("rtl.sv").write_text("module rtl; endmodule\n")
    (root / "rtl").joinpath("header.h").write_text("// header\n")
    (root / name).write_text(content)
    return root


# ---------------------------------------------------------------------------
# Tests: basic parsing
# ---------------------------------------------------------------------------

def test_minimal_core_parses_default_target(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "demo.core", _MINIMAL_CORE)
    result = propose_fusesoc_targets(str(root), "demo.core")

    assert result.manifest_path == "demo.core"
    assert result.core_name == "local:demo:cpu:1.0"
    assert len(result.targets) == 1
    tp = result.targets[0]
    assert tp.target_id == "default"
    assert tp.filesets == ("common",)
    assert len(tp.sources) == 1
    assert tp.sources[0].path == "rtl/common.sv"
    assert tp.sources[0].file_type == "systemVerilogSource"
    assert tp.language == "sv"
    assert tp.stage == "other"


def test_multi_target_enumerates_all(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "multi.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "multi.core")

    assert len(result.targets) == 2
    ids = {tp.target_id for tp in result.targets}
    assert ids == {"sim", "synth"}


def test_explicit_target_single_proposal(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "multi.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "multi.core", target="synth")

    assert len(result.targets) == 1
    assert result.targets[0].target_id == "synth"
    assert result.targets[0].stage == "other"
    assert len(result.targets[0].sources) == 3


# ---------------------------------------------------------------------------
# Tests: language and stage classification
# ---------------------------------------------------------------------------

def test_language_sv(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "sv.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "sv.core", target="sim")
    assert result.targets[0].language == "sv"


def test_language_verilog(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "ver.core", _VERILOG_ONLY_CORE)
    result = propose_fusesoc_targets(str(root), "ver.core")
    assert result.targets[0].language == "verilog"


def test_language_vhd(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "vhd.core", _VHDL_CORE)
    result = propose_fusesoc_targets(str(root), "vhd.core")
    assert result.targets[0].language == "vhd"


def test_language_mixed(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "mixed.core", _MIXED_CORE)
    result = propose_fusesoc_targets(str(root), "mixed.core")
    assert result.targets[0].language == "mixed"


def test_stage_synthesis(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "stg.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "stg.core", target="synth")
    assert result.targets[0].stage == "other"


def test_stage_simulation(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "stg.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "stg.core", target="sim")
    assert result.targets[0].stage == "other"


def test_stage_other(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "stg.core", _VERILOG_ONLY_CORE)
    result = propose_fusesoc_targets(str(root), "stg.core")
    # "default" target -> stage "other"
    assert result.targets[0].stage == "other"


# ---------------------------------------------------------------------------
# Tests: VHDL library metadata
# ---------------------------------------------------------------------------

def test_vhdl_library_metadata_extracted(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "lib.core", _VHDL_CORE)
    result = propose_fusesoc_targets(str(root), "lib.core")
    tp = result.targets[0]

    assert len(tp.sources) == 2
    # First file has no library
    assert tp.sources[0].vhdl_library is None
    # Second file has library from attribute
    assert tp.sources[1].vhdl_library == "mylib"

    # Helper: extract_vhdl_libraries
    libs = extract_vhdl_libraries(tp)
    assert libs == {"rtl/alu.vhd": "mylib"}


def test_extract_vhdl_libraries_empty(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "sv.core", _MINIMAL_CORE)
    result = propose_fusesoc_targets(str(root), "sv.core")
    libs = extract_vhdl_libraries(result.targets[0])
    assert libs == {}


# ---------------------------------------------------------------------------
# Tests: include and define extraction
# ---------------------------------------------------------------------------

def test_include_and_define_extraction(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "inc.core", _INCLUDES_DEFINES_CORE)
    result = propose_fusesoc_targets(str(root), "inc.core")
    tp = result.targets[0]

    assert "include" in tp.include_dirs
    assert "rtl/inc" in tp.include_dirs
    assert "SIM=1" in tp.defines
    assert "DEBUG" in tp.defines


def test_include_deduplication_across_filesets(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:dup:cpu:1.0
filesets:
  a:
    file_type: systemVerilogSource
    include_dirs: [include]
    files: [rtl/a.sv]
  b:
    file_type: systemVerilogSource
    include_dirs: [include]
    files: [rtl/b.sv]
targets:
  default:
    filesets: [a, b]
"""
    root = _write_core(tmp_path, "dup.core", core)
    result = propose_fusesoc_targets(str(root), "dup.core")
    tp = result.targets[0]
    # "include" should appear only once
    assert list(tp.include_dirs).count("include") == 1


# ---------------------------------------------------------------------------
# Tests: unsupported feature detection
# ---------------------------------------------------------------------------

def test_provider_classified_as_unsupported(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "prov.core", _PROVIDER_CORE)
    result = propose_fusesoc_targets(str(root), "prov.core")

    assert result.core_level_features == ("provider",)
    tp = result.targets[0]
    assert "provider" in tp.unsupported_features


def test_generate_classified_as_unsupported(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "gen.core", _GENERATE_CORE)
    result = propose_fusesoc_targets(str(root), "gen.core")

    assert result.core_level_features == ("generate",)
    tp = result.targets[0]
    assert "generate" in tp.unsupported_features


def test_parameters_classified_as_unsupported(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "param.core", _PARAMS_CORE)
    result = propose_fusesoc_targets(str(root), "param.core")

    assert result.core_level_features == ("parameters",)
    tp = result.targets[0]
    assert "parameters" in tp.unsupported_features


def test_fileset_dependency_classified(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "dep.core", _FILESET_DEP_CORE)
    result = propose_fusesoc_targets(str(root), "dep.core")

    tp = result.targets[0]
    # fileset "ext" has depend -> should be in unsupported
    assert any("fileset_dependency:ext" in f for f in tp.unsupported_features)


def test_core_level_generate_propagates_to_all_targets(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:cg:cpu:1.0
generate:
  - tools: [verilator]
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  sim:
    filesets: [rtl]
  synth:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "cg.core", core)
    result = propose_fusesoc_targets(str(root), "cg.core")

    assert result.core_level_features == ("generate",)
    for tp in result.targets:
        assert "core_generate" in tp.unsupported_features


# ---------------------------------------------------------------------------
# Tests: explicit target must not fall back
# ---------------------------------------------------------------------------

def test_explicit_target_absent_raises_keyerror(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "demo.core", _MINIMAL_CORE)
    with pytest.raises(KeyError, match="explicit target 'nonexistent' is absent"):
        propose_fusesoc_targets(str(root), "demo.core", target="nonexistent")


def test_explicit_target_valid_returns_single_target(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "multi.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "multi.core", target="sim")
    assert len(result.targets) == 1
    assert result.targets[0].target_id == "sim"


# ---------------------------------------------------------------------------
# Tests: path safety
# ---------------------------------------------------------------------------

def test_path_escape_rejected(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:escape:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [../outside.sv]
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "escape.core", core)
    with pytest.raises(_Unsafe):
        propose_fusesoc_targets(str(root), "escape.core")


def test_absolute_manifest_path_rejected(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "demo.core", _MINIMAL_CORE)
    with pytest.raises(_Unsafe):
        propose_fusesoc_targets(str(root), "/etc/passwd")


# ---------------------------------------------------------------------------
# Tests: core-level features
# ---------------------------------------------------------------------------

def test_core_level_features_collected(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:combo:cpu:1.0
provider: verilator
generate:
  - tools: [verilator]
parameters:
  - id: w
    datatype: int
    default: 32
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "combo.core", core)
    result = propose_fusesoc_targets(str(root), "combo.core")

    assert set(result.core_level_features) == {"provider", "generate", "parameters"}


# ---------------------------------------------------------------------------
# Tests: list_fusesoc_targets helper
# ---------------------------------------------------------------------------

def test_list_fusesoc_targets_returns_names(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "list.core", _MULTI_TARGET_CORE)
    names = list_fusesoc_targets(str(root), "list.core")
    assert names == ("sim", "synth")


def test_list_fusesoc_targets_empty(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "empty.core", _EMPTY_TARGETS_CORE)
    names = list_fusesoc_targets(str(root), "empty.core")
    assert names == ()


# ---------------------------------------------------------------------------
# Tests: classify_target_status helper
# ---------------------------------------------------------------------------

def test_classify_supported() -> None:
    tp = TargetProposal(
        target_id="sim", filesets=("rtl",), sources=(FileEntry("rtl/a.sv", "systemVerilogSource"),),
        include_dirs=(), defines=(), language="sv", stage="simulation",
    )
    assert classify_target_status(tp) == "supported"


def test_classify_unsupported_features() -> None:
    tp = TargetProposal(
        target_id="sim", filesets=("rtl",), sources=(FileEntry("rtl/a.sv", "systemVerilogSource"),),
        include_dirs=(), defines=(), language="sv", stage="simulation",
        unsupported_features=("provider", "generate"),
    )
    status = classify_target_status(tp)
    assert status.startswith("unsupported_")
    assert "provider" in status
    assert "generate" in status


def test_classify_empty() -> None:
    tp = TargetProposal(
        target_id="empty", filesets=(), sources=(),
        include_dirs=(), defines=(), language="other", stage="other",
    )
    assert classify_target_status(tp) == "empty"


# ---------------------------------------------------------------------------
# Tests: evidence source path
# ---------------------------------------------------------------------------

def test_evidence_source_path(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "ev.core", _MINIMAL_CORE)
    result = propose_fusesoc_targets(str(root), "ev.core")
    assert result.evidence_source.endswith("repo/ev.core")
    assert Path(result.evidence_source).is_file()


# ---------------------------------------------------------------------------
# Tests: unsupported file type rejection (default_type only, not per-file)
# ---------------------------------------------------------------------------

def test_unsupported_default_file_type_rejected(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:badtype:cpu:1.0
filesets:
  rtl:
    file_type: tclSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "bad.core", core)
    # When an explicit target is requested, unsupported file type raises
    with pytest.raises(_Unsupported, match="unsupported file type"):
        propose_fusesoc_targets(str(root), "bad.core", target="default")
    # When enumerating all targets, unsupported features are recorded
    result = propose_fusesoc_targets(str(root), "bad.core")
    assert result.targets[0].unsupported_features[0] == "unsupported file type 'tclSource'"


# ---------------------------------------------------------------------------
# Tests: per-file file_type override
# ---------------------------------------------------------------------------

def test_per_file_type_override(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:override:cpu:1.0
filesets:
  rtl:
    file_type: vhdlSource
    files:
      - rtl/top.vhd
      - rtl/rtl.sv: {file_type: systemVerilogSource}
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "ov.core", core)
    result = propose_fusesoc_targets(str(root), "ov.core")
    tp = result.targets[0]
    assert tp.sources[0].file_type == "vhdlSource"
    assert tp.sources[1].file_type == "systemVerilogSource"
    assert tp.language == "mixed"


# ---------------------------------------------------------------------------
# Tests: non-mapping target entries are skipped
# ---------------------------------------------------------------------------

def test_non_mapping_target_skipped(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:badtarget:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
  broken: "not a mapping"
"""
    root = _write_core(tmp_path, "bt.core", core)
    result = propose_fusesoc_targets(str(root), "bt.core")
    ids = {tp.target_id for tp in result.targets}
    assert "default" in ids
    # Non-mapping targets are now reported as unsupported, not skipped
    assert "broken" in ids


# ---------------------------------------------------------------------------
# Tests: missing fileset in target reference
# ---------------------------------------------------------------------------

def test_missing_fileset_in_target_propagates_unsupported(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:missingfs:cpu:1.0
filesets:
  existing:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [existing, nonexistent]
"""
    root = _write_core(tmp_path, "mfs.core", core)
    result = propose_fusesoc_targets(str(root), "mfs.core")
    tp = result.targets[0]
    assert "missing fileset" in tp.unsupported_features[0]


# ---------------------------------------------------------------------------
# Tests: 7B.1 — list_fusesoc_targets path escape refusal
# ---------------------------------------------------------------------------

def test_list_fusesoc_targets_path_escape_refused(tmp_path: Path) -> None:
    """list_fusesoc_targets must refuse manifest paths that escape the repo."""
    root = _write_core(tmp_path, "list.core", _MULTI_TARGET_CORE)
    with pytest.raises(_Unsafe):
        list_fusesoc_targets(str(root), "../etc/passwd")
    with pytest.raises(_Unsafe):
        list_fusesoc_targets(str(root), "foo/../../../etc/passwd")


def test_both_entry_points_reject_absolute_and_symlink_manifest(tmp_path: Path) -> None:
    root = _write_core(tmp_path, "safe.core", _MULTI_TARGET_CORE)
    outside = tmp_path / "outside.core"
    outside.write_text(_MULTI_TARGET_CORE)
    (root / "linked.core").symlink_to(outside)
    for name in ("../outside.core", str(outside), "linked.core"):
        with pytest.raises(_Unsafe):
            propose_fusesoc_targets(str(root), name)
        with pytest.raises(_Unsafe):
            list_fusesoc_targets(str(root), name)


def test_missing_include_directory_and_header_are_unsupported(tmp_path: Path) -> None:
    core = """CAPI=2:
name: local:missinginclude:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    include_dirs: [not_here]
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "missinginclude.core", core)
    with pytest.raises(_Unsupported, match="include directory does not exist"):
        propose_fusesoc_targets(str(root), "missinginclude.core", target="default")
    (root / "missinginclude.core").write_text(core.replace(
        "include_dirs: [not_here]\n    files: [rtl/main.sv]",
        "files: [rtl/main.sv, {rtl/missing.h: {is_include_file: true}}]",
    ))
    with pytest.raises(_Unsupported, match="include file does not exist"):
        propose_fusesoc_targets(str(root), "missinginclude.core", target="default")


# ---------------------------------------------------------------------------
# Tests: 7B.3 — missing source file → unusable status
# ---------------------------------------------------------------------------

def test_missing_source_file_raises_unsupported(tmp_path: Path) -> None:
    """A manifest referencing a non-existent source file must fail."""
    core = """CAPI=2:
name: local:missingsrc:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/nonexistent.sv]
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "miss.core", core)
    # With an explicit target, the missing source raises _Unsupported
    with pytest.raises(_Unsupported, match="source file does not exist"):
        propose_fusesoc_targets(str(root), "miss.core", target="default")


def test_classify_missing_source_is_unsupported_not_empty(tmp_path: Path) -> None:
    """A target with unsupported (missing source) must not classify as empty."""
    tp = TargetProposal(
        target_id="sim", filesets=(), sources=(),
        include_dirs=(), defines=(), language="other", stage="other",
        unsupported_features=("source file does not exist: 'rtl/missing.sv'",),
    )
    assert classify_target_status(tp) == "unsupported_source file does not exist: 'rtl/missing.sv'"


# ---------------------------------------------------------------------------
# Tests: 7B.4 — is_include_file handling and unknown attribute rejection
# ---------------------------------------------------------------------------

def test_is_include_file_treated_as_include_dir(tmp_path: Path) -> None:
    """Files with is_include_file=true must become include dirs, not sources."""
    core = """CAPI=2:
name: local:inclfile:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files:
      - rtl/main.sv
      - rtl/header.h: {is_include_file: true}
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "incl.core", core)
    result = propose_fusesoc_targets(str(root), "incl.core")
    tp = result.targets[0]
    # Only the .sv file should be a source
    assert len(tp.sources) == 1
    assert tp.sources[0].path == "rtl/main.sv"
    # The include dir from the header should be captured
    assert "rtl" in tp.include_dirs


def test_unknown_file_attribute_rejected(tmp_path: Path) -> None:
    """Unknown CAPI 2 file attributes must be rejected, not silently ignored."""
    core = """CAPI=2:
name: local:unkattr:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files:
      - rtl/main.sv: {some_unknown_attr: true}
targets:
  default:
    filesets: [rtl]
"""
    root = _write_core(tmp_path, "unk.core", core)
    # With an explicit target, unknown attributes raise _Unsupported
    with pytest.raises(_Unsupported, match="unknown file attribute"):
        propose_fusesoc_targets(str(root), "unk.core", target="default")


# ---------------------------------------------------------------------------
# Tests: 7B.4 — non-mapping target visibility
# ---------------------------------------------------------------------------

def test_non_mapping_target_reported_unsupported(tmp_path: Path) -> None:
    """Non-mapping target entries must be reported as unsupported, not skipped."""
    core = """CAPI=2:
name: local:badtarget:cpu:1.0
filesets:
  rtl:
    file_type: systemVerilogSource
    files: [rtl/main.sv]
targets:
  default:
    filesets: [rtl]
  broken: "not a mapping"
"""
    root = _write_core(tmp_path, "bt.core", core)
    result = propose_fusesoc_targets(str(root), "bt.core")
    ids = {tp.target_id for tp in result.targets}
    assert "default" in ids
    assert "broken" in ids  # Now visible
    broken = [tp for tp in result.targets if tp.target_id == "broken"][0]
    assert broken.unsupported_features == ("non_mapping_target",)
    assert classify_target_status(broken) == "unsupported_non_mapping_target"


# ---------------------------------------------------------------------------
# Tests: 7B.3 — classify_target_status: unsupported before empty
# ---------------------------------------------------------------------------

def test_classify_unsupported_takes_priority_over_empty() -> None:
    """Unsupported features must take priority over empty check."""
    tp = TargetProposal(
        target_id="sim", filesets=(), sources=(),
        include_dirs=(), defines=(), language="other", stage="other",
        unsupported_features=("provider",),
    )
    assert classify_target_status(tp) == "unsupported_provider"


# ---------------------------------------------------------------------------
# Tests: 7B.4 — stage hint vs validated stage
# ---------------------------------------------------------------------------

def test_sim_target_without_sources_gets_other_stage(tmp_path: Path) -> None:
    """A 'sim' target with no sources must get stage 'other', not 'simulation'."""
    core = """CAPI=2:
name: local:stg:cpu:1.0
filesets:
  empty:
    file_type: systemVerilogSource
    files: []
targets:
  sim:
    filesets: [empty]
"""
    root = _write_core(tmp_path, "stg.core", core)
    result = propose_fusesoc_targets(str(root), "stg.core")
    tp = result.targets[0]
    assert tp.target_id == "sim"
    assert tp.stage == "other"  # No sources → not a validated simulation


def test_synth_target_without_sources_gets_other_stage(tmp_path: Path) -> None:
    """A 'synth' target with no sources must get stage 'other', not 'synthesis'."""
    core = """CAPI=2:
name: local:stg:cpu:1.0
filesets:
  empty:
    file_type: verilogSource
    files: []
targets:
  synth:
    filesets: [empty]
"""
    root = _write_core(tmp_path, "stg2.core", core)
    result = propose_fusesoc_targets(str(root), "stg2.core")
    tp = result.targets[0]
    assert tp.target_id == "synth"
    assert tp.stage == "other"


def test_sim_target_with_sources_keeps_stage_unknown(tmp_path: Path) -> None:
    """A target name alone does not establish the actual job stage."""
    root = _write_core(tmp_path, "stg3.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "stg3.core", target="sim")
    assert result.targets[0].stage == "other"


def test_synth_target_with_sources_keeps_stage_unknown(tmp_path: Path) -> None:
    """A target name alone does not establish the actual job stage."""
    root = _write_core(tmp_path, "stg4.core", _MULTI_TARGET_CORE)
    result = propose_fusesoc_targets(str(root), "stg4.core", target="synth")
    assert result.targets[0].stage == "other"
