"""Audited VHDL library route and unchanged legacy effective argv."""
import shutil
from pathlib import Path

import pytest

from processor_discover.core.api import RunContext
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

    bad = RunContext(repo_root=tmp_path, top_module_override="Cpu")
    bad.cache["vhdl_source_contract"] = {"source_sets": {"files": ["pkg.vhd", "top.vhd"],
        "vhdl": {"library_overrides": {"missing.sv": "special"}}}}
    blocked = []
    rc, log, _, _, _ = compile_incremental(
        str(tmp_path), "repo", "Cpu", "top.vhd", [], context=bad,
        invocations=blocked)
    assert rc != 0 and "invalid_library_override" in log
    assert len(blocked) == 1 and blocked[0].outcome == "skipped"


def test_legacy_ordered_argv_baseline():
    from processor_discover.runners.ghdl_runner import _build_ghdl_cmd, _build_elab_cmd
    workdir = "/tmp/ghdl_work_BASELINE"
    assert _build_ghdl_cmd(["pkg.vhd", "top.vhd"], "Cpu", workdir) == [
        "ghdl", "-a", "--std=08", "--workdir=/tmp/ghdl_work_BASELINE",
        "--warn-error=binding", "-Wno-hide", "pkg.vhd", "top.vhd"]
    assert _build_elab_cmd("Cpu", workdir) == [
        "ghdl", "-e", "--std=08", "--workdir=/tmp/ghdl_work_BASELINE",
        "--warn-error=binding", "-Wno-hide", "Cpu"]
