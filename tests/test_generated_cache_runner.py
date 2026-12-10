"""A selected generated Verilog lint is reused only with current evidence."""

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import jsonschema

from processor_discover.core.api import DiscoveryReport, RunContext
from processor_discover.core.config_generator import (
    _recheck_generated_cache_before_publication, normalize_generated_config,
)


def test_selected_generated_lint_miss_hit_corruption_and_changed_bytes(tmp_path, monkeypatch):
    source = tmp_path / "source"
    output = tmp_path / "output"
    cache = tmp_path / "cache"
    for path in (source, output, cache):
        path.mkdir()
    (source / "generator.scala").write_text("object Generator {}\n")
    (output / "Core.v").write_text("module Core; endmodule\n")
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "generator.scala"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "fixture"], check=True)
    revision = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"],
                              text=True, capture_output=True, check=True).stdout.strip()
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    policy = {"cache_root": str(cache), "source_root": str(source),
              "source_files": [("Core.v", digest(output / "Core.v"))],
              "input_files": [("generator.scala", digest(source / "generator.scala"))],
              "repository_revision": revision, "tool_versions": {"verilator": "Verilator 5 fixture"},
              "frontend_version": "discover-fixture", "container_version": "image@sha256:fixture",
              "environment_policy": {"id": "fixture-isolated", "network": False},
              "selections": {"variant": 1}, "effective_inputs_status": "supported",
              "lineage_status": "supported"}
    real_run = subprocess.run
    lints = []

    def run(command, **kwargs):
        if command == ["verilator", "--version"]:
            return SimpleNamespace(stdout="Verilator 5 fixture\n", returncode=0)
        if command[0] == "verilator":
            lints.append(command)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return real_run(command, **kwargs)

    monkeypatch.setattr("processor_discover.core.config_generator.subprocess.run", run)
    monkeypatch.setattr("processor_discover.core.config_generator.shutil.which", lambda _: "/fixture/verilator")

    def lint():
        context = RunContext(repo_root=output)
        invocations = []
        config = {"is_simulable": True, "files": ["Core.v"], "top_module": "Core"}
        normalize_generated_config(config, str(output), invocation_sink=invocations,
                                   context=context, phase7_cache=policy)
        return config, context, context.cache["generated_cache_evidence"], invocations

    first, _, evidence, invocations = lint()
    assert first["is_simulable"] and evidence["status"] == "miss_rebuild"
    assert len(lints) == 1 and len(invocations) == 1
    second, context, evidence, invocations = lint()
    assert second["is_simulable"] and evidence["status"] == "verified_hit"
    assert len(lints) == 1 and invocations == []
    report = DiscoveryReport(repo_name="core")
    before = report.to_dict()["report_id"]
    report.cache_evidence = evidence
    data = report.to_dict()
    assert data["report_id"] == before and data["cache_evidence"] == evidence
    schema = json.loads((Path(__file__).parents[1] / "schemas/report-schema-v1.json").read_text())
    jsonschema.validate(data, schema)
    entry = cache / (evidence["cache_key"] + ".entry")
    entry.write_bytes(b"corrupt")
    _, _, evidence, invocations = lint()
    assert evidence["status"] == "corrupt_rebuild" and len(lints) == 2 and len(invocations) == 1
    (output / "Core.v").write_text("module Core; wire changed; endmodule\n")
    _, _, evidence, invocations = lint()
    assert evidence["status"] == "bypassed" and len(lints) == 3 and len(invocations) == 1
    _recheck_generated_cache_before_publication(second, context, policy)
    assert not second["is_simulable"]
    assert context.cache["generated_cache_evidence"]["status"] == "bypassed"

    # A selected source changed during a successful lint cannot be stored or
    # published under its old identity.
    (output / "Core.v").write_text("module Core; endmodule\n")
    for entry in cache.glob("*.entry"):
        entry.unlink()

    def changes_during_lint(command, **kwargs):
        if command == ["verilator", "--version"]:
            return SimpleNamespace(stdout="Verilator 5 fixture\n", returncode=0)
        if command[0] == "verilator":
            (output / "Core.v").write_text("module Core; wire changed; endmodule\n")
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return real_run(command, **kwargs)

    monkeypatch.setattr("processor_discover.core.config_generator.subprocess.run", changes_during_lint)
    changed, _, evidence, _ = lint()
    assert not changed["is_simulable"] and evidence["reason"] == "inputs changed during lint"

    # Exit zero cannot turn a real Verilator error line into a cached success.
    monkeypatch.setattr("processor_discover.core.config_generator.subprocess.run",
                        lambda command, **kwargs: SimpleNamespace(
                            stdout="%Error: bad generated RTL\n", stderr="", returncode=0))
    error_config = {"is_simulable": True, "files": ["Core.v"], "top_module": "Core"}
    normalize_generated_config(error_config, str(output), context=RunContext(repo_root=output))
    assert not error_config["is_simulable"]
