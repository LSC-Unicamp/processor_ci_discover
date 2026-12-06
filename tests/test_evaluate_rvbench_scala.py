"""Scala-source evaluation cohort and preparation identity."""

import importlib.util
from pathlib import Path
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_scala", SCRIPTS / "evaluate_rvbench_scala.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_release_scala_cohort_preserves_variants_and_preparation_pins() -> None:
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    rows = evaluation.cohort(bench)
    by_key = {row["key"]: row for row in rows}
    assert len(rows) == 29
    assert {"VexRiscv", "vexriscv_minimal", "sodor_1stage", "sodor_5stage"} <= by_key.keys()
    assert all(row["preparation_required"] for row in rows)
    assert all(row["authored_scala_files"] for row in rows)
    assert by_key["vexriscv_minimal"]["revision"] == by_key["VexRiscv"]["revision"]
    assert by_key["vexriscv_minimal"]["native_config_sha256"] != by_key["VexRiscv"]["native_config_sha256"]
    assert "VexRiscv.v" in by_key["VexRiscv"]["generated_files"]
    assert "VexRiscv.v" in by_key["vexriscv_minimal"]["generated_files"]
    assert "NOEL-V" not in by_key


def test_explicit_subset_rejects_non_scala_configuration() -> None:
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    with pytest.raises(ValueError, match="not Scala-source"):
        evaluation.cohort(bench, {"picorv32"})
