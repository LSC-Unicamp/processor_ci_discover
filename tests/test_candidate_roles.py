import json
from pathlib import Path
import time
from unittest.mock import patch

from processor_discover.core.api import CandidateInvocationRecord, DiscoveryReport, RunContext
from processor_discover.core.config_generator import generate_processor_config, try_incremental_approach
from processor_discover.reporting.output import build_discovery_report, save_discovery_report
from processor_discover.runners import verilator_runner
from processor_discover.sources.heuristics import is_functional_unit_name, is_micro_stage_name, is_peripheral_like_name


def test_requested_top_that_is_first_heuristic_has_both_roles(tmp_path):
    (tmp_path / "core.sv").write_text("module CpuCore; endmodule\n")
    context = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        top_module_override="CpuCore",
        config_path=tmp_path / "configs",
    )
    context.cache["heuristic_first_top"] = "CpuCore"
    with patch(
        "processor_discover.core.config_generator.verilator_incremental",
        return_value=(0, "lint passed", ["core.sv"], set(), "verilator --lint-only core.sv"),
    ):
        result = try_incremental_approach(
            str(tmp_path), "demo", ["CpuCore"], [("CpuCore", "core.sv")],
            {"CpuCore": []}, top_module_override="CpuCore", context=context,
        )

    assert result[-1] is True
    assert len(context.candidates) == 1
    assert context.candidates[0].roles == ["requested", "first_heuristic"]
    assert context.candidates[0].heuristic_rank == 1


def test_timeout_is_inconclusive_and_keeps_log(tmp_path):
    (tmp_path / "core.sv").write_text("module CpuCore; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "configs")
    with patch(
        "processor_discover.core.config_generator.verilator_incremental",
        return_value=(1, "[TIMEOUT] Process killed after 5s", ["core.sv"], set(), "verilator --lint-only core.sv"),
    ):
        try_incremental_approach(
            str(tmp_path), "demo", ["CpuCore"], [("CpuCore", "core.sv")],
            {"CpuCore": []}, context=context,
        )

    assert context.candidates[0].status == "inconclusive"
    assert "[TIMEOUT]" in (tmp_path / "configs/discovery/demo/logs/CpuCore_attempt-1.log").read_text()


def test_first_ranked_heuristic_is_recorded_even_if_it_looks_like_a_peripheral(tmp_path):
    for top in ("AXIWrapper", "CpuCore"):
        (tmp_path / f"{top}.sv").write_text(f"module {top}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "config")
    context.cache["heuristic_first_top"] = "AXIWrapper"

    def compile_attempt(**kwargs):
        top = kwargs["top_module"]
        return (1 if top == "AXIWrapper" else 0, "error: lint failed" if top == "AXIWrapper" else "ok", [f"{top}.sv"], set(), f"verilator --top-module {top}")

    with patch("processor_discover.core.config_generator.verilator_incremental", side_effect=compile_attempt):
        try_incremental_approach(
            str(tmp_path), "demo", ["AXIWrapper", "CpuCore"],
            [("AXIWrapper", "AXIWrapper.sv"), ("CpuCore", "CpuCore.sv")],
            {"AXIWrapper": [], "CpuCore": []}, context=context,
        )

    assert context.candidates[0].top_module == "AXIWrapper"
    assert context.candidates[0].roles == ["first_heuristic"]
    assert context.candidates[0].status == "failure"


def test_ranked_repository_top_is_attempted_before_microstage_fallback(tmp_path):
    names = ["CpuCore", "ibex_top", "ibex_wb_stage", "ibex_fpga_top", "ibex_top_tb"]
    for name in names:
        (tmp_path / f"{name}.sv").write_text(f"module {name}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="ibex_min", max_candidates=5,
                         config_path=tmp_path / "config")
    context.cache["heuristic_first_top"] = "CpuCore"
    attempted = []

    def compile_attempt(**kwargs):
        top = kwargs["top_module"]
        attempted.append(top)
        # A small stage would compile, but is not a valid CPU fallback.
        return (0 if top == "ibex_wb_stage" else 1, f"{top} lint result",
                [f"{top}.sv"], set(), f"verilator --top-module {top}")

    with patch("processor_discover.core.config_generator.verilator_incremental",
               side_effect=compile_attempt):
        result = try_incremental_approach(
            str(tmp_path), "ibex_min", names,
            [(name, f"{name}.sv") for name in names],
            {name: [] for name in names}, context=context,
        )

    assert attempted == ["CpuCore", "ibex_top"]
    assert [candidate.top_module for candidate in context.candidates] == attempted
    assert [candidate.status for candidate in context.candidates] == ["failure", "failure"]
    assert result[-1] is False


def test_repository_top_preservation_respects_candidate_limit(tmp_path):
    names = ["CpuCore", "CpuOther", "ibex_top"]
    for name in names:
        (tmp_path / f"{name}.sv").write_text(f"module {name}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="ibex_min", max_candidates=2,
                         config_path=tmp_path / "config")
    with patch("processor_discover.core.config_generator.verilator_incremental",
               return_value=(1, "lint failed", [], set(), "verilator")) as run:
        try_incremental_approach(
            str(tmp_path), "ibex_min", names,
            [(name, f"{name}.sv") for name in names],
            {name: [] for name in names}, context=context,
        )

    assert [call.kwargs["top_module"] for call in run.call_args_list] == names[:2]


def test_connected_integration_scaffold_does_not_spend_cpu_candidate_budget(tmp_path):
    names = ["openC910", "ct_core", "rv_integration_platform", "ct_top"]
    paths = {"openC910": "gen_rtl/cpu/rtl/openC910.v",
             "ct_core": "gen_rtl/cpu/rtl/ct_core.v",
             "rv_integration_platform": "smart_run/rv_integration_platform.v",
             "ct_top": "gen_rtl/cpu/rtl/ct_top.v"}
    for name in names:
        source = tmp_path / paths[name]
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"module {name}; endmodule\n")
    graph = {name: [f"dep{i}" for i in range(5)] for name in names}
    context = RunContext(repo_root=tmp_path, repo_name="openc910", max_candidates=3)
    context.cache["heuristic_first_top"] = "openC910"
    attempts = []

    def compile_attempt(**kwargs):
        top = kwargs["top_module"]
        attempts.append(top)
        return (0 if top == "ct_top" else 1, "lint result", [paths[top]], set(), ["verilator"])

    with patch("processor_discover.core.config_generator.verilator_incremental",
               side_effect=compile_attempt):
        result = try_incremental_approach(
            str(tmp_path), "openc910", [(name, paths[name]) for name in names],
            [(name, paths[name]) for name in names], graph, context=context,
        )

    assert attempts == ["openC910", "ct_top", "ct_core"]
    assert result[3:] == ("ct_top", True)


def test_failed_cpu_does_not_publish_a_linting_helper_as_fallback(tmp_path):
    names = ["CpuCore", "riscv_crypto_aes_fwd_sbox", "fp_sqrt_core",
             "cluster_clock_and2", "snowflake_system_bus", "muntjac_backend",
             "core_arbiter"]
    for name in names:
        (tmp_path / f"{name}.sv").write_text(f"module {name}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="example", max_candidates=7,
                         config_path=tmp_path / "config")
    context.cache["heuristic_first_top"] = "CpuCore"
    context.cache["ranking"] = [{"top_module": name, "kind": "cpu_core"} for name in names]

    def compile_attempt(**kwargs):
        top = kwargs["top_module"]
        return (1 if top == "CpuCore" else 0, "lint result", [f"{top}.sv"], set(),
                ["verilator", "--top-module", top])

    with patch("processor_discover.core.config_generator.verilator_incremental",
               side_effect=compile_attempt) as run:
        result = try_incremental_approach(
            str(tmp_path), "example", names,
            [(name, f"{name}.sv") for name in names], {}, context=context,
        )

    assert [call.kwargs["top_module"] for call in run.call_args_list] == ["CpuCore"]
    assert result[-1] is False
    assert is_functional_unit_name("riscv_crypto_aes_fwd_sbox")
    assert is_functional_unit_name("fp_sqrt_core")
    assert is_peripheral_like_name("cluster_clock_and2")
    assert is_peripheral_like_name("snowflake_system_bus")
    assert is_micro_stage_name("muntjac_backend")
    assert is_functional_unit_name("core_arbiter")


def test_missing_source_is_retained_without_claiming_a_command_ran(tmp_path):
    context = RunContext(repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "config")
    context.cache["heuristic_first_top"] = "CpuCore"
    try_incremental_approach(
        str(tmp_path), "demo", ["CpuCore"], [("CpuCore", "missing.sv")],
        {"CpuCore": []}, context=context,
    )
    candidate = context.candidates[0]
    assert candidate.roles == ["first_heuristic"]
    assert candidate.files == ["missing.sv"]
    assert candidate.compile_command == ""
    assert "Missing source" in (tmp_path / "config/discovery/demo/logs/missing-source-1.log").read_text()


def test_each_failed_verilator_candidate_keeps_its_source_set_and_log(tmp_path):
    for top in ("Requested", "Heuristic"):
        (tmp_path / f"{top}.sv").write_text(f"module {top}; endmodule\n")
    context = RunContext(
        repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "configs",
        top_module_override="Requested",
    )
    context.cache["heuristic_first_top"] = "Heuristic"

    def failed_attempt(**kwargs):
        top = kwargs["top_module"]
        return 1, f"error: {top} failed", [f"{top}.sv"], set(), ["verilator", "--top-module", top]

    with patch("processor_discover.core.config_generator.verilator_incremental", side_effect=failed_attempt):
        try_incremental_approach(
            str(tmp_path), "demo", ["Requested", "Heuristic"],
            [("Requested", "Requested.sv"), ("Heuristic", "Heuristic.sv")],
            {"Requested": [], "Heuristic": []},
            top_module_override="Requested", context=context,
        )

    assert len(context.candidates) == 2
    assert [candidate.files for candidate in context.candidates] == [
        ["Requested.sv"], ["Heuristic.sv"],
    ]
    assert len({candidate.log_path for candidate in context.candidates}) == 2
    for candidate in context.candidates:
        assert candidate.top_module in Path(candidate.log_path).read_text()


def test_verilator_retry_diagnostics_bind_to_producing_calls(tmp_path):
    (tmp_path / "core.sv").write_text("module CpuCore; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo")
    logs = [
        "%Error: core.sv:1:1: first syntax error\nerror: unusual first detail",
        "%Error: core.sv:1:2: second syntax error",
    ]

    def failed_attempt(**kwargs):
        for index, log in enumerate(logs):
            kwargs["invocations"].append(CandidateInvocationRecord(
                command="verilator", argv=["verilator", "--lint-only", "core.sv"],
                raw_log=log, exit_code=0 if index == 0 else 1,
                outcome="success" if index == 0 else "failure",
            ))
        return 1, logs[-1], ["core.sv"], set(), ["verilator", "--lint-only", "core.sv"]

    with patch("processor_discover.core.config_generator.verilator_incremental", side_effect=failed_attempt):
        try_incremental_approach(
            str(tmp_path), "demo", ["CpuCore"], [("CpuCore", "core.sv")],
            {"CpuCore": []}, context=context,
        )

    candidate = context.candidates[0]
    assert [call.invocation_index for call in candidate.invocations] == [1, 2]
    assert [diag.invocation_id for diag in candidate.diagnostics] == [
        candidate.invocations[0].invocation_id,
        candidate.invocations[0].invocation_id,
        candidate.invocations[1].invocation_id,
    ]
    assert candidate.invocations[0].invocation_id != candidate.invocations[1].invocation_id
    assert [diag.category for diag in candidate.diagnostics] == [
        "syntax_error", "unknown", "syntax_error",
    ]
    assert all(diag.candidate_id == candidate.candidate_id for diag in candidate.diagnostics)
    assert all(diag.source_context == "module CpuCore; endmodule" for diag in candidate.diagnostics if diag.file)
    report = build_discovery_report("demo", "", context.candidates, repo_root=str(tmp_path))
    saved = json.loads(Path(save_discovery_report(report, str(tmp_path / "report"), "demo")).read_text())
    saved_candidate = saved["candidates"][0]
    assert [diag["invocation_id"] for diag in saved_candidate["diagnostics"]] == [
        saved_candidate["invocations"][0]["invocation_id"],
        saved_candidate["invocations"][0]["invocation_id"],
        saved_candidate["invocations"][1]["invocation_id"],
    ]


def test_candidate_limit_reports_untried_heuristic(tmp_path):
    for name in ("Requested", "CpuCore"):
        (tmp_path / f"{name}.sv").write_text(f"module {name}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo", max_candidates=1,
                         top_module_override="Requested", config_path=tmp_path / "config")
    context.cache["heuristic_first_top"] = "CpuCore"
    with patch("processor_discover.core.config_generator.verilator_incremental",
               return_value=(1, "error: failed", ["Requested.sv"], set(), ["verilator"])) as run:
        try_incremental_approach(str(tmp_path), "demo", ["Requested", "CpuCore"],
                                 [("Requested", "Requested.sv"), ("CpuCore", "CpuCore.sv")],
                                 {}, context=context)
    assert run.call_count == 1
    assert [candidate.top_module for candidate in context.candidates] == ["Requested"]
    assert context.stop_reason == "candidate_limit"
    report = DiscoveryReport(candidates=context.candidates, stop_reason=context.stop_reason,
                             untried_candidates=context.untried_candidates).to_dict()
    assert report["untried_candidates"] == [{"top_module": "CpuCore", "reason": "candidate_limit"}]


def test_deadline_between_candidates_retains_completed_success(tmp_path):
    for name in ("CpuCore", "CpuOther"):
        (tmp_path / f"{name}.sv").write_text(f"module {name}; endmodule\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "config",
                         run_timeout=2)
    context.start_deadline()

    def expire_after_first(**kwargs):
        context.deadline = time.monotonic() - 1
        return 0, "lint passed", ["CpuCore.sv"], set(), ["verilator"]

    with patch("processor_discover.core.config_generator.verilator_incremental",
               side_effect=expire_after_first) as run:
        result = try_incremental_approach(str(tmp_path), "demo", ["CpuCore", "CpuOther"],
                                          [("CpuCore", "CpuCore.sv"), ("CpuOther", "CpuOther.sv")],
                                          {}, context=context)
    assert run.call_count == 1
    assert [candidate.top_module for candidate in context.candidates] == ["CpuCore"]
    assert context.candidates[0].status == "compilation_success"
    assert result[-1] is True
    assert context.stop_reason == "run_timeout"
    assert context.untried_candidates == [{"top_module": "CpuOther", "reason": "run_timeout"}]


def test_expired_deadline_saves_stop_report_without_usable_config(tmp_path):
    (tmp_path / "CpuCore.sv").write_text("module CpuCore; endmodule\n")
    output = tmp_path / "config"
    context = RunContext(repo_root=tmp_path, repo_name="demo", run_timeout=1)
    context.deadline = time.monotonic() - 1
    with patch("processor_discover.core.config_generator._handle_dependency_manager", return_value=False), patch(
        "processor_discover.core.config_generator.verilator_incremental",
        side_effect=AssertionError("expired run launched Verilator"),
    ):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", context=context,
        )
    report = json.loads((output / "discovery/demo/report.json").read_text())
    assert result["is_simulable"] is False
    assert report["stop_reason"] == "run_timeout"
    assert report["successful_candidate"] is None
    assert not (output / "demo.json").exists()


def test_verilator_dependency_probe_uses_run_budget_and_records_timeout(tmp_path):
    context = RunContext(repo_root=tmp_path, run_timeout=1)
    context.deadline = time.monotonic() + 0.2
    invocations = []
    observed_timeouts = []

    def timed_out_probe(cmd, cwd, timeout, *, invocations, source_files):
        observed_timeouts.append(timeout)
        invocations.append(CandidateInvocationRecord(
            command="verilator", argv=cmd, source_files=source_files,
            raw_log="partial probe output", outcome="timeout", exit_code=1,
        ))
        return 1, "partial probe output"

    with patch.object(verilator_runner, "_build_verilator_cmd", return_value=["verilator"]), patch.object(
        verilator_runner, "_run", side_effect=timed_out_probe,
    ):
        selected = verilator_runner._try_package_candidates(
            "pkg", ["pkg1.sv", "pkg2.sv"], ["core.sv"], set(), str(tmp_path),
            "CpuCore", "1800-2023", [], 30, context, invocations,
        )

    assert selected is None
    assert len(observed_timeouts) == 1 and 0 < observed_timeouts[0] < 1
    assert context.stop_reason == "run_timeout"
    assert invocations[0].source_files == ["core.sv", "pkg1.sv"]
    assert invocations[0].raw_log == "partial probe output"
