"""Exercise the actual sandbox with a staged Chisel style output."""

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import run_preparation_command
from processor_discover.generation.preparation_isolation import digest_preparation_artifact
from processor_discover.generation.preparation_isolation import build_preparation_sandbox_argv


def test_staged_output_and_outside_write(tmp_path):
    repo = tmp_path / "repo"
    config = tmp_path / "config"
    stage = tmp_path / "scratch"
    build = stage / "nested"
    for root in (repo, config, build):
        root.mkdir(parents=True)
    result = run_preparation_command(
        ["/bin/sh", "-c", f"printf 'module Cpu; endmodule\\n' > Cpu.v; printf bad > {repo / 'outside'}"],
        repo, config, stage, work_dir=build,
        timeout_seconds=3, output_limit_bytes=1024,
    )
    if not result.sandbox_started:
        import pytest
        pytest.skip("Bubblewrap runtime unavailable or user namespaces blocked")
    assert result.outcome == "failure"
    assert (build / "Cpu.v").read_text() == "module Cpu; endmodule\n"
    assert not (repo / "outside").exists()
    assert digest_preparation_artifact(stage, Path("nested/Cpu.v"), max_bytes=16 * 1024 * 1024)


def test_work_dir_rejects_symlink_escape(tmp_path):
    import pytest

    repo = tmp_path / "repo"
    config = tmp_path / "config"
    stage = tmp_path / "scratch"
    for root in (repo, config, stage):
        root.mkdir()
    (stage / "escape").symlink_to(repo, target_is_directory=True)
    with pytest.raises(ValueError):
        build_preparation_sandbox_argv(
            ["/bin/true"], repo, config, stage,
            work_dir=stage / "escape", bwrap_path="/usr/bin/bwrap",
        )


@pytest.mark.parametrize("output_exists", [True, False])
def test_chisel_staged_output_lints_after_denied_outside_write(tmp_path, output_exists):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "Top.scala"
    source.write_text("object Top\n")
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / "output"
    if output_exists:
        output.mkdir()
        published = output / "config.json"
        published.write_text('{"prior": true}\n')
        published_bytes = published.read_bytes()
    outside = tmp_path / "outside"

    def generate(directory, name, invocation_evidence=None, execution_runner=None):
        assert directory != str(repo)
        assert execution_runner is not None
        commands = [
            ["/bin/sh", "-c", f"printf 'module Cpu; endmodule\\n' > Cpu.v; printf bad > {outside}"],
            ["/bin/sh", "-c", "printf 'module Cpu; endmodule\\n' > Cpu.v"],
        ]
        for argv in commands:
            result = execution_runner(argv, directory, 3)
            if not result.sandbox_started:
                pytest.skip("Bubblewrap runtime unavailable or user namespaces blocked")
            invocation_evidence.append({
                "command": "sbt", "argv": argv, "cwd": directory,
                "input_files": ["Top.scala"], "raw_log": result.output.decode("utf-8", "replace"),
                "exit_code": result.exit_code, "outcome": result.outcome,
                "reason": "controlled fixture producer",
                "isolation_mode": "bubblewrap",
            })
        assert [e["outcome"] for e in invocation_evidence] == ["failure", "success"]
        return {"name": name, "folder": name, "files": ["Cpu.v"],
                "source_files": ["Top.scala"], "top_module": "Cpu", "is_simulable": True}

    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate):
        config = generate_processor_config(
            "https://example.invalid/repo", str(output), local_repo=str(repo),
            core_name="repo", add_to_config=False,
        )

    report = json.loads((output / "discovery" / "repo" / "report.json").read_text())
    assert config["discovery"]["has_successful_candidate"] is True
    assert [i["command"] for i in report["candidates"][0]["invocations"]] == ["sbt", "sbt", "verilator"]
    assert [i["isolation_mode"] for i in report["candidates"][0]["invocations"][:2]] == ["bubblewrap", "bubblewrap"]
    assert report["provenance"]["tool_versions"]["sbt"] == "unavailable"
    assert report["candidates"][0]["invocations"][1]["artifact_digests"]["Cpu.v"] == hashlib.sha256((repo / "Cpu.v").read_bytes()).hexdigest()
    assert not outside.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_digest
    if output_exists:
        assert published.read_bytes() == published_bytes
