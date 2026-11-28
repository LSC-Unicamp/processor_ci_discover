"""Assembled static manifest selection and failure report behavior."""

import json
import hashlib
from pathlib import Path
from unittest.mock import patch

import jsonschema

from processor_discover.core.config_generator import generate_processor_config


BENDER = """package:
  name: dual
  authors: []
sources:
  - files: [rtl/common.sv]
  - target: sim
    files: [rtl/sim.sv]
  - target: synth
    files: [rtl/synth.sv]
"""
CAPI = """CAPI=2:
name: local:demo:cpu:1.0
filesets:
  common:
    file_type: systemVerilogSource
    files: [rtl/common.sv]
  sim:
    file_type: systemVerilogSource
    files: [rtl/sim.sv]
targets:
  sim:
    filesets: [common, sim]
"""


def _run(tmp_path: Path, manifest: str, name: str, target: str | None):
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    for module in ("common", "sim", "synth"):
        (root / "rtl" / f"{module}.sv").write_text(f"module {module}; endmodule\n")
    (root / name).write_text(manifest)
    out = tmp_path / "out"
    out.mkdir()
    with patch("processor_discover.core.config_generator._handle_dependency_manager") as manager:
        manager.side_effect = AssertionError("manager must not run")
        result = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(root),
            dependency_target=target, max_candidates=1,
        )
    report = json.loads((out / "discovery/demo/report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    return result, report, out


def test_bender_target_selects_only_declared_sources_without_manager(tmp_path):
    _, report, _ = _run(tmp_path, BENDER, "Bender.yml", "sim")
    selected = report["manifest_selection"]
    assert selected["status"] == "supported"
    assert selected["manifest_path"] == "Bender.yml"
    assert selected["effective_files"] == ["rtl/common.sv", "rtl/sim.sv"]
    assert selected["source_files"] == selected["effective_files"]
    assert report["core_input_digest"] == hashlib.sha256(BENDER.encode()).hexdigest()
    assert report["preparation_invocations"] == []
    assert all("rtl/synth.sv" not in inv["argv"]
               for candidate in report["candidates"] for inv in candidate["invocations"])
    other_root = tmp_path / "second"
    other_root.mkdir()
    _, replay, _ = _run(other_root, BENDER, "Bender.yml", "sim")
    assert report["manifest_selection"] == replay["manifest_selection"]


def test_capi_target_selects_declared_filesets_without_manager(tmp_path):
    _, report, _ = _run(tmp_path, CAPI, "cpu.core", "sim")
    assert report["manifest_selection"]["effective_files"] == ["rtl/common.sv", "rtl/sim.sv"]
    assert report["preparation_invocations"] == []


def test_explicit_invalid_target_fails_without_config_or_manager(tmp_path):
    result, report, out = _run(tmp_path, BENDER, "Bender.yml", "unknown")
    assert result == {}
    assert report["manifest_selection"]["status"] == "invalid_explicit_target"
    assert report["candidates"] == []
    assert not (out / "demo.json").exists()


def test_missing_declared_source_fails_with_plan_diagnostic(tmp_path):
    broken = BENDER.replace("rtl/sim.sv", "rtl/absent.sv")
    result, report, out = _run(tmp_path, broken, "Bender.yml", "sim")
    assert result == {}
    assert report["manifest_selection"]["status"] == "invalid_source_plan"
    assert any(item["code"] == "missing_source_file" for item in report["manifest_selection"]["diagnostics"])
    assert not (out / "demo.json").exists()


def test_malformed_default_uses_heuristic_without_manager(tmp_path):
    _, report, _ = _run(tmp_path, "{{ bad yaml", "Bender.yml", None)
    assert report["manifest_selection"]["status"] == "unsupported_manifest"
    assert report["preparation_invocations"] == []
    assert report["candidates"]


def test_ambiguous_explicit_core_target_fails_before_execution(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.core").write_text(CAPI)
    (root / "b.core").write_text(CAPI)
    out = tmp_path / "out"
    out.mkdir()
    with patch("processor_discover.core.config_generator._handle_dependency_manager") as manager:
        manager.side_effect = AssertionError("manager must not run")
        assert generate_processor_config("https://example.invalid/demo", str(out),
                                         local_repo=str(root), dependency_target="sim") == {}
    report = json.loads((out / "discovery/demo/report.json").read_text())
    assert report["manifest_selection"]["status"] == "ambiguous_manifest"
    assert report["candidates"] == []
