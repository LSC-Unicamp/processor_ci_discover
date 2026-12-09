"""Bluespec cohort selection keeps source language and variants distinct."""

import importlib.util
from pathlib import Path
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_bluespec", SCRIPTS / "evaluate_rvbench_bluespec.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_release_bluespec_cohort_has_five_source_variants() -> None:
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    rows = evaluation.cohort(bench)
    by_key = {row["key"]: row for row in rows}
    assert set(by_key) == {"flute_minimal", "flute_intermediate", "flute_maximum",
                           "piccolo_minimal", "piccolo_intermediate"}
    assert all(row["authored_bsv_files"] == ["src_Core/Core/Core.bsv"] for row in rows)
    assert all(row["native_top"] == "mkCore" for row in rows)
    assert by_key["flute_minimal"]["revision"] == by_key["flute_maximum"]["revision"]
    assert by_key["flute_minimal"]["native_config_sha256"] != by_key["flute_maximum"]["native_config_sha256"]
    assert all(row["preparation_required"] for row in rows)


def test_explicit_subset_rejects_generated_verilog_as_native_bluespec() -> None:
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    with pytest.raises(ValueError, match="not Bluespec-source"):
        evaluation.cohort(bench, {"VexRiscv"})
