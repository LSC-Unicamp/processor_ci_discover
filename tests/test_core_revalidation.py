"""Immutable neutral job replay on a later source commit."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from processor_discover.reporting import revalidation


CORE = """CAPI=2:
name: local:test:cpu:1
filesets:
  rtl:
    files: [cpu.v]
    file_type: verilogSource
targets:
  default:
    filesets: [rtl]
"""


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


def _commit(root: Path, message: str) -> str:
    _git(root, "add", ".")
    _git(root, "-c", "user.name=ProcessorCI", "-c", "user.email=ci@example.invalid",
         "commit", "-m", message)
    return _git(root, "rev-parse", "HEAD")


def _inputs(tmp_path: Path) -> tuple[Path, Path, Path, str, bytes]:
    root = tmp_path / "checkout"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "cpu.core").write_text(CORE, encoding="utf-8")
    (root / "cpu.v").write_text("module cpu; endmodule\n", encoding="utf-8")
    old_revision = _commit(root, "old source")
    config = {
        "kind": "core-config", "schema_version": "1.1.0", "config_key": "cpu",
        "name": "cpu", "folder": "cpu", "repository": "https://example.invalid/cpu",
        "source_sets": {"files": ["cpu.v"], "include_dirs": []},
        "elaboration": {"top": "cpu"},
        "tool_options": {"simulation": {"defines": [], "flags": {"verilator": []}}},
    }
    config_path = tmp_path / "core.json"
    config_bytes = (json.dumps(config, indent=2) + "\n").encode()
    config_path.write_bytes(config_bytes)
    report = {
        "final_status": "success", "source_pin_reusable": True,
        "source_dirty": False, "source_revision": old_revision,
        "repository_url": config["repository"],
        "canonical_config_artifact": {"sha256": hashlib.sha256(config_bytes).hexdigest()},
        "manifest_selection": {"manager": "fusesoc", "target": "default",
                               "manifest_path": "cpu.core", "source_files": ["cpu.v"],
                               "include_dirs": [], "defines": []},
        "successful_candidate": {"status": "compilation_success", "top_module": "cpu",
                                 "files": ["cpu.v"], "include_dirs": [],
                                 "invocations": [{"command": "verilator", "outcome": "success",
                                                  "argv": ["verilator", "--lint-only",
                                                           "--top-module", "cpu", "cpu.v"],
                                                  "source_files": ["cpu.v"],
                                                  "include_dirs": [], "invocation_id": "prior-job"}]},
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    return root, config_path, report_path, old_revision, config_bytes


def test_new_commit_replays_exact_job_and_preserves_prior_config(tmp_path, monkeypatch):
    root, config, report, old_revision, config_bytes = _inputs(tmp_path)
    (root / "cpu.v").write_text("module cpu; endmodule\n// new revision\n", encoding="utf-8")
    new_revision = _commit(root, "new source")
    calls = []
    monkeypatch.setattr(revalidation, "_run", lambda argv, cwd, timeout: (
        calls.append((argv, cwd, timeout)) or 0, "lint passed\n"))
    result = revalidation.revalidate_core(config, report, root, tmp_path / "receipt")
    receipt = json.loads(Path(result["receipt_path"]).read_text())
    assert result["status"] == receipt["status"] == "validated"
    assert (result["prior_source_revision"], result["new_source_revision"]) == (
        old_revision, new_revision)
    assert receipt["config_sha256"] == hashlib.sha256(config_bytes).hexdigest()
    assert receipt["source_digests"]["cpu.v"] == hashlib.sha256((root / "cpu.v").read_bytes()).hexdigest()
    assert calls == [(["verilator", "--lint-only", "--top-module", "cpu", "cpu.v"],
                      str(root), 60)]
    assert config.read_bytes() == config_bytes


def test_new_manifest_closure_and_changed_config_fail_before_frontend(tmp_path, monkeypatch):
    root, config, report, _, config_bytes = _inputs(tmp_path)
    monkeypatch.setattr(revalidation, "_run", lambda *args, **kwargs: pytest.fail("frontend launched"))
    config.write_bytes(config_bytes + b"\n")
    with pytest.raises(ValueError, match="does not pin"):
        revalidation.revalidate_core(config, report, root, tmp_path / "receipt")
    config.write_bytes(config_bytes)
    (root / "other.v").write_text("module cpu; endmodule\n", encoding="utf-8")
    (root / "cpu.core").write_text(CORE.replace("[cpu.v]", "[other.v]"), encoding="utf-8")
    _commit(root, "changed default fileset")
    with pytest.raises(ValueError, match="closure differs"):
        revalidation.revalidate_core(config, report, root, tmp_path / "receipt")
    assert not (tmp_path / "receipt" / "receipt.json").exists()


def test_frontend_failure_retains_receipt_without_validating(tmp_path, monkeypatch):
    root, config, report, _, _ = _inputs(tmp_path)
    monkeypatch.setattr(revalidation, "_run", lambda *args, **kwargs: (1, "%Error: source rejected\n"))
    result = revalidation.revalidate_core(config, report, root, tmp_path / "failed")
    receipt = json.loads(Path(result["receipt_path"]).read_text())
    assert result["status"] == receipt["status"] == "blocked"
    assert receipt["frontend"]["exit_code"] == 1
    assert "%Error" in Path(result["log_path"]).read_text()
