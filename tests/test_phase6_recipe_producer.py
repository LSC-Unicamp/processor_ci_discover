"""Focused repository recipe boundary checks."""
import hashlib
from pathlib import Path

import pytest

contracts = pytest.importorskip("processor_ci_configuration_contracts")

from processor_discover.core.phase6_agent_isolation import AgentCommandResult
from processor_discover.core.phase6_recipe_producer import (
    EVIDENCE, OUTPUTS, _selected_source, produce_veer_eh1_recipe,
)


def _fixture(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    data = {
        "README.md": "Run $RV_ROOT/configs/veer.config with -target=name; `default` is available.\n",
        "tools/Makefile": "VEER_CONFIG = ${RV_ROOT}/configs/veer.config\ntarget = default\n",
        "configs/veer.config": 'my $target = "default";\nGetOptions("target=s" => \\$target);\n',
        "tools/JSON.pm": "package JSON;\n",
        "tools/picmap": "#!/usr/bin/perl\n",
        "tools/unrollforverilator": "#!/usr/bin/perl\n",
    }
    for name, content in data.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    manifest, _ = _selected_source(root)
    proposal = {"action": {"type": "preparation_recipe",
                           "argv": ["/usr/bin/perl", "/source/configs/veer.config", "-target=default"],
                           "workdir": ".", "env": {"RV_ROOT": "/source", "BUILD_PATH": "/scratch/generated"}},
                "input_digests": {"source_input": contracts.compute_input_digest(manifest)}}
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, scratch, proposal


def _parent_fixture(tmp_path):
    """Create a repo with the six evidence files plus one extra parent file (design/veer.sv).

    Returns (root, scratch, proposal_with_parent_digest, parent_digest_map) where
    parent_digest_map contains one entry: {"design/veer.sv": sha256_hex}.
    """
    root = tmp_path / "repo"
    root.mkdir()
    data = {
        "README.md": "Run $RV_ROOT/configs/veer.config with -target=name; `default` is available.\n",
        "tools/Makefile": "VEER_CONFIG = ${RV_ROOT}/configs/veer.config\ntarget = default\n",
        "configs/veer.config": 'my $target = "default";\nGetOptions("target=s" => \\$target);\n',
        "tools/JSON.pm": "package JSON;\n",
        "tools/picmap": "#!/usr/bin/perl\n",
        "tools/unrollforverilator": "#!/usr/bin/perl\n",
        "design/veer.sv": "module veer; // parent RTL\nendmodule\n",
    }
    for name, content in data.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    manifest, _ = _selected_source(root)
    # Build parent_digests from the single design/veer.sv entry
    veer_data = (root / "design/veer.sv").read_bytes()
    veer_sha = hashlib.sha256(veer_data).hexdigest()
    parent_digests = {"design/veer.sv": veer_sha}
    # The proposal source_input must match compute_input_digest(parent_digests)
    proposal = {"action": {"type": "preparation_recipe",
                           "argv": ["/usr/bin/perl", "/source/configs/veer.config", "-target=default"],
                           "workdir": ".", "env": {"RV_ROOT": "/source", "BUILD_PATH": "/scratch/generated"}},
                "input_digests": {"source_input": contracts.compute_input_digest(parent_digests)}}
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, scratch, proposal, parent_digests


def test_rejects_unpinned_or_agent_changed_command_before_launch(tmp_path, monkeypatch):
    root, scratch, proposal = _fixture(tmp_path)
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched")))
    proposal["action"]["argv"][-1] = "-target=high_perf"
    result = produce_veer_eh1_recipe(proposal, root, scratch, runtime_files=[], runtime_dirs=[])
    assert result.outcome == "blocked" and not result.artifact_digests
    proposal["action"]["argv"][-1] = "-target=default"
    (root / "README.md").write_text("changed")
    result = produce_veer_eh1_recipe(proposal, root, scratch, runtime_files=[], runtime_dirs=[])
    assert result.outcome == "blocked" and "digest" in result.reason


def test_rejects_broad_host_directory_mount(tmp_path, monkeypatch):
    root, scratch, proposal = _fixture(tmp_path)
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched")))
    result = produce_veer_eh1_recipe(proposal, root, scratch, runtime_files=[],
                                     runtime_dirs=[tmp_path])
    assert result.outcome == "blocked" and "Perl library" in result.reason


def test_success_requires_all_regular_outputs_and_preserves_verified_stage(tmp_path, monkeypatch):
    root, scratch, proposal = _fixture(tmp_path)
    def fake_run(argv, source, output, **kwargs):
        assert tuple(argv) == tuple(proposal["action"]["argv"])
        assert kwargs["trusted_env"]["RV_ROOT"] == "/source"
        assert kwargs["trusted_env"]["BUILD_PATH"] == "/scratch/generated"
        for name in OUTPUTS:
            (output / "generated" / name).write_bytes(name.encode())
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap",))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)
    result = produce_veer_eh1_recipe(proposal, root, scratch, runtime_files=[], runtime_dirs=[])
    assert result.outcome == "success" and result.stage is not None
    assert set(result.artifact_digests) == {f"generated/{name}" for name in OUTPUTS}
    assert set(result.source_files) == set(EVIDENCE)
    assert (result.stage / "output" / "generated" / "common_defines.vh").is_file()


def test_symlink_output_rejected_with_command_evidence(tmp_path, monkeypatch):
    root, scratch, proposal = _fixture(tmp_path)
    def fake_run(argv, source, output, **kwargs):
        (output / "generated" / OUTPUTS[0]).symlink_to(root / "README.md")
        return AgentCommandResult("success", 0, b"ran", 3, 0.01, True, ("bwrap",))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)
    result = produce_veer_eh1_recipe(proposal, root, scratch, runtime_files=[], runtime_dirs=[])
    assert result.outcome == "failure" and result.command.output == b"ran"
    assert not result.artifact_digests and result.stage is None
    assert not list(scratch.iterdir())


# ── parent_source_digests focused tests ──────────────────────────────────

def test_parent_digest_single_veer_passes_preflight(tmp_path, monkeypatch):
    """Real shape: one design/veer.sv parent digest + six independent recipe files."""
    root, scratch, proposal, parent_digests = _parent_fixture(tmp_path)

    def fake_run(argv, source, output, **kwargs):
        for name in OUTPUTS:
            (output / "generated" / name).write_bytes(name.encode())
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap",))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "success"
    assert result.stage is not None
    assert set(result.artifact_digests) == {f"generated/{name}" for name in OUTPUTS}
    assert set(result.source_files) == set(EVIDENCE)
    assert result.source_digest is not None


def test_parent_digest_changed_parent_file_blocks_before_sandbox(tmp_path, monkeypatch):
    """A changed parent file (design/veer.sv) must block before sandbox launch."""
    root, scratch, proposal, parent_digests = _parent_fixture(tmp_path)

    # Tamper with the parent file
    (root / "design/veer.sv").write_text("module veer; // TAMPERED\nendmodule\n")

    def fake_run(*a, **k):
        raise AssertionError("should not reach sandbox")
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "blocked"
    assert "digest mismatch" in result.reason or "hash mismatch" in result.reason


def test_parent_digest_changed_recipe_file_blocks_before_sandbox(tmp_path, monkeypatch):
    """A changed recipe evidence file must block before sandbox launch."""
    root, scratch, proposal, parent_digests = _parent_fixture(tmp_path)

    # Tamper with a recipe evidence file
    (root / "README.md").write_text("tampered content\n")

    def fake_run(*a, **k):
        raise AssertionError("should not reach sandbox")
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "blocked"


def test_parent_digest_malformed_map_blocks(tmp_path, monkeypatch):
    """Malformed parent digest maps must block: bad digest, bad path, empty map, etc."""
    root, scratch, proposal, _ = _parent_fixture(tmp_path)

    def fake_run(*a, **k):
        raise AssertionError("should not reach sandbox")
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    # 1. Empty map
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={},
    )
    assert result.outcome == "blocked" and "nonempty" in result.reason

    # 2. Invalid digest format (uppercase)
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"design/veer.sv": "A" * 64},
    )
    assert result.outcome == "blocked"

    # 3. Invalid digest format (too short)
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"design/veer.sv": "ab" * 30},
    )
    assert result.outcome == "blocked"

    # 4. Path escape attempt
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"../etc/passwd": "a" * 64},
    )
    assert result.outcome == "blocked"

    # 5. Absolute path
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"/etc/passwd": "a" * 64},
    )
    assert result.outcome == "blocked"

    # 6. Non-existent path
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"design/nonexistent.sv": "a" * 64},
    )
    assert result.outcome == "blocked"

    # 7. Wrong digest for existing file
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests={"design/veer.sv": "b" * 64},
    )
    assert result.outcome == "blocked"
    assert "mismatch" in result.reason


def test_parent_digest_symlink_blocks(tmp_path, monkeypatch):
    """A symlinked parent file must block."""
    root, scratch, proposal, _ = _parent_fixture(tmp_path)

    # Create a symlink at the parent path
    veer_path = root / "design/veer.sv"
    veer_path.unlink()
    veer_path.symlink_to(root / "README.md")

    # Use a valid-looking digest (it won't matter because the symlink check
    # happens before the hash check).
    parent_digests = {"design/veer.sv": "a" * 64}

    def fake_run(*a, **k):
        raise AssertionError("should not reach sandbox")
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "blocked"
    assert "symlink" in result.reason


def test_parent_digest_preserves_existing_six_file_behavior(tmp_path, monkeypatch):
    """When parent_source_digests is absent, existing six-file pin still works."""
    root, scratch, proposal = _fixture(tmp_path)

    def fake_run(argv, source, output, **kwargs):
        for name in OUTPUTS:
            (output / "generated" / name).write_bytes(name.encode())
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap",))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    # No parent_source_digests — should use the old six-file pin
    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
    )
    assert result.outcome == "success"
    assert set(result.source_files) == set(EVIDENCE)


def test_parent_digest_wrong_source_input_blocks(tmp_path, monkeypatch):
    """A proposal with source_input that doesn't match parent_digests must block."""
    root, scratch, proposal, parent_digests = _parent_fixture(tmp_path)

    # Override source_input to something else (e.g., the old six-file digest)
    manifest, _ = _selected_source(root)
    proposal["input_digests"]["source_input"] = contracts.compute_input_digest(manifest)

    def fake_run(*a, **k):
        raise AssertionError("should not reach sandbox")
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "blocked"
    assert "source_input" in result.reason


def test_parent_digest_still_hashes_six_recipe_files(tmp_path, monkeypatch):
    """Even with parent_source_digests, the six recipe files are still independently read and hashed."""
    root, scratch, proposal, parent_digests = _parent_fixture(tmp_path)

    def fake_run(argv, source, output, **kwargs):
        for name in OUTPUTS:
            (output / "generated" / name).write_bytes(name.encode())
        return AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap",))
    monkeypatch.setattr("processor_discover.core.phase6_recipe_producer.run_agent_proposal", fake_run)

    result = produce_veer_eh1_recipe(
        proposal, root, scratch, runtime_files=[], runtime_dirs=[],
        parent_source_digests=parent_digests,
    )
    assert result.outcome == "success"
    # source_files should still contain the six recipe evidence digests
    assert set(result.source_files) == set(EVIDENCE)
    assert len(result.source_files) == 6
