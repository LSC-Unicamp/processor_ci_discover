"""Phase 7B — Target and stage source-discovery adapter tests.

Focused tests covering:
  - Plain-string source order (unconditional, authored order)
  - Explicit target selection (named target controls matching)
  - Target named 'synthesis' without stage label → NORMAL stage
  - Invalid defines / include_dirs → ValueError (fail closed)
  - Missing source path → MISSING_PATH disposition + unusable target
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
# Tests — plain-string order (unconditional, authored order)
# ---------------------------------------------------------------------------


def test_plain_string_sources_always_apply_in_order(tmp_path: Path) -> None:
    """Plain string entries always apply in authored order, regardless of target."""
    manifest = """package:
  name: plain
sources:
  - rtl/a.sv
  - rtl/b.sv
  - target: sim
    files: [rtl/c.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/a.sv", "rtl/b.sv", "rtl/c.sv"])
    # Default target: all plain strings apply
    proposal = build_bender_target_proposals(str(root), "Bender.yml")
    assert proposal.target_name == "default"
    normal = proposal.stage_proposals["normal"]
    paths = [sf.path for sf in normal.source_files]
    assert paths == ["rtl/a.sv", "rtl/b.sv"]

    # Explicit target: plain strings still apply, plus matching group
    proposal2 = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")
    assert proposal2.target_name == "sim"
    normal2 = proposal2.stage_proposals["normal"]
    paths2 = [sf.path for sf in normal2.source_files]
    assert paths2 == ["rtl/a.sv", "rtl/b.sv", "rtl/c.sv"]


def test_plain_string_sources_preserve_order_with_mixed_groups(tmp_path: Path) -> None:
    """Plain strings interspersed with dict groups retain authored order."""
    manifest = """package:
  name: mixed
sources:
  - rtl/top.sv
  - target: sim
    files: [rtl/sim.sv]
  - rtl/bottom.sv
  - files: [rtl/common.sv]
"""
    root = _make_repo(tmp_path, manifest, [
        "rtl/top.sv", "rtl/bottom.sv", "rtl/sim.sv", "rtl/common.sv",
    ])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")
    normal = proposal.stage_proposals["normal"]
    paths = [sf.path for sf in normal.source_files]
    # Plain strings + sim-targeted group + default group, all in order
    assert paths == ["rtl/top.sv", "rtl/sim.sv", "rtl/bottom.sv", "rtl/common.sv"]


# ---------------------------------------------------------------------------
# Tests — explicit target selection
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


def test_non_matching_target_excludes_groups(tmp_path: Path) -> None:
    """A target that does not match any group only gets default sources."""
    manifest = """package:
  name: nomatch
sources:
  - rtl/top.sv
  - target: sim
    files: [rtl/sim.sv]
  - target: synth
    files: [rtl/synth.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv", "rtl/sim.sv", "rtl/synth.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")
    normal = proposal.stage_proposals["normal"]
    paths = [sf.path for sf in normal.source_files]
    assert paths == ["rtl/top.sv", "rtl/sim.sv"]
    assert "synth" not in [sf.path for sf in normal.source_files]


# ---------------------------------------------------------------------------
# Tests — target named 'synthesis' without stage label → NORMAL stage
# ---------------------------------------------------------------------------


def test_target_named_synthesis_without_stage_goes_to_normal(tmp_path: Path) -> None:
    """A target named 'synthesis' without an independent stage label
    must NOT create a synthesis stage — it goes to NORMAL.
    """
    root = _make_repo(tmp_path, _MULTI_STAGE_BENDER, [
        "rtl/top.sv", "rtl/synth_pass.sv", "rtl/sim_pass.sv",
    ])
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="synthesis")

    # Only NORMAL stage exists — no synthesis stage inferred from target name
    assert "normal" in proposal.stage_proposals
    assert "synthesis" not in proposal.stage_proposals

    normal = proposal.stage_proposals["normal"]
    assert normal.stage == BenderStage.NORMAL
    paths = [sf.path for sf in normal.source_files]
    # Default group + target:synthesis group apply (target matches)
    assert paths == ["rtl/top.sv", "rtl/synth_pass.sv"]
    assert normal.defines == ("SYNTH=1",)
    # target:normal group does NOT apply
    assert "rtl/sim_pass.sv" not in paths


# ---------------------------------------------------------------------------
# Tests — invalid defines / include_dirs fail closed
# ---------------------------------------------------------------------------


def test_invalid_defines_raises_value_error(tmp_path: Path) -> None:
    """Invalid defines (not dict or list of strings) raises ValueError."""
    manifest = """package:
  name: bad_defines
sources:
  - target: sim
    files: [rtl/sim.sv]
    defines: "not_a_dict_or_list"
"""
    root = _make_repo(tmp_path, manifest, ["rtl/sim.sv"])
    with pytest.raises(ValueError, match="defines must be a mapping or list"):
        build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")


def test_invalid_include_dirs_raises_value_error(tmp_path: Path) -> None:
    """Invalid include_dirs (not a list of strings) raises ValueError."""
    manifest = """package:
  name: bad_includes
sources:
  - target: sim
    files: [rtl/sim.sv]
    include_dirs: "not_a_list"
"""
    root = _make_repo(tmp_path, manifest, ["rtl/sim.sv"])
    with pytest.raises(ValueError, match="include_dirs must be a list"):
        build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")


# ---------------------------------------------------------------------------
# Tests — missing-path unusable disposition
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


def test_missing_source_makes_target_unusable(tmp_path: Path) -> None:
    """When any source file is missing, the target proposal is unusable."""
    manifest = """package:
  name: gaps
sources:
  - files: [rtl/exists.sv, rtl/missing.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/exists.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml")

    assert proposal.unusable is True


def test_all_sources_present_makes_target_usable(tmp_path: Path) -> None:
    """When all source files exist, the target proposal is usable."""
    manifest = """package:
  name: complete
sources:
  - files: [rtl/a.sv, rtl/b.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/a.sv", "rtl/b.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml")

    assert proposal.unusable is False


# ---------------------------------------------------------------------------
# Tests — unsupported / dynamic / missing-path dispositions
# ---------------------------------------------------------------------------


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
    assert target_proposal.unusable is True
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
    (root / "rtl/inc").mkdir()
    (root / "rtl/inc2").mkdir()
    proposal = build_bender_target_proposals(str(root), "Bender.yml", target_name="sim")

    normal = proposal.stage_proposals["normal"]
    assert normal.include_dirs == ("rtl/inc", "rtl/inc2")


def test_missing_include_directory_is_not_usable(tmp_path: Path) -> None:
    manifest = """package:
  name: missing_include
sources:
  - files: [rtl/top.sv]
    include_dirs: [rtl/missing]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    with pytest.raises(ValueError, match="include directory does not exist"):
        build_bender_target_proposals(str(root), "Bender.yml")


def test_unsupported_target_expression_fails_closed(tmp_path: Path) -> None:
    manifest = """package:
  name: expression
sources:
  - target: "sim | synthesis"
    files: [rtl/top.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    with pytest.raises(ValueError, match="unsupported Bender target expression"):
        build_bender_target_proposals(str(root), "Bender.yml")


def test_target_without_selected_sources_is_unusable(tmp_path: Path) -> None:
    manifest = """package:
  name: no_default
sources:
  - target: sim
    files: [rtl/top.sv]
"""
    root = _make_repo(tmp_path, manifest, ["rtl/top.sv"])
    proposal = build_bender_target_proposals(str(root), "Bender.yml")
    assert proposal.unusable is True
    assert proposal.stage_proposals == {}
