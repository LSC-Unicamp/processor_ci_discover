"""Phase 2A FuseSoC preparation command evidence producer contract."""

import os
from dataclasses import dataclass
from unittest.mock import patch

from processor_discover.core.config_generator import (
    _find_and_log_files, _handle_dependency_manager, _read_fusesoc_flist,
)

EDAM_CAP = 4 * 1024 * 1024  # 4 MiB


def _core_manifest(tmp_path, name="demo", toplevel="demo_top"):
    """Write a minimal CAPI 2 .core manifest."""
    (tmp_path / "demo.core").write_text(
        f"CAPI=2:\n---\nname: {name}\n"
        f"targets:\n"
        f"  default:\n"
        f"    toplevel: {toplevel}\n"
    )


def _mock_fusesoc_path():
    """Return a patch for shutil.which that resolves fusesoc."""
    return patch(
        "processor_discover.core.config_generator.shutil.which",
        side_effect=lambda cmd: "/usr/bin/fusesoc" if cmd == "fusesoc" else None,
    )


@dataclass(frozen=True, slots=True, order=False, eq=True)
class _FakePrepResult:
    """Minimal stand-in for PreparationCommandResult used by tests."""
    outcome: str = "success"
    exit_code: int | None = 0
    output: bytes = b""
    output_bytes_seen: int = 0
    elapsed_seconds: float = 0.0
    sandbox_started: bool = True
    argv: tuple[str, ...] = ()


def _make_fake_run_factory(tmp_repo):
    """Return a side-effect function that simulates FuseSoC via prep runner."""
    captured_argv: list[list[str]] = []

    def fake_run_preparation_command(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        captured_argv.append(list(inner_argv))
        assert str(repo_root) == str(config_root) == str(tmp_repo)
        assert str(scratch_root) == inner_argv[inner_argv.index("--work-root") + 1]
        assert timeout_seconds == 120.0
        assert output_limit_bytes == 1024 * 1024

        # Determine what kind of result to return
        if any("fail" in str(a).lower() for a in inner_argv):
            return _FakePrepResult(
                outcome="failure",
                exit_code=7,
                output=b"setup failed\n",
                elapsed_seconds=0.01,
                argv=tuple(inner_argv),
            )

        # Simulate successful setup that creates an EDAM with source files
        work_dir_arg = None
        for i, a in enumerate(inner_argv):
            if a == "--work-root" and i + 1 < len(inner_argv):
                work_dir_arg = inner_argv[i + 1]
                break

        edam_output = ""
        if work_dir_arg:
            import yaml
            source_paths = [tmp_repo / "src" / "alu.sv", tmp_repo / "src" / "ctrl.v"]
            for source_path in source_paths:
                source_path.parent.mkdir(parents=True, exist_ok=True)
                source_path.write_text("module m; endmodule\n")
            edam = {
                "files": [
                    {"name": os.path.relpath(source_paths[0], work_dir_arg), "file_type": "systemVerilogSource"},
                    {"name": os.path.relpath(source_paths[1], work_dir_arg), "file_type": "verilogSource"},
                    {"name": "doc/readme.txt", "file_type": "other"},
                ]
            }
            edam_path = os.path.join(work_dir_arg, "output.eda.yml")
            os.makedirs(os.path.dirname(edam_path), exist_ok=True)
            with open(edam_path, "w") as f:
                yaml.dump(edam, f)
            edam_output = "fusesoc setup complete\n"

        return _FakePrepResult(
            outcome="success",
            exit_code=0,
            output=edam_output.encode("utf-8"),
            output_bytes_seen=len(edam_output.encode("utf-8")),
            elapsed_seconds=0.02,
            argv=("/usr/bin/bwrap", "--", *inner_argv),
        )

    return fake_run_preparation_command, captured_argv


def test_fusesoc_success_captures_exact_argv_target_core_and_preserves_flist(tmp_path):
    _core_manifest(tmp_path)
    evidence = []

    fake_run, captured_argv = _make_fake_run_factory(tmp_path)

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run,
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence
            )

    assert result is True
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["exit_code"] == 0
    assert rec["outcome"] == "success"
    assert rec["reason"] == ""
    assert rec["input_files"] == ["demo.core"]
    assert rec["cwd"] is None
    assert rec["argv"] == captured_argv[0]
    assert "demo" in rec["argv"]
    assert "--target" in rec["argv"]
    assert "default" in rec["argv"]
    assert "setup complete" in rec["raw_log"]
    assert rec["elapsed_seconds"] >= 0
    assert rec["output_bytes_seen"] == len(b"fusesoc setup complete\n")
    assert rec["output_limit_bytes"] == 1024 * 1024
    assert (tmp_path / ".fusesoc_flist").exists()
    flist_content = (tmp_path / ".fusesoc_flist").read_text()
    assert _read_fusesoc_flist(str(tmp_path), rec["artifact_digests"][".fusesoc_flist"]) == flist_content.splitlines()
    assert "alu.sv" in flist_content
    assert "ctrl.v" in flist_content
    assert all(line.startswith(str(tmp_path)) for line in flist_content.splitlines())


def test_fusesoc_nonzero_exit_records_failure_and_returns_false(tmp_path):
    _core_manifest(tmp_path)
    evidence = []

    def fake_run(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        return _FakePrepResult(
            outcome="failure",
            exit_code=1,
            output=b"error: target not found\n",
            elapsed_seconds=0.01,
            argv=tuple(inner_argv),
        )

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run,
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence
            )

    assert result is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["exit_code"] == 1
    assert rec["outcome"] == "failure"
    assert "non-zero" in rec["reason"].lower()
    assert "target not found" in rec["raw_log"]
    assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_timeout_records_timeout_with_partial_bytes(tmp_path):
    _core_manifest(tmp_path)
    evidence = []

    def fake_run(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        return _FakePrepResult(
            outcome="timeout",
            exit_code=None,
            output=b"progressing...\nstalled\n",
            elapsed_seconds=120.0,
            argv=tuple(inner_argv),
        )

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run,
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence
            )

    assert result is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["exit_code"] is None
    assert rec["outcome"] == "timeout"
    assert "timed out" in rec["reason"].lower()
    assert "progressing" in rec["raw_log"]
    assert "stalled" in rec["raw_log"]
    assert rec["elapsed_seconds"] >= 0
    assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_unavailable_core_name_records_unavailable(tmp_path):
    """When the core file has no name field, record unavailable."""
    (tmp_path / "demo.core").write_text("CAPI=2:\n---\n")
    evidence = []

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=AssertionError("should not run prep command when unavailable"),
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence
            )

    assert result is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["argv"] == []
    assert rec["exit_code"] is None
    assert rec["outcome"] == "unavailable"
    assert "core VLNV name" in rec["reason"]
    assert "elapsed_seconds" not in rec


def test_fusesoc_blocked_and_output_limit_fail_closed(tmp_path):
    _core_manifest(tmp_path)
    for outcome, expected, reason in (
        ("blocked", "unavailable", "sandbox blocked"),
        ("output_limit", "output_limit", "output limit"),
    ):
        evidence = []
        inner_calls = []

        def fake_run(inner_argv, **kwargs):
            inner_calls.append(list(inner_argv))
            return _FakePrepResult(
                outcome=outcome, exit_code=None, output=b"partial log",
                output_bytes_seen=1024 * 1024 + 1,
                elapsed_seconds=0.2,
                sandbox_started=outcome != "blocked",
                argv=("/usr/bin/bwrap", "--", *inner_argv),
            )

        with _mock_fusesoc_path(), patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run,
        ):
            assert _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence,
            ) is False

        assert len(inner_calls) == len(evidence) == 1
        rec = evidence[0]
        assert rec["argv"] == inner_calls[0]
        assert rec["outcome"] == expected
        assert reason in rec["reason"]
        assert rec["exit_code"] is None
        assert rec["output_truncated"] is (outcome == "output_limit")
        assert rec["output_bytes_seen"] == 1024 * 1024 + 1
        assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_symlinked_edam_rejected(tmp_path):
    """When the EDAM file is a symlink, artifact validation must fail."""
    _core_manifest(tmp_path)
    evidence = []

    def fake_run_symlink(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        captured_argv.append(list(inner_argv))
        work_dir_arg = None
        for i, a in enumerate(inner_argv):
            if a == "--work-root" and i + 1 < len(inner_argv):
                work_dir_arg = inner_argv[i + 1]
                break

        if work_dir_arg:
            import yaml
            # Create a real EDAM file outside work, then symlink into work
            real_edam = tmp_path / "_real_edam.eda.yml"
            real_edam.write_text(yaml.dump({"files": []}))
            edam_path = os.path.join(work_dir_arg, "output.eda.yml")
            os.makedirs(work_dir_arg, exist_ok=True)
            os.symlink(str(real_edam), edam_path)

        return _FakePrepResult(
            outcome="success",
            exit_code=0,
            output=b"setup complete\n",
            output_bytes_seen=len(b"setup complete\n"),
            elapsed_seconds=0.02,
            argv=("/usr/bin/bwrap", "--", *inner_argv),
        )

    captured_argv: list[list[str]] = []

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run_symlink,
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence,
            )

    assert result is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["exit_code"] == 0
    assert rec["outcome"] == "failure"
    assert rec["reason"] == "fusesoc EDAM artifact rejected"
    assert "setup complete" in rec["raw_log"]
    assert rec["argv"] == captured_argv[0]
    assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_over_cap_edam_rejected(tmp_path):
    """When the EDAM file exceeds 4 MiB, artifact validation must fail."""
    _core_manifest(tmp_path)
    evidence = []

    def fake_run_overcap(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        captured_argv.append(list(inner_argv))
        work_dir_arg = None
        for i, a in enumerate(inner_argv):
            if a == "--work-root" and i + 1 < len(inner_argv):
                work_dir_arg = inner_argv[i + 1]
                break

        if work_dir_arg:
            # The digest helper must reject the byte count before YAML parsing.
            edam_path = os.path.join(work_dir_arg, "output.eda.yml")
            os.makedirs(work_dir_arg, exist_ok=True)
            with open(edam_path, "wb") as f:
                f.write(b"A" * (EDAM_CAP + 1))

        return _FakePrepResult(
            outcome="success",
            exit_code=0,
            output=b"setup complete\n",
            output_bytes_seen=len(b"setup complete\n"),
            elapsed_seconds=0.02,
            argv=("/usr/bin/bwrap", "--", *inner_argv),
        )

    captured_argv: list[list[str]] = []

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run_overcap,
        ):
            result = _handle_dependency_manager(
                str(tmp_path), "demo", invocation_evidence=evidence,
            )

    assert result is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["command"] == "fusesoc"
    assert rec["exit_code"] == 0
    assert rec["outcome"] == "failure"
    assert rec["reason"] == "fusesoc EDAM artifact rejected"
    assert "setup complete" in rec["raw_log"]
    assert rec["argv"] == captured_argv[0]
    assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_scratch_generated_source_is_not_published(tmp_path):
    """A source in disposable work cannot become a dead file-list path."""
    _core_manifest(tmp_path)
    evidence = []
    executed = []

    def fake_run(inner_argv, **kwargs):
        import yaml

        executed.append(list(inner_argv))
        work = inner_argv[inner_argv.index("--work-root") + 1]
        source = os.path.join(work, "generated.sv")
        with open(source, "w") as stream:
            stream.write("module generated; endmodule\n")
        with open(os.path.join(work, "output.eda.yml"), "w") as stream:
            yaml.safe_dump({"files": [{
                "name": "generated.sv", "file_type": "systemVerilogSource",
            }]}, stream)
        return _FakePrepResult(
            outcome="success", exit_code=0, output=b"setup complete\n",
            output_bytes_seen=len(b"setup complete\n"), elapsed_seconds=0.02,
            argv=("/usr/bin/bwrap", "--", *inner_argv),
        )

    with _mock_fusesoc_path(), patch(
        "processor_discover.core.config_generator.run_preparation_command",
        side_effect=fake_run,
    ):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is False
    assert len(evidence) == 1
    assert evidence[0]["outcome"] == "failure"
    assert evidence[0]["reason"] == "fusesoc source artifact rejected"
    assert evidence[0]["exit_code"] == 0
    assert evidence[0]["argv"] == executed[0]
    assert not (tmp_path / ".fusesoc_flist").exists()


def test_fusesoc_symlinked_host_target_is_rejected_without_external_write(tmp_path):
    _core_manifest(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.write_text("keep me\n")
    (tmp_path / ".fusesoc_flist").symlink_to(outside)
    evidence = []
    with _mock_fusesoc_path(), patch(
        "processor_discover.core.config_generator.run_preparation_command"
    ) as runner:
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)
    assert result is False
    runner.assert_not_called()
    assert outside.read_text() == "keep me\n"
    assert evidence[0]["outcome"] == "failure"
    assert evidence[0]["reason"] == "fusesoc file-list target rejected"
    assert _read_fusesoc_flist(str(tmp_path), None) == []


def test_fusesoc_stale_manifest_is_ignored_after_failed_setup(tmp_path):
    _core_manifest(tmp_path)
    source = tmp_path / "safe.v"
    source.write_text("module safe; endmodule\n")
    stale_source = tmp_path / "missing.v"
    (tmp_path / ".fusesoc_flist").write_text(str(stale_source) + "\n")
    evidence = []
    with _mock_fusesoc_path(), patch(
        "processor_discover.core.config_generator.run_preparation_command",
        return_value=_FakePrepResult(outcome="failure", exit_code=7, sandbox_started=True),
    ):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)
    assert result is False
    assert not (tmp_path / ".fusesoc_flist").exists()
    files, _ = _find_and_log_files(str(tmp_path))
    assert str(stale_source) not in files
    assert str(source) in files
    assert evidence[0]["outcome"] == "failure"
