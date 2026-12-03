"""Phase 8C generator boundary and saved Verilator evidence."""

import contextlib
import io
import json
import shutil

import pytest

from processor_discover.core.config_generator import generate_processor_config


def _run(tmp_path, *, source=None, **options):
    repo = tmp_path / "rtl"
    repo.mkdir(parents=True)
    (repo / "CpuCore.sv").write_text(source or "module CpuCore; endmodule\n")
    out = tmp_path / "out"
    with contextlib.redirect_stdout(io.StringIO()):
        config = generate_processor_config(
            "https://example.invalid/cpu", str(out), local_repo=str(repo),
            core_name="cpu", top_module_override="CpuCore", **options,
        )
    report = json.loads((out / "discovery" / "cpu" / "report.json").read_text())
    neutral = json.loads((out / "cpu.json").read_text()) if (out / "cpu.json").exists() else None
    return config, report, neutral


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_real_verilator_approved_true_integer_and_false(tmp_path):
    source = (
        "module CpuCore(input logic clk, output logic ready);\n"
        "`ifndef __BIG__\n missing_big u_big();\n`endif\n"
        "`ifndef __UARTSPEED__\n missing_speed u_speed();\n`else\n"
        "if (`__UARTSPEED__ != 115200) begin : bad_speed\n"
        " wrong_speed u_wrong();\nend\n`endif\n"
        "assign ready = clk;\nendmodule\n"
    )
    config, report, neutral = _run(
        tmp_path / "true", source=source, define_mode="strict",
        selection_family="darkriscv",
        stage_define_values={"__UARTSPEED__": 115200, "__BIG__": True,
                             "__FLEXBUZZ__": False},
    )
    candidate = report["candidates"][0]
    invocations = [item for item in candidate["invocations"]
                   if item["command"].startswith("verilator") and item["argv"]]
    assert invocations
    argv = next(item["argv"] for item in invocations if item["outcome"] == "success")
    assert argv.index("-D__BIG__") < argv.index("-D__UARTSPEED__=115200")
    assert not any("__FLEXBUZZ__" in arg for arg in argv)
    assert config["is_simulable"] is True
    assert report["successful_candidate"]["top_file"] == "CpuCore.sv"
    assert neutral["tool_options"]["simulation"]["defines"] == [
        "__BIG__", "__UARTSPEED__=115200"]
    assert not neutral.get("design", {}).get("selected_values")

    false_source = (
        "module CpuCore(input logic clk, output logic ready);\n"
        "`ifdef __BIG__\n unexpected_big u_big();\n`endif\n"
        "assign ready = clk;\nendmodule\n"
    )
    false_config, false_report, false_neutral = _run(
        tmp_path / "false", source=false_source, define_mode="strict",
        selection_family="darkriscv", stage_define_values={"__BIG__": False},
    )
    false_argv = next(item["argv"] for item in false_report["candidates"][0]["invocations"]
                      if item["command"].startswith("verilator") and item["outcome"] == "success")
    assert not any("__BIG__" in arg for arg in false_argv)
    assert false_config["is_simulable"] is True
    assert "__BIG__" not in false_neutral.get("tool_options", {}).get("simulation", {}).get("defines", [])


@pytest.mark.parametrize("options, message", [
    ({"stage_define_values": {"__BIG__": 1}}, "unsupported scalar encoding"),
    ({"stage_define_values": {"NO_SUCH_MACRO": True}}, "unknown catalog selection"),
    ({"stage_define_values": {"__BIG__": True}, "define_mode": "legacy"}, "strict define mode"),
    ({"stage_define_values": {}, "define_mode": "legacy"}, "strict define mode"),
    ({"stage_define_values": {"__BIG__": False}, "explicit_defines": ["__BIG__=0"]}, "overlap explicit"),
    ({"stage_define_values": {"__BIG__": True}, "selected_values": {"__BIG__": True}}, "overlap neutral"),
    ({"stage_define_values": {}, "selection_family": None}, "selection_family"),
    ({"stage_define_values": {}, "top_module_override": None}, "top_module_override"),
])
def test_rejects_before_repo_or_tools(tmp_path, options, message):
    args = {"selection_family": "darkriscv", "define_mode": "strict",
            "top_module_override": "CpuCore", **options}
    with pytest.raises(ValueError, match=message):
        generate_processor_config(
            "https://example.invalid/cpu", str(tmp_path / "out"),
            local_repo=str(tmp_path / "missing"), **args,
        )
    assert not (tmp_path / "out").exists()


def test_absent_stage_values_keep_legacy_preflight(tmp_path):
    with pytest.raises(FileNotFoundError, match="Local repository path"):
        generate_processor_config(
            "https://example.invalid/cpu", str(tmp_path / "out"),
            local_repo=str(tmp_path / "missing"), top_module_override="CpuCore",
        )


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_omitted_stage_argument_keeps_legacy_argv(tmp_path):
    baseline, baseline_report, _ = _run(tmp_path / "omitted")
    explicit_none, none_report, _ = _run(tmp_path / "none", stage_define_values=None)
    def argv(report):
        return next(item["argv"] for item in report["candidates"][0]["invocations"]
                    if item["command"].startswith("verilator") and item["argv"])
    assert argv(baseline_report) == argv(none_report)
    assert baseline["is_simulable"] == explicit_none["is_simulable"]
