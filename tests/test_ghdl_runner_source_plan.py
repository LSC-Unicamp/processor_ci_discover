"""GHDL validates the planned VHDL closure without switching target sources."""

import json
import shutil
from pathlib import Path

from processor_discover.runners.ghdl_runner import _local_vhdl_filelist


def test_local_vhdl_filelist_preserves_authored_order(tmp_path: Path) -> None:
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    (rtl / "top.vhd").write_text("entity top is end;\n")
    (rtl / "dep.vhd").write_text("entity dep is end;\n")
    (rtl / "Filelist").write_text("# Ordered source list\ndep.vhd\ntop.vhd\n")
    assert _local_vhdl_filelist(str(tmp_path), "rtl/top.vhd") == ["rtl/dep.vhd", "rtl/top.vhd"]


def test_local_vhdl_filelist_rejects_unsafe_or_incomplete_input(tmp_path: Path) -> None:
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    (rtl / "top.vhd").write_text("entity top is end;\n")
    (rtl / "dep.vhd").write_text("entity dep is end;\n")
    manifest = rtl / "Filelist"
    for contents in ("dep.vhd\n", "../outside.vhd\ntop.vhd\n", "dep.vhd\ndep.vhd\ntop.vhd\n"):
        manifest.write_text(contents)
        assert _local_vhdl_filelist(str(tmp_path), "rtl/top.vhd") is None

import pytest

from processor_discover.core.config_generator import generate_processor_config


MANIFEST = """package:
  name: demo
  authors: []
sources:
  - target: synth
    files: [rtl/util_pkg.vhd, rtl/cpu.vhd]
"""
PACKAGE = "package util_pkg is constant N : integer := 2; end package;\n"
CPU = """library ieee;
use work.util_pkg.all;
entity Cpu is end entity;
architecture rtl of Cpu is begin end architecture;
"""


def _run(tmp_path: Path, cpu_source: str):
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    (root / "Bender.yml").write_text(MANIFEST)
    (root / "rtl/util_pkg.vhd").write_text(PACKAGE)
    (root / "rtl/cpu.vhd").write_text(cpu_source)
    (root / "rtl/other.vhd").write_text("entity Other is end; architecture rtl of Other is begin end;\n")
    out = tmp_path / "out"
    out.mkdir()
    generate_processor_config("https://example.invalid/demo", str(out),
                              local_repo=str(root), dependency_target="synth",
                              top_module_override="Cpu", max_candidates=1)
    return json.loads((out / "discovery/demo/report.json").read_text())


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_explicit_manifest_first_analyze_uses_authored_vhdl_order(tmp_path: Path):
    report = _run(tmp_path, CPU)
    assert report["manifest_selection"]["effective_files"] == ["rtl/util_pkg.vhd", "rtl/cpu.vhd"]
    invocations = [inv for c in report["candidates"] for inv in c["invocations"]]
    analyze = [inv for inv in invocations if "-a" in inv["argv"]]
    assert len(analyze) == 1
    assert analyze[0]["source_files"] == ["rtl/util_pkg.vhd", "rtl/cpu.vhd"]
    assert analyze[0]["argv"].index("rtl/util_pkg.vhd") < analyze[0]["argv"].index("rtl/cpu.vhd")
    assert report["preparation_invocations"] == []


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL unavailable")
def test_failed_explicit_target_never_adds_unlisted_vhdl(tmp_path: Path):
    broken = CPU.replace("begin end architecture;", "begin u: entity work.Other; end architecture;")
    report = _run(tmp_path, broken)
    invocations = [inv for c in report["candidates"] for inv in c["invocations"]]
    analyze = [inv for inv in invocations if "-a" in inv["argv"]]
    assert analyze and all("rtl/other.vhd" not in inv["argv"] for inv in invocations)
    assert all(inv["source_files"] == ["rtl/util_pkg.vhd", "rtl/cpu.vhd"] for inv in analyze)
    assert report["successful_candidate"] is None
