"""Pinned real Chisel/SBT generation and saved-command replay across two roots."""

import json
import os
import shutil
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

import jsonschema
import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import run_preparation_command


BUILD = ('scalaVersion := "2.13.10"\n'
         'libraryDependencies += "edu.berkeley.cs" %% "chisel3" % "3.6.0"\n'
         'addCompilerPlugin("edu.berkeley.cs" % "chisel3-plugin_2.13.10" % "3.6.0")\n')
SOURCE = ('import chisel3._\n'
          'class Cpu extends Module { val io = IO(new Bundle { val out = Output(UInt(1.W)) }); io.out := 1.U }\n'
          'object CpuMain extends App { (new chisel3.stage.ChiselStage).emitVerilog(new Cpu(), Array("--target-dir", ".")) }\n')
SBT_JAR_SHA256 = "ec321cc297816a7b1781ae30283b29e22d36236a33bfdae622e50e1f2c8b0a66"
CHISEL_JAR_SHA256 = "2c3dd9c340af8604106d1d8d4abe2cf617694a45e7171a3aeb44b18077b5e4fc"


def _pinned_dependencies():
    boot = os.environ.get("DISCOVER_PHASE2A_SBT_BOOT")
    caches = os.environ.get("DISCOVER_PHASE2A_CHISEL_CACHES")
    java_home = os.environ.get("DISCOVER_CHISEL_JAVA_HOME")
    if not boot or not caches or not java_home:
        pytest.skip("pinned SBT boot, Chisel cache and JDK 17 paths were not supplied")
    boot_path = Path(boot)
    cache_paths = [Path(value) for value in caches.split(os.pathsep)]
    if not boot_path.is_dir() or not all(path.is_dir() for path in cache_paths):
        pytest.skip("pinned local SBT/Chisel dependency cache is unavailable")
    sbt_jar = boot_path / "org.scala-sbt/sbt/1.9.6/sbt-1.9.6.jar"
    chisel_rel = Path("edu/berkeley/cs/chisel3_2.13/3.6.0/chisel3_2.13-3.6.0.jar")
    chisel_jar = next((path / chisel_rel for path in cache_paths if (path / chisel_rel).is_file()), None)
    if (not sbt_jar.is_file() or chisel_jar is None
            or sha256(sbt_jar.read_bytes()).hexdigest() != SBT_JAR_SHA256
            or sha256(chisel_jar.read_bytes()).hexdigest() != CHISEL_JAR_SHA256):
        pytest.skip("pinned SBT 1.9.6 or Chisel 3.6.0 artifact digest differs")
    java = Path(java_home) / "bin/java"
    if not java.is_file():
        pytest.skip("pinned Java executable is unavailable")
    version = subprocess.run([str(java), "-version"], capture_output=True, text=True, timeout=5)
    if version.returncode or not version.stderr.startswith('openjdk version "17.'):
        pytest.skip("fixture requires pinned JDK 17")
    if shutil.which("sbt") is None or shutil.which("bwrap") is None:
        pytest.skip("SBT or Bubblewrap is unavailable")
    return boot_path, cache_paths, java_home


def _make_repo(root, boot, caches):
    repo = root / "repo"
    (repo / "project").mkdir(parents=True)
    (repo / "src/main/scala").mkdir(parents=True)
    (repo / "project/build.properties").write_text("sbt.version=1.9.6\n")
    (repo / "build.sbt").write_text(BUILD)
    (repo / "src/main/scala/CpuMain.scala").write_text(SOURCE)
    shutil.copytree(boot, repo / ".sbt/boot/scala-2.12.18")
    cache = repo / "cache/coursier/v1/https/repo.maven.apache.org/maven2"
    for source in caches:
        shutil.copytree(source, cache, dirs_exist_ok=True)
    alias = repo / "cache/coursier/v1/https/repo1.maven.org"
    alias.mkdir()
    (alias / "maven2").symlink_to("../repo.maven.apache.org/maven2", target_is_directory=True)
    assert (cache / "edu/berkeley/cs/chisel3_2.13/3.6.0/chisel3_2.13-3.6.0.jar").is_file()
    return repo


def test_chisel_saved_sbt_command_replays_across_roots(tmp_path, monkeypatch):
    boot, caches, java_home = _pinned_dependencies()
    monkeypatch.setenv("DISCOVER_CHISEL_JAVA_HOME", java_home)
    reports = []
    roots = []
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/report-schema-v1.json").read_text())
    for name in ("alpha", "beta"):
        root = tmp_path / name
        repo = _make_repo(root, boot, caches)
        output = root / "out"
        output.mkdir()
        config = generate_processor_config("https://example.invalid/demo", str(output),
                                           local_repo=str(repo), core_name="demo",
                                           add_to_config=False, max_candidates=2)
        assert config and config["discovery"]["has_successful_candidate"]
        report = json.loads((output / "discovery/demo/report.json").read_text())
        jsonschema.validate(report, schema)
        reports.append(report)
        roots.append(repo)
        assert (repo / "src/main/scala/CpuMain.scala").read_text() == SOURCE
        assert (repo / "build.sbt").read_text() == BUILD

    first, second = reports
    assert first["report_id"] == second["report_id"]
    assert first["final_status"] == second["final_status"] == "success"
    candidates = [report["candidates"][0] for report in reports]
    assert [candidate["candidate_id"] for candidate in candidates] == [candidates[0]["candidate_id"]] * 2
    assert [candidate["status"] for candidate in candidates] == ["compilation_success"] * 2
    invocations = [candidate["invocations"] for candidate in candidates]
    assert [[item["command"] for item in entries] for entries in invocations] == [["sbt", "verilator"]] * 2
    sbt_first, sbt_second = invocations[0][0], invocations[1][0]
    assert sbt_first["argv"] == sbt_second["argv"] == [
        "sbt", "-java-home", java_home, "runMain CpuMain"]
    assert sbt_first["replay_argv"] == sbt_second["replay_argv"] == sbt_second["argv"]
    assert sbt_first["invocation_id"] == sbt_second["invocation_id"]
    assert sbt_second["input_files"] == ["src/main/scala/CpuMain.scala", "build.sbt", "project/build.properties"]
    assert sbt_second["outcome"] == "success" and sbt_second["isolation_mode"] == "bubblewrap"
    recipes = second["catalog_proposals"]["recipes"]
    assert len(recipes) == 1
    assert recipes[0]["language"] == "chisel"
    assert recipes[0]["source_files"] == ["src/main/scala/CpuMain.scala"]
    assert recipes[0]["argv"] == sbt_second["argv"]
    assert recipes[0]["review_state"] == "reviewed"
    assert recipes[0]["review_reference"] == "chisel-reviewed-sbt-mill-v1"
    assert first["provenance"]["source_digests"] == second["provenance"]["source_digests"]
    for path in sbt_second["input_files"]:
        assert second["provenance"]["source_digests"][path] == sha256((roots[1] / path).read_bytes()).hexdigest()
    rtl_digest = sbt_second["artifact_digests"]["Cpu.v"]
    assert rtl_digest == sha256((roots[1] / "Cpu.v").read_bytes()).hexdigest()

    # Execute the saved inner command through the same bounded adapter in a
    # fresh writable copy; cache and boot data were copied, not written at home.
    with tempfile.TemporaryDirectory(prefix="dcr-") as replay_root:
        scratch = Path(replay_root) / "source"
        shutil.copytree(roots[1], scratch, symlinks=True)
        (scratch / "Cpu.v").unlink()
        replay = run_preparation_command(sbt_second["replay_argv"], roots[1],
                                         tmp_path / "beta/out", scratch, work_dir=scratch,
                                         timeout_seconds=45, output_limit_bytes=1024 * 1024)
        assert replay.sandbox_started and replay.outcome == "success" and replay.exit_code == 0, replay.output.decode("utf-8", "replace")[-2000:]
        assert sha256((scratch / "Cpu.v").read_bytes()).hexdigest() == rtl_digest
