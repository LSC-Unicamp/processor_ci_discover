"""Original D3-C exact declaration selection and fail-closed ambiguity."""

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config


def _repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for name in ("rv32", "rv64"):
        folder = root / name
        folder.mkdir()
        (folder / "CpuCore.sv").write_text(
            "module CpuCore(input logic clk); endmodule\n", encoding="utf-8"
        )
    return root


def _report(out):
    report = json.loads((out / "discovery" / "demo" / "report.json").read_text())
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    return report


def test_ambiguous_explicit_name_records_both_without_command_or_config(tmp_path):
    root = _repo(tmp_path)
    out = tmp_path / "out"
    with patch("processor_discover.core.config_generator.verilator_incremental") as tool:
        result = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(root),
            top_module_override="CpuCore",
        )
    assert result == {}
    tool.assert_not_called()
    report = _report(out)
    assert report["final_status"] == "no_success"
    assert report["successful_candidate"] is None
    assert {c["top_file"] for c in report["candidates"]} == {
        "rv32/CpuCore.sv", "rv64/CpuCore.sv",
    }
    assert len({c["candidate_id"] for c in report["candidates"]}) == 2
    assert {entry["reason"] for entry in report["untried_candidates"]} == {"ambiguous_top"}
    assert all("ambiguous top" in c["errors"][0] and not c["invocations"]
               for c in report["candidates"])
    assert not (out / "demo.json").exists()


def test_heuristic_duplicate_name_attempts_both_pairs(tmp_path):
    """Real Verilator receives one source at a time for duplicate tops."""
    if shutil.which("verilator") is None:
        pytest.skip("verilator executable unavailable")
    root = _repo(tmp_path)
    out = tmp_path / "out"
    generate_processor_config(
        "https://example.invalid/demo", str(out), local_repo=str(root),
    )
    report = _report(out)
    candidates = report["candidates"]
    assert [candidate["top_file"] for candidate in candidates] == [
        "rv32/CpuCore.sv", "rv64/CpuCore.sv",
    ]
    assert len({candidate["candidate_id"] for candidate in candidates}) == 2
    assert {item["top_file"] for item in report["ranking"]} == {
        "rv32/CpuCore.sv", "rv64/CpuCore.sv",
    }
    assert not report["untried_candidates"]
    assert [candidate["roles"][0] for candidate in candidates] == [
        "first_heuristic", "fallback",
    ]
    assert all(candidate["status"] == "compilation_success" for candidate in candidates)
    for candidate in candidates:
        invocation = candidate["invocations"][0]
        assert invocation["input_files"] == [candidate["top_file"]]
        assert candidate["top_file"] in invocation["argv"]
        assert all(other["top_file"] not in invocation["argv"]
                   for other in candidates if other is not candidate)
    assert report["successful_candidate"]["top_file"] == "rv32/CpuCore.sv"
    assert (out / "demo.json").exists()


def test_duplicate_pair_limit_names_untried_file(tmp_path):
    if shutil.which("verilator") is None:
        pytest.skip("verilator executable unavailable")
    root = _repo(tmp_path)
    out = tmp_path / "out"
    generate_processor_config(
        "https://example.invalid/demo", str(out), local_repo=str(root),
        max_candidates=1,
    )
    report = _report(out)
    assert [candidate["top_file"] for candidate in report["candidates"]] == ["rv32/CpuCore.sv"]
    assert report["untried_candidates"] == [{
        "top_module": "CpuCore", "top_file": "rv64/CpuCore.sv",
        "reason": "candidate_limit",
    }]


@pytest.mark.parametrize("selected", ["rv32/missing.sv", "../outside.sv", "rv32/Other.sv"])
def test_invalid_exact_file_fails_before_tool_execution(tmp_path, selected):
    root = _repo(tmp_path)
    (root / "rv32/Other.sv").write_text("module Other; endmodule\n")
    out = tmp_path / "out"
    with patch("processor_discover.core.config_generator.verilator_incremental") as tool:
        result = generate_processor_config(
            "https://example.invalid/demo", str(out), local_repo=str(root),
            top_module_override="CpuCore", top_file_override=selected,
        )
    assert result == {}
    tool.assert_not_called()
    report = _report(out)
    assert report["final_status"] == "no_success"
    assert "--top-file" in report["candidates"][0]["errors"][0]
    assert report["untried_candidates"][0]["reason"] == "invalid_top_file"
    assert not (out / "demo.json").exists()


def test_exact_file_selects_one_declaration(tmp_path):
    root = _repo(tmp_path)
    out = tmp_path / "out"
    generate_processor_config(
        "https://example.invalid/demo", str(out), local_repo=str(root),
        top_module_override="CpuCore", top_file_override="rv64/CpuCore.sv",
        max_candidates=1,
    )
    report = _report(out)
    assert report["candidates"]
    assert report["candidates"][0]["top_file"] == "rv64/CpuCore.sv"
    assert "rv32/CpuCore.sv" not in report["source_plan"]["effective_files"]
    assert all("rv32/CpuCore.sv" not in invocation["argv"]
               for candidate in report["candidates"]
               for invocation in candidate["invocations"])
