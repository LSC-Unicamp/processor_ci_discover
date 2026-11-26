"""Phase 2A Bender preparation command evidence producer contract."""

import subprocess
from unittest.mock import patch

from processor_discover.core.config_generator import _handle_dependency_manager


def _manifest(tmp_path):
    (tmp_path / "Bender.yml").write_text("package:\n  name: demo\n")


def test_bender_success_captures_version_checkout_and_flist_in_order(tmp_path):
    _manifest(tmp_path)
    commands = []

    def run(argv, **kwargs):
        commands.append(list(argv))
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "bender 0.29\n", "")
        if argv[1:] == ["checkout", "--dir", "."]:
            return subprocess.CompletedProcess(argv, 0, "checked out\n", "")
        if argv[1:] == ["script", "flist", "--dir", ".", "--relative-path"]:
            return subprocess.CompletedProcess(argv, 0, "rtl/CpuCore.sv\n", "")
        raise AssertionError(f"unexpected Bender command: {argv}")

    evidence = []
    with patch("processor_discover.core.config_generator.subprocess.run", side_effect=run):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is True
    assert (tmp_path / ".bender_flist").read_text() == "rtl/CpuCore.sv\n"
    assert [record["argv"] for record in evidence] == commands
    assert [record["cwd"] for record in evidence] == [None, str(tmp_path), str(tmp_path)]
    assert [record["input_files"] for record in evidence] == [["Bender.yml"]] * 3
    assert [record["exit_code"] for record in evidence] == [0, 0, 0]
    assert [record["outcome"] for record in evidence] == ["success"] * 3
    assert [record["raw_log"] for record in evidence] == [
        "bender 0.29\n", "checked out\n", "rtl/CpuCore.sv\n",
    ]


def test_bender_missing_executable_records_unavailable(tmp_path):
    _manifest(tmp_path)
    evidence = []
    with patch(
        "processor_discover.core.config_generator.subprocess.run",
        side_effect=FileNotFoundError("bender not found"),
    ):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is False
    assert len(evidence) == 1
    assert evidence[0]["argv"] == ["bender", "--version"]
    assert evidence[0]["input_files"] == ["Bender.yml"]
    assert evidence[0]["exit_code"] is None
    assert evidence[0]["outcome"] == "unavailable"
    assert evidence[0]["reason"]


def test_bender_checkout_timeout_keeps_partial_output(tmp_path):
    _manifest(tmp_path)
    evidence = []

    def run(argv, **kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "bender 0.29\n", "")
        raise subprocess.TimeoutExpired(argv, timeout=300, output=b"progress\n", stderr=b"fatal\n")

    with patch("processor_discover.core.config_generator.subprocess.run", side_effect=run):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is False
    assert [record["outcome"] for record in evidence] == ["success", "timeout"]
    assert evidence[1]["argv"] == ["bender", "checkout", "--dir", "."]
    assert evidence[1]["cwd"] == str(tmp_path)
    assert evidence[1]["input_files"] == ["Bender.yml"]
    assert evidence[1]["exit_code"] is None
    assert evidence[1]["raw_log"] == "progress\nfatal\n"


def test_bender_flist_timeout_is_recorded_after_successful_checkout(tmp_path):
    _manifest(tmp_path)
    evidence = []

    def run(argv, **kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "bender 0.29\n", "")
        if argv[1:] == ["checkout", "--dir", "."]:
            return subprocess.CompletedProcess(argv, 0, "checked out\n", "")
        raise subprocess.TimeoutExpired(argv, timeout=30, output=b"partial\n", stderr=b"waited\n")

    with patch("processor_discover.core.config_generator.subprocess.run", side_effect=run):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is True  # Preserve the legacy checkout-success return.
    assert not (tmp_path / ".bender_flist").exists()
    assert [entry["outcome"] for entry in evidence] == ["success", "success", "timeout"]
    assert evidence[2]["argv"] == ["bender", "script", "flist", "--dir", ".", "--relative-path"]
    assert evidence[2]["exit_code"] is None
    assert evidence[2]["raw_log"] == "partial\nwaited\n"


def test_bender_empty_flist_is_explained_without_fake_artifact(tmp_path):
    _manifest(tmp_path)
    evidence = []

    def run(argv, **kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "bender 0.29\n", "")
        if argv[1:] == ["checkout", "--dir", "."]:
            return subprocess.CompletedProcess(argv, 0, "checked out\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with patch("processor_discover.core.config_generator.subprocess.run", side_effect=run):
        result = _handle_dependency_manager(str(tmp_path), "demo", invocation_evidence=evidence)

    assert result is True
    assert not (tmp_path / ".bender_flist").exists()
    assert [entry["outcome"] for entry in evidence] == ["success", "success", "failure"]
    assert evidence[2]["exit_code"] == 0
    assert "empty" in evidence[2]["reason"].lower()
