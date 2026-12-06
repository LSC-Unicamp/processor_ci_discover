"""Audited VHDL library route and unchanged legacy effective argv."""
import shutil
import contextlib
import io
import json
import subprocess
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.api import RunContext
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.ghdl_runner import compile_incremental


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_bound_package_and_invalid_override(tmp_path: Path):
    (tmp_path / "pkg.vhd").write_text("package p is constant N : integer := 2; end package;\n")
    (tmp_path / "top.vhd").write_text(
        "library special; use special.p.all; entity Cpu is end; "
        "architecture rtl of Cpu is constant C : integer := N; begin end;\n")
    base = {"source_sets": {"files": ["pkg.vhd", "top.vhd"],
            "vhdl": {"default_library": "work", "library_overrides": {"pkg.vhd": "special"}}}}
    context = RunContext(repo_root=tmp_path, top_module_override="Cpu")
    context.cache["vhdl_source_contract"] = base
    calls = []
    rc, log, files, _, _ = compile_incremental(
        str(tmp_path), "repo", "Cpu", "top.vhd", [], context=context,
        invocations=calls)
    assert rc == 0, log
    assert files == ["pkg.vhd", "top.vhd"]
    assert [item.argv[-1] for item in calls[:2]] == ["pkg.vhd", "top.vhd"]
    assert "--work=special" in calls[0].argv
    assert "--work=special" not in calls[1].argv
    assert calls[-1].argv[1] == "-e"
    assert context.cache["vhdl_binding_evidence"]["libraries"] == {"pkg.vhd": "special", "top.vhd": "work"}

    bad = context
    bad.cache["vhdl_source_contract"] = {"source_sets": {"files": ["pkg.vhd", "top.vhd"],
        "vhdl": {"library_overrides": {"missing.sv": "special"}}}}
    blocked = []
    rc, log, _, _, _ = compile_incremental(
        str(tmp_path), "repo", "Cpu", "top.vhd", [], context=bad,
        invocations=blocked)
    assert rc != 0 and "invalid_library_override" in log
    assert len(blocked) == 1 and blocked[0].outcome == "skipped"
    assert "vhdl_binding_evidence" not in bad.cache


def test_default_ordered_argv_keeps_binding_warnings_nonfatal():
    from processor_discover.runners.ghdl_runner import _build_ghdl_cmd, _build_elab_cmd
    workdir = "/tmp/ghdl_work_BASELINE"
    assert _build_ghdl_cmd(["pkg.vhd", "top.vhd"], "Cpu", workdir) == [
        "ghdl", "-a", "--std=08", "--workdir=/tmp/ghdl_work_BASELINE",
        "-Wno-hide", "pkg.vhd", "top.vhd"]
    assert _build_elab_cmd("Cpu", workdir) == [
        "ghdl", "-e", "--std=08", "--workdir=/tmp/ghdl_work_BASELINE",
        "-Wno-hide", "Cpu"]
    assert "--warn-error=binding" not in _build_elab_cmd(
        "Cpu", workdir, ["--warn-error=binding"]
    )


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_unbound_component_is_a_saved_warning_not_an_elaboration_failure(tmp_path):
    from processor_discover.runners.ghdl_runner import _build_ghdl_cmd, _build_elab_cmd
    (tmp_path / "top.vhd").write_text(
        "entity Cpu is end; architecture rtl of Cpu is "
        "component Missing is end component; begin u: Missing; end;\n"
    )
    analyze = subprocess.run(_build_ghdl_cmd(["top.vhd"], "Cpu", str(tmp_path)),
                             cwd=tmp_path, text=True, capture_output=True)
    assert analyze.returncode == 0, analyze.stderr
    elaborate = subprocess.run(_build_elab_cmd("Cpu", str(tmp_path)),
                               cwd=tmp_path, text=True, capture_output=True)
    assert elaborate.returncode == 0, elaborate.stderr
    assert "is not bound" in elaborate.stderr


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_opt_in_binding_is_reported_by_generator_and_invalid_override_cannot_publish(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    repo = tmp_path / "rtl"
    repo.mkdir()
    (repo / "pkg.vhd").write_text("package p is\n constant N : integer := 2;\nend package p;\n")
    (repo / "top.vhd").write_text(
        "library special;\nuse special.p.all;\nentity Cpu is\n"
        "  generic (WIDTH : integer := 2);\nend entity Cpu;\n"
        "architecture rtl of Cpu is\nconstant C : integer := N;\n"
        "begin\nend architecture rtl;\n"
    )
    catalog = {"parameters": [{"name": "WIDTH", "type": "int",
               "application": {"kind": "vhdl_generic", "target": "WIDTH"}}]}
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())

    def run(label, overrides, default_library="work"):
        out = tmp_path / label
        contract = {"source_sets": {"files": ["pkg.vhd", "top.vhd"],
                    "vhdl": {"default_library": default_library,
                             "library_overrides": overrides}}}
        with contextlib.redirect_stdout(io.StringIO()):
            generate_processor_config(
                "https://example.invalid/demo", str(out), local_repo=str(repo),
                top_module_override="Cpu", vhdl_source_contract=contract,
                selected_values={"WIDTH": 2}, selection_family="cpu", selection_catalog=catalog,
            )
        report = json.loads((out / "discovery/demo/report.json").read_text())
        jsonschema.validate(report, schema)
        return out, report

    good_out, good = run("good", {"pkg.vhd": "special"})
    candidate = good["candidates"][0]
    assert good["final_status"] == "success" and (good_out / "demo.json").is_file()
    assert good["source_plan"]["effective_files"] == ["pkg.vhd", "top.vhd"]
    assert good["source_plan"]["source_origin"] == "caller_vhdl_source_contract"
    assert candidate["build_context"]["vhdl_binding"]["libraries"] == {
        "pkg.vhd": "special", "top.vhd": "work"}
    assert candidate["source_sets"]["vhdl"] == {
        "default_library": "work", "library_overrides": {"pkg.vhd": "special"}}
    effective = good["effective_compilation_inputs"]
    assert effective["candidate_id"] == candidate["candidate_id"]
    assert effective["authored"]["libraries"] == {"pkg.vhd": "special", "top.vhd": "work"}
    assert [path for job in effective["jobs"] for path in job["source_files"]] == ["pkg.vhd", "top.vhd"]
    assert [job["invocation_id"] for job in effective["jobs"]] == [
        inv["invocation_id"] for inv in candidate["invocations"] if inv["argv"][1] == "-a"]
    assert effective["jobs"][0]["libraries"] == [{"source_file": "pkg.vhd", "library": "special", "origin": "authored_selection"}]
    assert effective["jobs"][1]["libraries"][0]["origin"] == "unknown"
    assert all(job["language"] == ["--std=08", "--std=08"] for job in effective["jobs"])
    first_switches = effective["jobs"][0]["switches"]
    assert [s["origin"] for s in first_switches if s["token"] == "--std=08"] == [
        "discover_control", "unknown"]
    assert any(s["token"] == "-frelaxed" and s["origin"] == "unknown"
               for s in first_switches)
    assert effective["status"] == "unknown"  # implicit work default and repeated std remain unresolved
    assert "--work=special" in candidate["invocations"][0]["argv"]
    assert candidate["invocations"][-1]["argv"][1] == "-r"
    assert "-gWIDTH=2" in candidate["invocations"][-1]["argv"]

    _, alternate = run("alternate", {"pkg.vhd": "special"}, "special")
    assert alternate["final_status"] == "success"
    assert alternate["candidates"][0]["candidate_id"] != candidate["candidate_id"]
    assert "--work=special" in alternate["candidates"][0]["invocations"][-1]["argv"]

    bad_out, bad = run("bad", {"missing.sv": "special"})
    assert bad["final_status"] == "no_success"
    assert bad["candidates"][0]["status"] == "failure"
    assert "invalid_library_override" in bad["candidates"][0]["errors"][0]
    assert bad["candidates"][0]["invocations"][0]["argv"] == []
    assert bad["effective_compilation_inputs"]["status"] == "unavailable"
    assert not (bad_out / "demo.json").exists()

    mismatch_out = tmp_path / "mismatch"
    with pytest.raises(ValueError, match="invalid_value"):
        generate_processor_config(
            "https://example.invalid/demo", str(mismatch_out), local_repo=str(repo),
            top_module_override="Cpu",
            vhdl_source_contract={"source_sets": {"files": ["pkg.vhd", "top.vhd"]}},
            selected_values={"WIDTH": "wide"}, selection_family="cpu",
            selection_catalog=catalog,
        )
    assert not mismatch_out.exists()
