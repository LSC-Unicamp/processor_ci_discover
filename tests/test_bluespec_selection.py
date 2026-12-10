import hashlib
from unittest.mock import MagicMock, patch

import pytest

from processor_discover.generation import bluespec_selection
from processor_discover.generation.bluespec_selection import (
    apply_reviewed_source_parameters, parse_bsc_selection, validate_bsc_selection_paths,
)
from processor_discover.lang.bluespec_manager import _try_compile_with_iterations


def test_exact_bsc_selection_and_source_paths(tmp_path):
    (tmp_path / "src_Core").mkdir()
    raw = {"schema_version": "1.0", "defines": ["RV64", "ISA_F", "ISA_D"],
           "search_paths": ["%/Libraries", "src_Core"], "demote_errors": ["G0010"]}
    selected = parse_bsc_selection(raw)
    assert selected["defines"] == ["RV64", "ISA_F", "ISA_D"]
    validate_bsc_selection_paths(selected, tmp_path)


@pytest.mark.parametrize("defines", [["RV32", "RV64"], ["ISA_M", "ISA_M"], ["A;echo"]])
def test_conflicting_or_unsafe_defines_fail_before_tools(defines):
    with pytest.raises(ValueError):
        parse_bsc_selection({"schema_version": "1.0", "defines": defines,
                             "search_paths": ["%/Libraries"]})


def test_bsc_source_path_escape_and_symlink_rejected(tmp_path):
    (tmp_path / "external").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "external", target_is_directory=True)
    for path in ("../outside", "/tmp", "link"):
        selected = parse_bsc_selection({"schema_version": "1.0", "defines": ["RV32"],
                                        "search_paths": [path]})
        with pytest.raises(ValueError):
            validate_bsc_selection_paths(selected, tmp_path)


def test_reviewed_typedef_values_apply_only_to_staged_copy(tmp_path, monkeypatch):
    source = tmp_path / "src_Core"
    bp = source / "CPU/Branch_Predictor.bsv"
    tlb = source / "Near_Mem_VM_WB_L1/TLB.bsv"
    bp.parent.mkdir(parents=True)
    tlb.parent.mkdir(parents=True)
    bp.write_text("typedef  512  BTB_Num_Sets;\ntypedef  16  RAS_Capacity;\n")
    tlb.write_text("typedef  16                    TLB0_Size;\n")
    originals = {bp: bp.read_bytes(), tlb: tlb.read_bytes()}
    monkeypatch.setattr(bluespec_selection, "_FLUTE_INPUTS", {
        path.relative_to(tmp_path).as_posix(): hashlib.sha256(data).hexdigest()
        for path, data in originals.items()
    })
    selected = parse_bsc_selection({"schema_version": "1.0", "defines": ["RV64"],
        "search_paths": ["src_Core/Near_Mem_VM_WB_L1"],
        "source_parameters": {"BTB_Num_Sets": 1024, "RAS_Capacity": 32, "TLB0_Size": 32}})
    assert len(apply_reviewed_source_parameters(tmp_path, selected)) == 2
    assert "typedef  1024  BTB_Num_Sets;" in bp.read_text()
    assert "typedef  32                    TLB0_Size;" in tlb.read_text()
    with pytest.raises(ValueError, match="source input changed"):
        apply_reviewed_source_parameters(tmp_path, selected)


def test_source_parameter_selection_requires_matching_stage_and_cache_pair():
    base = {"schema_version": "1.0", "defines": ["RV64"],
            "search_paths": ["src_Core/Near_Mem_VM_WB_L1"]}
    with pytest.raises(ValueError, match="selected together"):
        parse_bsc_selection({**base, "source_parameters": {"KB_per_Cache": 16}})
    with pytest.raises(ValueError, match="RV64 WB_L1"):
        parse_bsc_selection({**base, "defines": ["RV32"],
                             "source_parameters": {"BTB_Num_Sets": 1024}})


def test_strict_selection_does_not_retry_with_inferred_inputs(tmp_path):
    source = tmp_path / "Top.bsv"
    source.write_text("package Top; endpackage\n")
    failed = MagicMock(returncode=1, stdout="", stderr="missing package P")
    evidence = []
    with patch("subprocess.run", return_value=failed) as run:
        success, _, _, command, defines, _, _ = _try_compile_with_iterations(
            str(tmp_path), "mkTop", "Top.bsv", ["Top.bsv"], 30,
            search_paths=["%/Libraries"], initial_defines=["RV64"],
            strict_selection=True, invocation_evidence=evidence)
    assert success is False
    assert run.call_count == 1
    assert len(evidence) == 1
    assert defines == ["RV64"]
    assert "-D RV64" in command
