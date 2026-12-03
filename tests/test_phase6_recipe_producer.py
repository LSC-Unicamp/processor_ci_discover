"""Focused repository recipe boundary checks."""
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
