"""VHDL evaluator preparation metadata checks."""

import importlib.util
from pathlib import Path
import sys

import pytest
from evaluation_fixture import release_bench


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_vhdl", SCRIPTS / "evaluate_rvbench_vhdl.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_patch_reference_is_recorded_as_preparation_input(tmp_path) -> None:
    bench = release_bench(tmp_path / "bench", {"case0": {
        "files": [{"file": "rtl/pkg.vhd", "library": "lib"},
                  {"file": "rtl/top.vhd", "library": "work"}],
        "patch": "patches/fix.patch",
    }})
    patch = bench / "patches" / "fix.patch"
    patch.parent.mkdir()
    patch.write_text("synthetic patch\n")
    row = evaluation.cohort(bench, {"case0"})[0]
    assert row["preparation_required"] is True
    assert row["benchmark_patch"] == "patches/fix.patch"
    assert len(row["benchmark_patch_sha256"]) == 64
    assert row["native_files"] == [{"file": "rtl/pkg.vhd", "library": "lib"},
                                    {"file": "rtl/top.vhd", "library": "work"}]
