"""VHDL evaluator preparation metadata checks."""

import importlib.util
from pathlib import Path
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_vhdl", SCRIPTS / "evaluate_rvbench_vhdl.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_reference_patches_are_recorded_as_preparation_inputs() -> None:
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    rows = {row["key"]: row for row in evaluation.cohort(bench, {"NOEL-V", "ReonV"})}
    for key in ("NOEL-V", "ReonV"):
        assert rows[key]["preparation_required"] is True
        assert rows[key]["benchmark_patch"] == f"overlay/_repos/{key}/patches/{key}.patch"
        assert len(rows[key]["benchmark_patch_sha256"]) == 64
