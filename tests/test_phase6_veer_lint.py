"""One real source-to-generated-header lint gate and a tamper refusal."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_discover.core.patch_workspace import source_tree_digest
from processor_discover.core.phase6_agent_isolation import AgentCommandResult
from processor_discover.core.phase6_recipe_producer import EVIDENCE, OUTPUTS, RecipeProductionReport
from processor_discover.core.phase6_veer_lint import validate_veer_eh1_generated


def _case(tmp_path):
    root = tmp_path / "core"
    root.mkdir()
    for name in EVIDENCE:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("selected repository evidence\n")
    (root / "rtl").mkdir()
    (root / "rtl/top.sv").write_text("module veer_wrapper; logic x = `CONFIG_VALUE; endmodule\n")
    (root / "veer.core").write_text(
        "CAPI=2:\nfilesets:\n  rtl:\n    files:\n      - rtl/top.sv\n"
        "targets:\n  lint:\n    toplevel: veer_wrapper\n"
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "pin"], cwd=root, check=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
                              text=True, check=True).stdout.strip()
    stage = tmp_path / "stage"
    generated = stage / "output/generated"
    generated.mkdir(parents=True)
    artifacts = {}
    for name in OUTPUTS:
        data = b"`define CONFIG_VALUE 1'b1\n" if name == "common_defines.vh" else name.encode()
        (generated / name).write_bytes(data)
        artifacts[f"generated/{name}"] = hashlib.sha256(data).hexdigest()
    source_digests = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in EVIDENCE}
    command = AgentCommandResult("success", 0, b"", 0, 0.01, True, ("bwrap",))
    produced = RecipeProductionReport("success", "verified", source_tree_digest(source_digests),
                                      source_digests, artifacts, ("perl",), "/source", {}, command, stage)
    return root, revision, produced, generated


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_real_generated_header_is_linked_to_lint(tmp_path):
    root, revision, produced, _ = _case(tmp_path)
    evidence = validate_veer_eh1_generated(root, revision, produced, timeout_seconds=15)
    assert evidence.outcome == "success"
    assert len(evidence.source_files) == 2 and len(evidence.artifact_digests) == len(OUTPUTS)
    assert evidence.invocation_id and evidence.validation_id


def test_changed_generated_header_blocks_before_lint(tmp_path, monkeypatch):
    root, revision, produced, generated = _case(tmp_path)
    (generated / "common_defines.vh").write_text("`define CONFIG_VALUE 1'b0\n")
    monkeypatch.setattr("processor_discover.core.phase6_veer_lint.run_verilator",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("launched")))
    with pytest.raises(ValueError, match="generated artifact changed"):
        validate_veer_eh1_generated(root, revision, produced)
