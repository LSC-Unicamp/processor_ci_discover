"""Focused evidence for explicit offline Scala generator inputs."""

import hashlib
import shutil
from pathlib import Path

import pytest

from processor_discover.generation.generator_tools import validate_generator_tools
from processor_discover.generation.preparation_isolation import build_preparation_sandbox_argv
from processor_discover.lang.chisel_manager import (
    _app_belongs_to_build_project, emit_verilog, find_all_main_apps,
    find_build_file, generated_rtl_closure,
)


def _bundle(tmp_path):
    home = tmp_path / "jdk"
    (home / "bin").mkdir(parents=True)
    java = home / "bin/java"
    java.write_bytes(b"java")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    return {"executables": {"java": {"path": str(java),
                                      "sha256": hashlib.sha256(java.read_bytes()).hexdigest()}},
            "java_home": str(home), "maven_repository": mirror.as_uri(),
            "sbt_repositories": None}


def test_pinned_tool_bundle_rejects_changed_executable(tmp_path):
    bundle = _bundle(tmp_path)
    assert validate_generator_tools(bundle)["executables"]["java"] == bundle["executables"]["java"]["path"]
    (tmp_path / "jdk/bin/java").write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        validate_generator_tools(bundle)


def test_pinned_make_passes_java_and_offline_mirror_into_sandbox(tmp_path):
    bundle = validate_generator_tools(_bundle(tmp_path))
    repo, config, scratch = (tmp_path / name for name in ("repo", "config", "scratch"))
    for path in (repo, config, scratch):
        path.mkdir()
    argv = build_preparation_sandbox_argv(["make", "verilog"], repo, config, scratch,
                                          bwrap_path="/usr/bin/bwrap", generator_tools=bundle)
    assert argv[argv.index("JAVA_HOME") + 1] == bundle["java_home"]
    assert argv[argv.index("COURSIER_REPOSITORIES") + 1] == bundle["maven_repository"]
    assert argv[argv.index("PATH") + 1].startswith(str(tmp_path / "jdk/bin"))
    assert argv[argv.index("JAVA_TOOL_OPTIONS") + 1].startswith("-Duser.home=")


def test_system_make_does_not_shadow_pinned_mill_in_sandbox_path(tmp_path):
    bundle = _bundle(tmp_path)
    mill = tmp_path / "mill/bin/mill"
    mill.parent.mkdir(parents=True)
    mill.write_bytes(b"pinned mill")
    mill.chmod(0o755)
    bundle["executables"]["make"] = {
        "path": "/usr/bin/make",
        "sha256": hashlib.sha256(Path("/usr/bin/make").read_bytes()).hexdigest(),
    }
    bundle["executables"]["mill"] = {
        "path": str(mill), "sha256": hashlib.sha256(mill.read_bytes()).hexdigest(),
    }
    checked = validate_generator_tools(bundle)
    repo, config, scratch = (tmp_path / name for name in ("repo", "config", "scratch"))
    for path in (repo, config, scratch):
        path.mkdir()
    argv = build_preparation_sandbox_argv(["make", "verilog"], repo, config, scratch,
                                          bwrap_path="/usr/bin/bwrap", generator_tools=checked)
    assert shutil.which("mill", path=argv[argv.index("PATH") + 1]) == str(mill)


def test_host_pinned_sbt_version_reaches_isolated_launcher(tmp_path):
    bundle = _bundle(tmp_path)
    sbt = tmp_path / "sbt/bin/sbt"
    sbt.parent.mkdir(parents=True)
    sbt.write_bytes(b"sbt")
    bundle["executables"]["sbt"] = {
        "path": str(sbt), "sha256": hashlib.sha256(sbt.read_bytes()).hexdigest(),
    }
    bundle["sbt_version"] = "1.1.1"
    checked = validate_generator_tools(bundle)
    repo, config, scratch = (tmp_path / name for name in ("repo", "config", "scratch"))
    for path in (repo, config, scratch):
        path.mkdir()
    argv = build_preparation_sandbox_argv(["sbt", "run"], repo, config, scratch,
                                          bwrap_path="/usr/bin/bwrap", generator_tools=checked)
    assert argv[argv.index("SBT_OPTS") + 1].endswith("-Dsbt.version=1.1.1")
    bundle["sbt_version"] = "1.1.1 -Dunsafe=true"
    with pytest.raises(ValueError, match="invalid pinned SBT version"):
        validate_generator_tools(bundle)


def test_dual_build_uses_source_owned_version_pin(tmp_path):
    (tmp_path / "build.sc").write_text("object design extends ScalaModule\n")
    (tmp_path / "build.sbt").write_text('scalaVersion := "2.13.10"\n')
    (tmp_path / "project").mkdir()
    (tmp_path / "project/build.properties").write_text("sbt.version=1.6.0\n")
    assert find_build_file(str(tmp_path))[1] == "sbt"
    (tmp_path / ".mill-version").write_text("0.11.7\n")
    assert find_build_file(str(tmp_path))[1] == "mill"


def test_pinned_build_choice_uses_available_root_tool_and_ignores_nested_dependency(tmp_path):
    (tmp_path / "build.sc").write_text("object root extends ScalaModule\n")
    (tmp_path / "build.sbt").write_text('name := "root"\n')
    nested = tmp_path / "ext/dependency"
    nested.mkdir(parents=True)
    (nested / "build.sc").write_text("object dependency extends ScalaModule\n")
    assert find_build_file(str(tmp_path), available_build_tools={"sbt"}) == (str(tmp_path / "build.sbt"), "sbt")
    assert find_build_file(str(tmp_path), available_build_tools={"mill"}) == (str(tmp_path / "build.sc"), "mill")
    (tmp_path / "build.sc").unlink()
    assert find_build_file(str(tmp_path), available_build_tools={"sbt"}) == (str(tmp_path / "build.sbt"), "sbt")


def test_pinned_project_does_not_claim_unrelated_nested_or_synthetic_build(tmp_path):
    source = tmp_path / "src/main/scala/Core.scala"
    source.parent.mkdir(parents=True)
    source.write_text("class Core\n")
    nested = tmp_path / "ext/dependency"
    nested.mkdir(parents=True)
    (nested / "build.sc").write_text("object dependency extends ScalaModule\n")
    assert find_build_file(str(tmp_path), "Core", [("Core", str(source))], {"sbt"}) is None


def test_spinal_companion_generator_ranks_selected_top_and_excludes_nested_build(tmp_path):
    build = tmp_path / "build.sbt"
    build.write_text('name := "root"\n')
    app = tmp_path / "src/main/scala/cpu/Generate.scala"
    app.parent.mkdir(parents=True)
    app.write_text("package cpu\nobject Generate extends App {\n"
                   "  val cfg = SpinalConfig()\n  cfg.generateVerilog { Cpu(plugins) }\n}\n")
    nested = tmp_path / "ext/SpinalHDL"
    nested.mkdir(parents=True)
    (nested / "build.sbt").write_text('name := "dependency"\n')
    dep_app = nested / "src/main/scala/Hub.scala"
    dep_app.parent.mkdir(parents=True)
    dep_app.write_text("object HubGen extends App { SpinalVerilog { new Hub() } }\n")
    candidates = find_all_main_apps(str(tmp_path), "Cpu", "spinalhdl", "cpu")
    assert candidates[0][1] == str(app)
    assert candidates[0][4] == "Cpu"
    assert _app_belongs_to_build_project(str(app), str(build))
    assert not _app_belongs_to_build_project(str(dep_app), str(build))


def test_legacy_driver_finds_second_app_and_parenthesis_free_constructor(tmp_path):
    app = tmp_path / "src/main/scala/Generators.scala"
    app.parent.mkdir(parents=True)
    app.write_text(
        "package demo\n"
        "object BoardEmit extends App { chisel3.Driver.execute(args, () => new Board) }\n"
        "object CoreEmit extends App { chisel3.Driver.execute(args, () => new Core) }\n"
    )
    candidates = find_all_main_apps(str(tmp_path), "Core", "chisel", "demo")
    assert [(candidate[2], candidate[4]) for candidate in candidates[:2]] == [
        ("demo.CoreEmit", "Core"), ("demo.BoardEmit", "Board")]


def test_generated_app_falls_back_after_emitted_rtl_rejection(tmp_path):
    from types import SimpleNamespace
    from processor_discover.lang.chisel_manager import process_chisel_project

    (tmp_path / "build.sbt").write_text('scalaVersion := "2.11.12"\n')
    app = tmp_path / "src/main/scala/Generators.scala"
    app.parent.mkdir(parents=True)
    app.write_text(
        "class Board extends Module {}\nclass Core extends Module {}\n"
        "object BoardEmit extends App { chisel3.Driver.execute(args, () => new Board) }\n"
        "object CoreEmit extends App { chisel3.Driver.execute(args, () => new Core) }\n"
    )
    seen = []
    evidence = []

    def runner(argv, cwd, timeout):
        top = "Board" if "BoardEmit" in argv[-1] else "Core"
        output = tmp_path / f"{top}.v"
        output.write_text(f"module {top}; endmodule\n")
        seen.append(argv[-1])
        return SimpleNamespace(outcome="success", exit_code=0, output=b"ok",
                               output_bytes_seen=2, elapsed_seconds=0.1,
                               sandbox_started=True, effective_argv=argv,
                               generated_paths=[str(output)])

    config = process_chisel_project(
        str(tmp_path), "cpu", invocation_evidence=evidence,
        execution_runner=runner, pinned_tools=True,
        available_build_tools={"sbt"}, top_module_override="Board",
        generated_validator=lambda main, top, files: top == "Core",
    )
    assert seen == ["runMain BoardEmit", "runMain CoreEmit"]
    assert config["top_module"] == "Core"
    assert config["files"] == ["Core.v"]
    assert len(evidence) == 2


def test_legacy_entry_point_prefers_variant_source_directory(tmp_path):
    for variant in ("rv32_1stage", "rv32_2stage"):
        app = tmp_path / "src" / variant / "top.scala"
        app.parent.mkdir(parents=True)
        app.write_text(
            "object elaborate { def main(args: Array[String]): Unit = "
            "chisel3.Driver.execute(args, () => new Top) }\n"
        )
    candidates = find_all_main_apps(str(tmp_path), "Core", "chisel", "sodor_2stage")
    assert "rv32_2stage" in candidates[0][1]


def test_sbt_subproject_entry_point_selects_source_declared_project(tmp_path):
    (tmp_path / "build.sbt").write_text(
        'lazy val rv32_1stage = (project in file("src/rv32_1stage"))\n'
        'lazy val rv32_2stage = (project in file("src/rv32_2stage"))\n'
    )
    app = tmp_path / "src/rv32_2stage/top.scala"
    app.parent.mkdir(parents=True)
    app.write_text("package Sodor\nobject elaborate { def main(args: Array[String]): Unit = "
                   "chisel3.Driver.execute(args, () => new Top) }\n")
    seen = []

    def runner(argv, cwd, timeout):
        from types import SimpleNamespace
        seen.append(argv)
        return SimpleNamespace(outcome="failure", exit_code=1, output=b"missing dependency",
                               output_bytes_seen=18, elapsed_seconds=0.1,
                               sandbox_started=True, effective_argv=argv,
                               generated_paths=[])

    emit_verilog(str(tmp_path), str(app), main_class_override="Sodor.elaborate",
                 build_tool="sbt", execution_runner=runner, invocation_evidence=[])
    assert seen[0] == ["sbt", "project rv32_2stage", "runMain Sodor.elaborate"]


def test_chisel_emitter_accepts_new_core_without_constructor_parentheses(tmp_path):
    app = tmp_path / "src/main/scala/RvbEmit.scala"
    app.parent.mkdir(parents=True)
    app.write_text(
        "package cpu\nobject RvbEmit extends App { "
        "(new ChiselStage).emitVerilog(new Core, args) }\n"
    )
    candidates = find_all_main_apps(str(tmp_path), "Core", "chisel", "cpu")
    assert candidates[0][2:] == ("cpu.RvbEmit", "RvbEmit", "Core")


def test_mill_source_module_and_chisel_emitter_arguments(tmp_path):
    (tmp_path / "build.sc").write_text("object chiselv extends BaseProject {}\n")
    app = tmp_path / "chiselv/src/CorpusCpuEmit.scala"
    app.parent.mkdir(parents=True)
    app.write_text("object CorpusCpuEmit { def main(args: Array[String]): Unit = "
                   "ChiselStage.emitSystemVerilogFile(new Cpu, args) }\n")
    seen = []

    def runner(argv, cwd, timeout):
        seen.append(argv)
        from types import SimpleNamespace
        (tmp_path / "generated").mkdir()
        output = tmp_path / "generated/Cpu.sv"
        output.write_text("module Cpu; endmodule\n")
        return SimpleNamespace(outcome="success", exit_code=0, output=b"ok", output_bytes_seen=2,
                               elapsed_seconds=0.1, sandbox_started=True,
                               effective_argv=argv, generated_paths=[str(output)])

    evidence = []
    result = emit_verilog(str(tmp_path), str(app), main_class_override="chiselv.CorpusCpuEmit",
                          build_tool="mill", repo_root=str(tmp_path), execution_runner=runner,
                          invocation_evidence=evidence, mill_interactive=True)
    assert result[0]
    assert seen[0] == ["mill", "-i", "chiselv.runMain", "chiselv.CorpusCpuEmit",
                       "--target-dir", "generated", "--split-verilog"]
    assert evidence[0]["generated_files"] == ["generated/Cpu.sv"]


def test_source_owned_mill_cross_test_generator_target(tmp_path):
    (tmp_path / "build.sc").write_text(
        'object cpu extends Cross[Cpu]("chisel") {\n'
        '  object test extends SbtModuleTests {}\n}\n'
    )
    app = tmp_path / "src/test/scala/cpu/Emit.scala"
    app.parent.mkdir(parents=True)
    app.write_text(
        'package demo\nobject Emit extends App {\n'
        '  // new WrongCfg()\n'
        '  // ChiselStage.emitSystemVerilogFile(new WrongCfg())\n'
        '  (new circt.stage.ChiselStage).execute(Array.empty[String], '
        'Seq(ChiselGeneratorAnnotation(() => new Cpu())))\n}\n'
    )
    candidates = find_all_main_apps(str(tmp_path), "Cpu", "chisel", "cpu",
                                    include_test_sources=True)
    assert candidates[0][2:] == ("demo.Emit", "Emit", "Cpu")
    seen = []

    def runner(argv, cwd, timeout):
        from types import SimpleNamespace
        seen.append(argv)
        return SimpleNamespace(outcome="failure", exit_code=1, output=b"unavailable",
                               output_bytes_seen=11, elapsed_seconds=0.1,
                               sandbox_started=True, effective_argv=argv,
                               generated_paths=[])

    emit_verilog(str(tmp_path), str(app), main_class_override="demo.Emit", build_tool="mill",
                 execution_runner=runner, invocation_evidence=[], mill_interactive=True)
    assert seen[0] == ["mill", "-i", "cpu[chisel].test.runMain", "demo.Emit"]


def test_generated_sv_closure_selects_requested_core(tmp_path):
    app = tmp_path / "Makefile"
    app.write_text("verilog:\n\t@true\n")
    evidence = []

    def runner(argv, cwd, timeout):
        from types import SimpleNamespace
        generated = tmp_path / "build/rtl"
        generated.mkdir(parents=True)
        (generated / "Cpu.sv").write_text("module Cpu;\n  Unit u();\nendmodule\n")
        (generated / "Unit.sv").write_text("module Unit; endmodule\n")
        (generated / "Board.sv").write_text("module Board; Cpu c(); endmodule\n")
        return SimpleNamespace(outcome="success", exit_code=0, output=b"ok", output_bytes_seen=2,
                               elapsed_seconds=0.1, sandbox_started=True,
                               generated_paths=[str(path) for path in generated.glob("*.sv")])

    ok, _, _ = emit_verilog(str(tmp_path), str(app), build_tool="make", selected_top="Cpu",
                            execution_runner=runner, invocation_evidence=evidence, repo_root=str(tmp_path))
    assert ok
    assert evidence[0]["generated_files"] == ["build/rtl/Cpu.sv", "build/rtl/Unit.sv"]
    assert len(evidence[0]["all_generated_files"]) == 3


def test_generated_closure_keeps_parameterized_black_box(tmp_path):
    cpu = tmp_path / "Cpu.sv"
    timeout = tmp_path / "PlusArgTimeout.sv"
    reader = tmp_path / "plusarg_reader.v"
    board = tmp_path / "Board.sv"
    cpu.write_text("module Cpu; PlusArgTimeout timer(); endmodule\n")
    timeout.write_text(
        "module PlusArgTimeout;\n"
        "  plusarg_reader #(\n"
        "    .DEFAULT(0),\n"
        '    .FORMAT("max_core_cycles=%d"),\n'
        "    .WIDTH(32)\n"
        "  ) plusarg_reader (\n"
        "    .out (value)\n"
        "  );\n"
        "endmodule\n"
    )
    reader.write_text("module plusarg_reader; endmodule\n")
    board.write_text("module Board; Cpu cpu(); endmodule\n")
    assert generated_rtl_closure([str(reader), str(cpu), str(timeout), str(board)], "Cpu") == [
        str(reader), str(cpu), str(timeout)]


def test_generated_scala_core_is_validated_as_bounded_alternative(tmp_path):
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import _generated_scala_alternatives

    (tmp_path / "src").mkdir()
    (tmp_path / "src/NutCore.scala").write_text("class NutCore extends Module\n")
    (tmp_path / "Core.sv").write_text("module NutCore;\n  Unit u();\nendmodule\n")
    (tmp_path / "Unit.sv").write_text("module Unit; endmodule\n")
    (tmp_path / "Soc.sv").write_text("module NutShell;\n  NutCore c();\nendmodule\n")
    assert generated_rtl_closure([str(tmp_path / name) for name in ("Core.sv", "Soc.sv", "Unit.sv")],
                                 "NutCore") == [str(tmp_path / "Core.sv"), str(tmp_path / "Unit.sv")]
    config = {"name": "NutShell", "top_module": "NutShell", "files": ["Core.sv", "Soc.sv", "Unit.sv"],
              "sim_files": ["Core.sv", "Soc.sv", "Unit.sv"], "is_simulable": True}
    context = RunContext(repo_root=tmp_path, max_candidates=2)
    alternatives = _generated_scala_alternatives(config, str(tmp_path), context)
    assert len(alternatives) == 1
    alt_config, candidate = alternatives[0]
    assert candidate.top_module == "NutCore" and candidate.status == "compilation_success"
    assert candidate.files == ["Core.sv", "Unit.sv"]
    assert candidate.invocations[0].command == "verilator"
    assert candidate.invocations[0].outcome == "success"
    assert alt_config["discovery"]["validation_gate"]["passed"]


def test_source_linked_generated_alternatives_keep_emitted_tile(tmp_path):
    from processor_discover.core.config_generator import _source_linked_generated_plans

    scala = tmp_path / "src/main/scala/RocketTile.scala"
    scala.parent.mkdir(parents=True)
    scala.write_text("class RocketTile private(params: Parameters) extends BaseTile(params) {}\n")
    (tmp_path / "Rocket.sv").write_text("module Rocket; endmodule\n")
    (tmp_path / "RocketTile.sv").write_text("module RocketTile; Rocket cpu(); endmodule\n")
    (tmp_path / "Board.sv").write_text("module Board; RocketTile tile(); endmodule\n")
    plans = _source_linked_generated_plans(
        str(tmp_path), ["Rocket.sv", "RocketTile.sv", "Board.sv"],
        "Rocket", "rocket-chip", 1)
    assert plans == [("RocketTile", ["Rocket.sv", "RocketTile.sv"])]


def test_source_linked_alternative_prioritizes_exact_project_name(tmp_path):
    from processor_discover.core.config_generator import _source_linked_generated_plans

    scala = tmp_path / "src/main/scala/Fuxi.scala"
    scala.parent.mkdir(parents=True)
    scala.write_text("class Fuxi extends Module {}\nclass Core extends Module {}\n")
    (tmp_path / "Fuxi.v").write_text("module Core; endmodule\nmodule Fuxi; Core core(); endmodule\n")
    plans = _source_linked_generated_plans(str(tmp_path), ["Fuxi.v"], "Other", "Fuxi", 1)
    assert plans == [("Fuxi", ["Fuxi.v"])]


def test_generated_tile_outside_primary_closure_is_preserved(tmp_path):
    import json
    from unittest.mock import patch
    from processor_discover.core.config_generator import generate_processor_config

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Rocket.scala").write_text(
        "class Rocket extends Module {}\n"
        "class RocketTile private(p: Parameters) extends BaseTile(p) {}\n"
    )

    def generate(directory, name, invocation_evidence=None, execution_runner=None, **kwargs):
        argv = ["/bin/sh", "-c", "printf 'module Rocket; endmodule\\n' > Rocket.sv; "
                "printf 'module RocketTile; Rocket cpu(); endmodule\\n' > RocketTile.sv"]
        result = execution_runner(argv, directory, 3)
        assert result.outcome == "success"
        invocation_evidence.append({
            "command": "make", "argv": argv, "cwd": directory,
            "input_files": ["Rocket.scala"], "raw_log": "",
            "exit_code": result.exit_code, "outcome": result.outcome,
            "reason": "fixture producer", "isolation_mode": "bubblewrap",
            "all_generated_files": ["Rocket.sv", "RocketTile.sv"],
        })
        return {"name": name, "folder": name, "files": ["Rocket.sv"],
                "source_files": ["Rocket.scala"], "top_module": "Rocket",
                "is_simulable": True}

    output = tmp_path / "output"
    with patch("processor_discover.core.config_generator.process_chisel_project", side_effect=generate):
        generate_processor_config("https://example.invalid/rocket", str(output),
                                  local_repo=str(repo), core_name="rocket-chip",
                                  add_to_config=False, max_candidates=2)
    report = json.loads((output / "discovery/rocket-chip/report.json").read_text())
    assert [(candidate["top_module"], candidate["status"]) for candidate in report["candidates"]] == [
        ("Rocket", "compilation_success"), ("RocketTile", "compilation_success")]
    assert (repo / "RocketTile.sv").is_file()
