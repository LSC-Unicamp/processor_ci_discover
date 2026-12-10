"""Bluespec cohort selection keeps source language and variants distinct."""

import importlib.util
from pathlib import Path
import sys

import pytest
from evaluation_fixture import release_bench


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location("evaluate_rvbench_bluespec", SCRIPTS / "evaluate_rvbench_bluespec.py")
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def test_bluespec_cohort_preserves_source_variants(tmp_path) -> None:
    bench = release_bench(tmp_path / "bench", {
        "case0": {"folder": "generator", "source_files": ["src/Top.bsv"],
                  "files": ["generated/Top.v"], "pre_script": "bsc -u src/Top.bsv"},
        "case1": {"folder": "generator", "source_files": ["src/Top.bsv"],
                  "files": ["generated/Top.v"], "parameters": {"DEPTH": 4},
                  "pre_script": "bsc -u src/Top.bsv"},
    })
    rows = evaluation.cohort(bench)
    by_key = {row["key"]: row for row in rows}
    assert set(by_key) == {"case0", "case1"}
    assert all(row["authored_bsv_files"] == ["src/Top.bsv"] for row in rows)
    assert all(row["native_top"] == "Top" for row in rows)
    assert by_key["case0"]["revision"] == by_key["case1"]["revision"]
    assert by_key["case0"]["native_config_sha256"] != by_key["case1"]["native_config_sha256"]
    assert all(row["preparation_required"] for row in rows)


def test_explicit_subset_rejects_generated_verilog_as_native_bluespec(tmp_path) -> None:
    bench = release_bench(tmp_path / "bench", {"case0": {
        "source_files": ["src/Top.bsv"], "files": ["generated/Top.v"]}})
    with pytest.raises(ValueError, match="not Bluespec-source"):
        evaluation.cohort(bench, {"case2"})
