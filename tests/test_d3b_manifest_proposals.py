"""Pinned manager metadata yields safe, ordered proposals without execution."""

import shutil
import subprocess
from pathlib import Path

from processor_discover.sources.manifest_proposals import propose_manifest


BENDER = """package:
  name: demo
  authors: []
sources:
  - files: [rtl/common.sv]
  - target: sim
    files: [rtl/sim.sv]
  - target: synth
    files: [rtl/synth.sv]
"""

CAPI2 = """CAPI=2:
name: local:demo:cpu:1.0
filesets:
  common:
    file_type: systemVerilogSource
    files: [rtl/common.sv]
  sim:
    file_type: systemVerilogSource
    files: [rtl/sim.sv]
targets:
  default:
    filesets: [common]
  sim:
    filesets: [common, sim]
"""


def _repo(tmp_path: Path, manifest: str, name: str) -> Path:
    root = tmp_path / "repo"
    (root / "rtl").mkdir(parents=True)
    for source in ("common", "sim", "synth"):
        (root / "rtl" / f"{source}.sv").write_text(f"module {source}; endmodule\n")
    (root / name).write_text(manifest)
    return root


def test_bender_two_targets_match_real_file_list(tmp_path: Path) -> None:
    root = _repo(tmp_path, BENDER, "Bender.yml")
    for target, expected in (
        ("sim", ("rtl/common.sv", "rtl/sim.sv")),
        ("synth", ("rtl/common.sv", "rtl/synth.sv")),
    ):
        proposal = propose_manifest(str(root), "Bender.yml", target=target)
        assert (proposal.status, proposal.target_id, proposal.source_files) == (
            "supported", target, expected)
        if shutil.which("bender"):
            result = subprocess.run(
                ["bender", "script", "flist", "--dir", str(root),
                 "--relative-path", "-t", target, "--no-deps"],
                capture_output=True, text=True, timeout=10, check=True,
            )
            assert tuple(result.stdout.split()) == expected


def test_fusesoc_target_fileset_order_and_manifest_relative_path(tmp_path: Path) -> None:
    root = _repo(tmp_path, CAPI2, "cpu.core")
    proposal = propose_manifest(str(root), "cpu.core", target="sim")
    assert (proposal.status, proposal.manifest_path, proposal.target_id) == (
        "supported", "cpu.core", "sim")
    assert proposal.source_files == ("rtl/common.sv", "rtl/sim.sv")
    assert propose_manifest(str(root), "cpu.core").source_files == ("rtl/common.sv",)


def test_declared_include_and_define_proposals(tmp_path: Path) -> None:
    bender = BENDER.replace("sources:\n", "export_include_dirs: [rtl]\nsources:\n")
    bender = bender.replace("    files: [rtl/sim.sv]", "    files: [rtl/sim.sv]\n    defines: {SIM: 1}")
    root = _repo(tmp_path, bender, "Bender.yml")
    b = propose_manifest(str(root), "Bender.yml", target="sim")
    assert (b.status, b.include_dirs, b.defines) == ("supported", ("rtl",), ("SIM=1",))
    capi = CAPI2.replace("    files: [rtl/sim.sv]", "    define: [SIM=1]\n    include_dirs: [rtl]\n    files: [rtl/sim.sv]")
    (root / "cpu.core").write_text(capi)
    f = propose_manifest(str(root), "cpu.core", target="sim")
    assert (f.status, f.include_dirs, f.defines) == ("supported", ("rtl",), ("SIM=1",))


def test_explicit_target_never_falls_back(tmp_path: Path) -> None:
    root = _repo(tmp_path, BENDER, "Bender.yml")
    result = propose_manifest(str(root), "Bender.yml", target="unknown")
    assert result.status == "invalid_explicit_target"
    assert result.source_files == ()


def test_unsupported_dependencies_do_not_publish_partial_proposal(tmp_path: Path) -> None:
    root = _repo(tmp_path, BENDER + "dependencies:\n  other: {git: https://example.invalid/other, version: 1.0}\n", "Bender.yml")
    result = propose_manifest(str(root), "Bender.yml", target="sim")
    assert result.status == "unsupported_manifest"
    assert result.source_files == ()
    assert "dependency" in result.reason


def test_unsafe_source_and_manifest_paths_are_rejected(tmp_path: Path) -> None:
    root = _repo(tmp_path, BENDER.replace("rtl/sim.sv", "../outside.sv"), "Bender.yml")
    assert propose_manifest(str(root), "Bender.yml", target="sim").status == "unsafe_input"
    assert propose_manifest(str(root), "../outside/Bender.yml").status == "unsafe_input"
    outside = tmp_path / "outside.core"
    outside.write_text(CAPI2)
    (root / "linked.core").symlink_to(outside)
    assert propose_manifest(str(root), "linked.core").status == "unsafe_input"


def test_malformed_manifest_is_unsupported_without_sources(tmp_path: Path) -> None:
    root = _repo(tmp_path, "sources: [\n", "Bender.yml")
    result = propose_manifest(str(root), "Bender.yml")
    assert result.status == "unsupported_manifest"
    assert result.source_files == ()
