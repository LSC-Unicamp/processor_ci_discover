"""Read-only contract fixture for the suspended Wrapper checkout.

This does not assert that Wrapper main.py accepts handoff references.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from processor_discover.core.api import CandidateResult, DiscoveryReport
from processor_discover.reporting.output import save_discovery_report
from processor_discover.reporting.wrapper_handoff import verify_handoff_reference


def _read_available_handoff(report_path: Path) -> tuple[Path, dict]:
    report = json.loads(report_path.read_text())
    reference = report["wrapper_handoff"]
    sibling = report_path.parent / reference["path"]
    if sibling.is_symlink() or sibling.name != f"handoff-{reference['digest']}.json":
        raise ValueError("invalid handoff sibling")
    handoff = json.loads(sibling.read_text())
    if (handoff.get("digest") != reference["digest"] or
            not verify_handoff_reference(handoff) or
            handoff.get("status") != "available"):
        raise ValueError("unavailable or invalid handoff")
    return sibling, handoff


def _wrapper_root() -> Path:
    root = Path(os.environ.get(
        "PROCESSOR_CI_WRAPPER_ROOT",
        str(Path.home() / "Code/Processor_CI/processor_ci_wrapper"),
    ))
    if not (root / "main.py").is_file():
        pytest.skip("read-only Wrapper checkout unavailable")
    return root


def test_saved_handoff_matches_pure_wrapper_ordering_without_mutation(tmp_path):
    wrapper_root = _wrapper_root()
    source_root = tmp_path / "source"
    (source_root / "rtl").mkdir(parents=True)
    (source_root / "rtl/pkg.sv").write_text("package pkg; endpackage\n")
    (source_root / "rtl/cpu.sv").write_text(
        "module Cpu(input logic clk); import pkg::*; endmodule\n")
    files = ["rtl/pkg.sv", "rtl/cpu.sv"]
    candidate = CandidateResult(
        top_module="Cpu", top_file="rtl/cpu.sv", status="compilation_success",
        files=files, parameters={"WIDTH": 32},
    )
    report = DiscoveryReport(repo_name="demo", candidates=[candidate],
                             successful_candidate=candidate)
    report_path = Path(save_discovery_report(report, str(tmp_path / "saved"), "demo"))
    sibling, handoff = _read_available_handoff(report_path)
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (report_path, sibling)}

    selected = handoff["selected_candidate"]
    consumer_input = {"files": selected["effective_files"],
                      "top": selected["top_module"], "root": str(source_root)}
    script = (
        "import json,sys; from main import detect_hdl_type; "
        "from core.order_files import _order_sv_files,_order_vhdl_files; "
        "data=json.load(sys.stdin); kind=detect_hdl_type(data['files']); "
        "order=_order_vhdl_files if kind=='vhdl' else _order_sv_files; "
        "json.dump({'kind':kind,'files':order(data['files'],data['root']),"
        "'top':data['top']},sys.stdout)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=wrapper_root,
        input=json.dumps(consumer_input), text=True, capture_output=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, check=True,
    )
    consumed = json.loads(result.stdout)
    assert consumed == {"kind": "verilog", "files": files, "top": "Cpu"}
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before} == before


def test_tampered_or_unavailable_handoff_never_reaches_wrapper(tmp_path):
    candidate = CandidateResult(
        top_module="Cpu", status="compilation_success", files=["cpu.sv"],
    )
    report = DiscoveryReport(repo_name="demo", candidates=[candidate],
                             successful_candidate=candidate)
    report_path = Path(save_discovery_report(report, str(tmp_path), "demo"))
    sibling, _ = _read_available_handoff(report_path)
    value = json.loads(sibling.read_text())
    value["selected_candidate"]["top_module"] = "Wrong"
    sibling.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="invalid handoff"):
        _read_available_handoff(report_path)

    report.successful_candidate = None
    unavailable_path = Path(save_discovery_report(report, str(tmp_path), "demo"))
    with pytest.raises(ValueError, match="unavailable"):
        _read_available_handoff(unavailable_path)
