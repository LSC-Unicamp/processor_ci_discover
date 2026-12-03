"""Phase 7B — Target and stage source-discovery adapter tests.

Focused tests covering:
  - Normal target with default source groups
  - Explicit target with stage-specific source groups
  - Missing source path disposition
  - Unsupported feature (dependencies) rejection
  - Conversion from existing ManifestProposal
"""

from pathlib import Path

import pytest

from processor_discover.core.manifest_proposals import (
    ManifestProposal,
    propose_manifest,
)
from processor_discover.core.phase7_bender_targets import (
    BenderStage,
    SourceDisposition,
    SourceFileProposal,
    StageProposal,
    TargetProposal,
    build_bender_target_proposals,
    build_from_manifest_proposal,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SIMPLE_BENDER = """package:
  name: demo
sources:
  - files: [rtl/common.sv, rtl/cpu.sv]
  - target: sim
    files: [rtl/sim.sv]
    defines: {SIM_MODE: 1}
  - target: synth
    files: [rtl/synth.sv]
    include_dirs: [rtl/inc]
"""

_MULTI_STAGE_BENDER = """package:
  name: multistage
sources:
  - files: [rtl/top.sv]
  - target: synthesis
    files: [rtl/synth_pass.sv]
    defines: {SYNTH: 1}
  - target: normal
    files: [rtl/sim_pass.sv]
"""


def _make_repo(tmp_path: Path, manifest: str, extra_files: list[str] | None = None) -> Path:
    """Create a minimal repo with *manifest* written as Bender.yml.

    Parameters
    ----------
    tmp_path :
        Pytest temporary directory.
    manifest :
        YAML content for Bender.yml.
    extra_files :
        Additional files to create (relative to repo root).

    Returns
    -------
    Path
        The repository root directory.
    """
    root = tmp_path / "repo"
    root.mkdir()
    (root / "Bender.yml").write_text(manifest, encoding="utf-8")
    if extra_files:
        for fpath in extra_files:
            f = root / fpath
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"// {fpath}\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# Tests — normal target
# ---------------------------------------------------------------------------


def test_normal_target_retains_authored_order(tmp_path: Path) -> None:
    """Default target sources appear in authored order with SUPPORTED disposition."""
    root = _make_repo(tmp_path, _SIMPLE_BENDER, ["rtl/common.sv", "rtl/cpu.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml")

    assert proposal.manager == "bender"
    assert proposal.target_name == "default"

    stage = proposal.stage_proposals["normal"]
    assert stage.stage == BenderStage.NORMAL
    paths = [sf.path for sf in stage.source_files]
    assert paths == ["rtl/common.sv", "rtl/cpu.sv"]
    assert all(sf.disposition == SourceDisposition.SUPPORTED for sf in stage.source_files)


# ---------------------------------------------------------------------------
# Tests — explicit target with stage-specific groups
# ---------------------------------------------------------------------------


def test_explicit_target_selects_matching_groups(tmp_path: Path) -> None:
    """Explicit target pulls sources from default + matching target groups."""
    root = _make_repo(tmp_path, _SIMPLE_BENDER, ["rtl/common.sv", "rtl/cpu.sv", "rtl/sim.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")

    assert proposal.target_name == "sim"
    normal = proposal.stage_proposals["normal"]
    paths = [sf.path for sf in normal.source_files]
    # Default group + sim-targeted group
    assert paths == ["rtl/common.sv", "rtl/cpu.sv", "rtl/sim.sv"]
    # Defines from the sim group; include_dirs is on the synth group
    assert normal.defines == ("SIM_MODE=1",)


def test_synth_target_maps_to_normal_stage(tmp_path: Path) -> None:
    """A target named 'synth' (not a stage enum) maps to the normal stage."""
    root = _make_repo(tmp_path, _SIMPLE_BENDER, ["rtl/common.sv", "rtl/cpu.sv", "rtl/synth.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="synth")

    # 'synth' is not a BenderStage enum value, so it maps to normal
    assert "normal" in proposal.stage_proposals
    normal = proposal.stage_proposals["normal"]
    paths = [sf.path for sf in normal.source_files]
    assert paths == ["rtl/common.sv", "rtl/cpu.sv", "rtl/synth.sv"]
    assert normal.include_dirs == ("rtl/inc",)
    assert normal.defines == ()


def test_explicit_stage_name_groups_correctly(tmp_path: Path) -> None:
    """Target names matching stage enums create separate stage proposals."""
    root = _make_repo(tmp_path, _MULTI_STAGE_BENDER, [
        "rtl/top.sv", "rtl/synth_pass.sv", "rtl/sim_pass.sv",
    ])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="synthesis")

    # Default group + 'target: synthesis' group apply; 'target: normal' does not
    assert "synthesis" in proposal.stage_proposals
    synth = proposal.stage_proposals["synthesis"]
    assert [sf.path for sf in synth.source_files] == ["rtl/top.sv", "rtl/synth_pass.sv"]
    assert synth.defines == ("SYNTH=1",)


# ---------------------------------------------------------------------------
# Tests — unsupported / dynamic / missing-path dispositions
# ---------------------------------------------------------------------------


def test_missing_source_path_gives_missing_disposition(tmp_path: Path) -> None:
    """A source file that does not exist on disk gets MISSING_PATH disposition."""
    manifest = """package:
  name: gaps
sources:
  - files: [rtl/exists.sv, rtl/missing.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/exists.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml")

    normal = proposal.stage_proposals["normal"]
    assert len(normal.source_files) == 2

    existing = normal.source_files[0]
    assert existing.disposition == SourceDisposition.SUPPORTED
    assert existing.path == "rtl/exists.sv"

    missing = normal.source_files[1]
    assert missing.disposition == SourceDisposition.MISSING_PATH
    assert "does not exist" in missing.reason


def test_dependencies_mark_manifest_as_unsupported(tmp_path: Path) -> None:
    """A manifest with dependencies raises an error (adapter is static only)."""
    manifest = """package:
  name: with_deps
sources:
  - files: [rtl/top.sv]
dependencies:
  other: {git: https://example.invalid/other, version: 1.0}
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    with pytest.raises(ValueError, match="unsupported feature"):
        build_bender_target_proposals(str(root), "Bender.yml")


def test_plugins_mark_manifest_as_unsupported(tmp_path: Path) -> None:
    """A manifest with plugins raises an error."""
    manifest = """package:
  name: with_plugins
sources:
  - files: [rtl/top.sv]
plugins:
  - name: my_plugin
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    with pytest.raises(ValueError, match="unsupported feature"):
        build_bender_target_proposals(str(root), "Bender.yml")


# ---------------------------------------------------------------------------
# Tests — conversion from ManifestProposal
# ---------------------------------------------------------------------------


def test_build_from_manifest_proposal_normal(tmp_path: Path) -> None:
    """Convert a supported ManifestProposal into a single-stage TargetProposal."""
    root = _make_repo(tmp_path, _SIMPLE_BENDER, ["rtl/common.sv", "rtl/cpu.sv", "rtl/sim.sv"])
    manifest_proposal = propose_manifest(str(root), "Bender.yml", target="sim")

    assert manifest_proposal.status == "supported"

    target_proposal = build_from_manifest_proposal(manifest_proposal)

    assert target_proposal.manager == "bender"
    assert target_proposal.target_name == "sim"
    assert len(target_proposal.stage_proposals) == 1
    stage = target_proposal.stage_proposals["normal"]
    assert stage.stage == BenderStage.NORMAL
    assert [sf.path for sf in stage.source_files] == ["rtl/common.sv", "rtl/cpu.sv", "rtl/sim.sv"]
    assert stage.defines == ("SIM_MODE=1",)


def test_build_from_manifest_proposal_duplicate_paths(tmp_path: Path) -> None:
    """Duplicate source paths in a ManifestProposal get UNSUPPORTED disposition."""
    manifest = """package:
  name: dupes
sources:
  - files: [rtl/top.sv, rtl/top.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    manifest_proposal = propose_manifest(str(root), "Bender.yml")

    assert manifest_proposal.status == "supported"
    assert manifest_proposal.duplicate_paths == ("rtl/top.sv",)

    target_proposal = build_from_manifest_proposal(manifest_proposal)
    stage = target_proposal.stage_proposals["normal"]
    # manifest_proposals preserves duplicates in source_files
    assert len(stage.source_files) == 2

    for dup_entry in stage.source_files:
        assert dup_entry.disposition == SourceDisposition.UNSUPPORTED
        assert dup_entry.reason == "duplicate source path"


# ---------------------------------------------------------------------------
# Tests — edge cases
# ---------------------------------------------------------------------------


def test_explicit_target_not_in_manifest_raises(tmp_path: Path) -> None:
    """An explicit target absent from the manifest raises ValueError."""
    root = _make_repo(tmp_path, _SIMPLE_BENDER, ["rtl/common.sv", "rtl/cpu.sv"])
    with pytest.raises(ValueError, match="explicit target"):
        build_bender_target_proposals(str(root), "Bender.yml", target_name="nonexistent")


def test_manifest_without_sources_list_raises(tmp_path: Path) -> None:
    """A Bender.yml without a sources list raises ValueError."""
    root = _make_repo(tmp_path, "package:\n  name: no_sources\n")
    with pytest.raises(ValueError, match="sources"):
        build_bender_target_proposals(str(root), "Bender.yml")


def test_include_dirs_preserved_in_stage(tmp_path: Path) -> None:
    """Include directories from a target group appear in the stage proposal."""
    manifest = """package:
  name: inc_test
sources:
  - target: sim
    files: [rtl/sim.sv]
    include_dirs: [rtl/inc, rtl/inc2]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/sim.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")

    normal = proposal.stage_proposals["normal"]
    assert normal.include_dirs == ("rtl/inc", "rtl/inc2")
