"""SBT and Mill generator invocations retain exact replay inputs."""

import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from processor_discover.lang.chisel_manager import emit_verilog


def test_sbt_success_records_exact_argv_and_generated_file(tmp_path):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    def run(argv, **kwargs):
        assert argv == ["sbt", "runMain pkg.Main"]
        assert kwargs["cwd"] == str(tmp_path)
        assert not kwargs.get("shell", False)
        (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
        return subprocess.CompletedProcess(argv, 0, "generated\n", "warning\n")

    with patch("subprocess.run", side_effect=run):
        success, generated, log = emit_verilog(
            str(tmp_path), str(main_app), main_class_override="pkg.Main",
            build_tool="sbt", invocation_evidence=evidence, repo_root=str(tmp_path),
        )

    assert (success, generated, log) == (True, str(tmp_path / "Cpu.v"), "generated\nwarning\n")
    assert len(evidence) == 1
    assert evidence[0]["command"] == "sbt"
    assert evidence[0]["argv"] == ["sbt", "runMain pkg.Main"]
    assert evidence[0]["cwd"] == str(tmp_path)
    assert evidence[0]["input_files"] == ["Main.scala"]
    assert (evidence[0]["exit_code"], evidence[0]["outcome"], evidence[0]["raw_log"]) == (0, "success", log)
    assert evidence[0]["reason"]


def test_sbt_pinned_java_home_is_in_saved_argv(tmp_path, monkeypatch):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    (tmp_path / "build.sbt").write_text('scalaVersion := "2.13.10"\n')
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "build.properties").write_text("sbt.version=1.9.6\n")
    monkeypatch.setenv("DISCOVER_CHISEL_JAVA_HOME", "/usr/lib/jvm/java-17-openjdk")
    evidence = []

    def run(argv, directory, timeout):
        assert argv == ["sbt", "-java-home", "/usr/lib/jvm/java-17-openjdk", "runMain Main"]
        (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
        return SimpleNamespace(outcome="success", exit_code=0, output=b"generated\n",
                               output_bytes_seen=10, elapsed_seconds=0.1, sandbox_started=True)

    success, _, _ = emit_verilog(str(tmp_path), str(main_app),
                                 invocation_evidence=evidence, execution_runner=run)
    assert success
    assert evidence[0]["argv"] == ["sbt", "-java-home", "/usr/lib/jvm/java-17-openjdk", "runMain Main"]
    assert evidence[0]["input_files"] == ["Main.scala", "build.sbt", "project/build.properties"]


def test_isolated_chisel_retains_two_generated_files_in_stable_order(tmp_path):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    def run(argv, directory, timeout):
        (tmp_path / "Zed.v").write_text("module Zed; endmodule\n")
        (tmp_path / "Cpu.v").write_text("module Cpu; endmodule\n")
        return SimpleNamespace(outcome="success", exit_code=0, output=b"generated\n",
                               output_bytes_seen=10, elapsed_seconds=0.1, sandbox_started=True)

    success, _, _ = emit_verilog(
        str(tmp_path), str(main_app), invocation_evidence=evidence,
        execution_runner=run,
    )
    assert success
    assert evidence[0]["generated_files"] == ["Cpu.v", "Zed.v"]


def test_mill_nonzero_keeps_failed_command_and_output(tmp_path):
    (tmp_path / "build.sc").write_text("object core extends MillModule\n")
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    def run(argv, **kwargs):
        assert argv == ["mill", "core.runMain", "pkg.Main"]
        assert kwargs["cwd"] == str(tmp_path)
        assert not kwargs.get("shell", False)
        return subprocess.CompletedProcess(argv, 7, "partial\n", "failed\n")

    with patch("subprocess.run", side_effect=run):
        result = emit_verilog(
            str(tmp_path), str(main_app), main_class_override="pkg.Main",
            build_tool="mill", invocation_evidence=evidence, repo_root=str(tmp_path),
        )

    assert result == (False, "", "partial\nfailed\n")
    assert len(evidence) == 1
    assert evidence[0]["argv"] == ["mill", "core.runMain", "pkg.Main"]
    assert evidence[0]["input_files"] == ["Main.scala", "build.sc"]
    assert (evidence[0]["exit_code"], evidence[0]["outcome"], evidence[0]["raw_log"]) == (
        7, "failure", "partial\nfailed\n",
    )


def test_missing_sbt_records_unavailable_without_fabricated_exit(tmp_path):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    with patch("subprocess.run", side_effect=FileNotFoundError("sbt missing")):
        success, generated, _ = emit_verilog(
            str(tmp_path), str(main_app), main_class_override="pkg.Main",
            build_tool="sbt", invocation_evidence=evidence, repo_root=str(tmp_path),
        )

    assert (success, generated) == (False, "")
    assert len(evidence) == 1
    assert evidence[0]["argv"] == ["sbt", "runMain pkg.Main"]
    assert evidence[0]["exit_code"] is None
    assert evidence[0]["outcome"] == "unavailable"
    assert evidence[0]["reason"]


def test_timeout_records_decoded_partial_output_and_null_exit(tmp_path):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    def run(argv, **_kwargs):
        raise subprocess.TimeoutExpired(argv, 3, output=b"partial \xff", stderr=b"error\n")

    with patch("subprocess.run", side_effect=run):
        result = emit_verilog(
            str(tmp_path), str(main_app), timeout=3,
            main_class_override="pkg.Main", invocation_evidence=evidence,
            repo_root=str(tmp_path),
        )

    assert result == (False, "", "Timeout")
    assert len(evidence) == 1
    assert evidence[0]["outcome"] == "timeout"
    assert evidence[0]["exit_code"] is None
    assert evidence[0]["raw_log"] == "partial �error\n"
    assert "3" in evidence[0]["reason"]


def test_isolated_missing_tool_is_unavailable_without_host_execution(tmp_path):
    main_app = tmp_path / "Main.scala"
    main_app.write_text("object Main extends App\n")
    evidence = []

    def unavailable(argv, cwd, timeout):
        assert argv == ["sbt", "runMain Main"]
        return SimpleNamespace(outcome="unavailable", exit_code=None, output=b"",
                               output_bytes_seen=0, elapsed_seconds=0.0, sandbox_started=False)

    with patch("subprocess.run") as host_run:
        success, generated, _ = emit_verilog(
            str(tmp_path), str(main_app), invocation_evidence=evidence,
            execution_runner=unavailable,
        )
    host_run.assert_not_called()
    assert (success, generated) == (False, "")
    assert evidence[0]["outcome"] == "unavailable"
    assert evidence[0]["isolation_mode"] == "not_started"
