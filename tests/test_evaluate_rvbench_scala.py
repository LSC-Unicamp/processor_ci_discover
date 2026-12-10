"""Scala-source evaluation cohort and preparation identity."""

import importlib.util
from pathlib import Path
import sys

import pytest
from evaluation_fixture import release_bench


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_scala", SCRIPTS / "evaluate_rvbench_scala.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_scala_cohort_preserves_variants_and_preparation_pins(tmp_path) -> None:
    bench = release_bench(tmp_path / "bench", {
        "case0": {"folder": "generator", "source_files": ["src/Top.scala"],
                  "files": ["generated/Top.v"], "pre_script": "sbt run"},
        "case1": {"folder": "generator", "source_files": ["src/Top.scala"],
                  "files": ["generated/Top.v"], "parameters": {"WIDTH": 32},
                  "pre_script": "sbt run"},
    })
    rows = evaluation.cohort(bench)
    by_key = {row["key"]: row for row in rows}
    assert set(by_key) == {"case0", "case1"}
    assert all(row["preparation_required"] for row in rows)
    assert all(row["authored_scala_files"] == ["src/Top.scala"] for row in rows)
    assert by_key["case0"]["revision"] == by_key["case1"]["revision"]
    assert by_key["case0"]["native_config_sha256"] != by_key["case1"]["native_config_sha256"]
    assert all(row["generated_files"] == ["generated/Top.v"] for row in rows)


def test_explicit_subset_rejects_non_scala_configuration(tmp_path) -> None:
    bench = release_bench(tmp_path / "bench", {"case0": {
        "source_files": ["src/Top.scala"], "files": ["generated/Top.v"]}})
    with pytest.raises(ValueError, match="not Scala-source"):
        evaluation.cohort(bench, {"case2"})
