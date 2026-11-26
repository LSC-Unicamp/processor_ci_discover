"""Phase 2A FuseSoC preparation command evidence producer contract."""

import os
import subprocess
from unittest.mock import patch

from processor_discover.core.config_generator import _handle_dependency_manager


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


def test_fusesoc_success_captures_exact_argv_target_core_and_preserves_flist(tmp_path):
    _core_manifest(tmp_path)
    evidence = []
    executed = []

    def run(argv, **kwargs):
        executed.append(list(argv))
        # Verify argv structure
        assert argv[0].endswith("fusesoc")
        assert "--cores-root" in argv
        assert "run" in argv
        assert "--setup" in argv
        assert "--no-export" in argv
        assert "--work-root" in argv
        assert "--target" in argv
        assert "demo" in argv

        # Simulate successful setup that creates an EDAM with source files
        work_dir = None
        for i, a in enumerate(argv):
            if a == "--work-root" and i + 1 < len(argv):
                work_dir = argv[i + 1]
                break

        if work_dir:
            import yaml
            edam = {
                "files": [
                    {"name": "src/alu.sv", "file_type": "systemVerilogSource"},
                    {"name": "src/ctrl.v", "file_type": "verilogSource"},
                    {"name": "doc/readme.txt", "file_type": "other"},
                ]
            }
            with open(f"{work_dir}/output.eda.yml", "w") as f:
                yaml.dump(edam, f)
            # Create the source files on disk so the resolver can find them
            for entry in edam["files"]:
                if entry["file_type"] in (
                    "verilogSource", "systemVerilogSource", "vhdlSource"
                ):
                    src_path = os.path.join(work_dir, entry["name"])
                    os.makedirs(os.path.dirname(src_path), exist_ok=True)
                    with open(src_path, "w") as f:
                        f.write("")

        return subprocess.CompletedProcess(
            argv, 0, "fusesoc setup complete\n", ""
        )

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.subprocess.run",
            side_effect=run,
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
    assert rec["argv"] == executed[0]
    assert "demo" in rec["argv"]
    assert "--target" in rec["argv"]
    assert "default" in rec["argv"]
    assert rec["raw_log"] == "fusesoc setup complete\n"
    assert rec["elapsed_seconds"] >= 0
    assert (tmp_path / ".fusesoc_flist").exists()
    flist_content = (tmp_path / ".fusesoc_flist").read_text()
    assert "alu.sv" in flist_content
    assert "ctrl.v" in flist_content


def test_fusesoc_nonzero_exit_records_failure_and_returns_false(tmp_path):
    _core_manifest(tmp_path)
    evidence = []

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 1, "", "error: target not found\n"
        )

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.subprocess.run",
            side_effect=run,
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

    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(
            argv, timeout=120, output=b"progressing...\n", stderr=b"stalled\n"
        )

    with _mock_fusesoc_path():
        with patch(
            "processor_discover.core.config_generator.subprocess.run",
            side_effect=run,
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
            "processor_discover.core.config_generator.subprocess.run",
            side_effect=AssertionError("should not run subprocess when unavailable"),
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
