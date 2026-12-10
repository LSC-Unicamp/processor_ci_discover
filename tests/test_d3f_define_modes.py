"""Pinned legacy argv and opt-in strict define evidence."""

import contextlib
import hashlib
import io
import json
import shutil
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config

FIXTURE = Path(__file__).parent / "fixtures" / "d3f_orv64"
REPORT_SCHEMA = Path(__file__).parents[1] / "schemas" / "report-schema-v1.json"


def _run(repo, out, **options):
    with contextlib.redirect_stdout(io.StringIO()):
        config = generate_processor_config(
            "https://example.invalid/orv64", str(out), local_repo=str(repo),
            core_name="orv64", top_module_override="CpuCore", **options,
        )
    report = json.loads((out / "discovery" / "orv64" / "report.json").read_text())
    jsonschema.validate(report, json.loads(REPORT_SCHEMA.read_text()))
    candidate = report["candidates"][0]
    invocation = next(item for item in candidate["invocations"] if item["argv"])
    return config, candidate, invocation["argv"]


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_pinned_legacy_argv_and_strict_failure_are_honest(tmp_path):
    pin = json.loads((FIXTURE / "expected.json").read_text())
    assert pin["baseline_revision"] == "e86b40183f3802f4a1950c9a7f2dbd6749fd9b35"
    assert hashlib.sha256((FIXTURE / "CpuCore.sv").read_bytes()).hexdigest() == pin["source_sha256"]
    repo = tmp_path / "rtl"
    shutil.copytree(FIXTURE, repo)

    legacy, legacy_candidate, legacy_argv = _run(repo, tmp_path / "legacy")
    current_argv = pin["legacy_argv"][:3] + ["-Wno-fatal"] + pin["legacy_argv"][3:]
    assert legacy_argv == current_argv
    assert legacy["is_simulable"] is True
    assert legacy_candidate["build_context"]["define_evidence"][-1] == {
        "flag": "-DFPGA", "origin": "provisional_core_name",
    }
    assert legacy_candidate["define_evidence"] == legacy_candidate["build_context"]["define_evidence"]
    assert legacy_candidate["define_evidence"][:2] == [
        {"flag": "-DEN_EXCEPT", "origin": "provisional_legacy_global"},
        {"flag": "-DEN_RVZICSR", "origin": "provisional_legacy_global"},
    ]

    strict, strict_candidate, strict_argv = _run(
        repo, tmp_path / "strict", define_mode="strict",
    )
    assert strict_argv == [arg for arg in current_argv
                           if arg not in {"-DEN_EXCEPT", "-DEN_RVZICSR", "-DFPGA"}]
    assert strict["is_simulable"] is False
    assert strict_candidate["status"] == "failure"
    assert strict_candidate["build_context"]["define_mode"] == "strict"
    assert strict_candidate["build_context"]["define_evidence"] == []
    assert strict_candidate.get("define_evidence", []) == []
    assert not (tmp_path / "strict" / "orv64.json").exists()
    assert any("missing_hard_macro" in error for error in strict_candidate["errors"])

    explicit, explicit_candidate, explicit_argv = _run(
        repo, tmp_path / "explicit", define_mode="strict",
        explicit_defines=["SIM=1", "FPGA"],
    )
    assert explicit["is_simulable"] is True
    assert explicit_argv.index("-DSIM=1") < explicit_argv.index("-DFPGA")
    assert explicit_candidate["build_context"]["define_evidence"][-2:] == [
        {"flag": "-DSIM=1", "origin": "explicit"},
        {"flag": "-DFPGA", "origin": "explicit"},
    ]


def test_invalid_explicit_define_fails_before_repo_access(tmp_path):
    with pytest.raises(ValueError, match="invalid define"):
        generate_processor_config(
            "https://example.invalid/orv64", str(tmp_path / "out"),
            local_repo=str(tmp_path / "missing"), define_mode="strict",
            explicit_defines=["BAD-NAME"],
        )
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(shutil.which("verilator") is None or shutil.which("bender") is None,
                    reason="Verilator or Bender unavailable")
def test_strict_manifest_defines_keep_authored_order_and_origin(tmp_path):
    repo = tmp_path / "rtl"
    repo.mkdir()
    (repo / "Bender.yml").write_text(
        "package:\n  name: demo\n  authors: []\nsources:\n"
        "  - target: sim\n    files: [CpuCore.sv]\n"
        "    defines: {FIRST: 1, SECOND: 2}\n"
    )
    (repo / "CpuCore.sv").write_text(
        "module CpuCore();\n`ifndef FIRST\n  missing_module u();\n`endif\nendmodule\n"
    )
    with contextlib.redirect_stdout(io.StringIO()):
        config = generate_processor_config(
            "https://example.invalid/demo", str(tmp_path / "out"),
            local_repo=str(repo), top_module_override="CpuCore",
            dependency_target="sim", define_mode="strict",
        )
    report = json.loads((tmp_path / "out/discovery/demo/report.json").read_text())
    jsonschema.validate(report, json.loads(REPORT_SCHEMA.read_text()))
    candidate = report["candidates"][0]
    argv = candidate["invocations"][0]["argv"]
    assert config["is_simulable"] is True
    assert argv.index("+define+FIRST=1") < argv.index("+define+SECOND=2")
    assert candidate["build_context"]["define_evidence"][-2:] == [
        {"flag": "+define+FIRST=1", "origin": "verified_manifest"},
        {"flag": "+define+SECOND=2", "origin": "verified_manifest"},
    ]
