from pathlib import Path
from unittest.mock import patch

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, RunContext
from processor_discover.runners.ghdl_runner import incremental_compilation


def test_missing_source_candidate_contract_matches_frontends(tmp_path):
    import json
    import pytest
    from jsonschema import ValidationError, validate

    schema = json.loads(Path("schemas/report-schema-v1.json").read_text())
    for tool, source, level in (("verilator", "Missing.sv", "lint"),
                                ("ghdl", "Missing.vhd", "analyze_elaborate")):
        message = f"Missing source file: {source}"
        candidate = CandidateResult(
            top_module="Missing", top_file=source, files=[source],
            errors=[message], status="failure",
            invocations=[CandidateInvocationRecord(
                command=tool, outcome="skipped", reason=message,
                raw_log=message, exit_code=-1,
            )],
        ).to_dict()
        validate({"report_schema_version": "1.0", "repo_name": "demo",
                  "candidates": [candidate]}, schema)
        assert candidate["validation_level"] == level
        assert candidate["diagnostics"][0]["raw_message"] == message
        assert candidate["diagnostics"][0]["invocation_id"] == candidate["invocations"][0]["invocation_id"]
        invalid = {**candidate, "validation_level": "simulation"}
        with pytest.raises(ValidationError):
            validate({"report_schema_version": "1.0", "repo_name": "demo",
                      "candidates": [invalid]}, schema)
    assert CandidateResult(files=["Unvalidated.sv"], status="inconclusive").validation_level is None


def test_ghdl_preserves_failed_requested_attempt_and_first_heuristic(tmp_path):
    for name in ("Requested", "CpuCore"):
        (tmp_path / f"{name}.vhd").write_text(f"entity {name} is end entity;\n")
    config_dir = tmp_path / "configs"
    context = RunContext(
        repo_root=tmp_path,
        repo_name="demo",
        repository_url="https://example.invalid/demo.git",
        config_path=config_dir,
        top_module_override="Requested",
    )
    context.cache["heuristic_first_top"] = "CpuCore"

    def compile_attempt(_root, _repo, top, *_args, **_kwargs):
        if top == "Requested":
            return 1, "error: missing entity", ["Requested.vhd"], [], "ghdl -a Requested.vhd"
        return 0, "analysis and elaboration passed", ["CpuCore.vhd"], [], "ghdl -e CpuCore"

    with patch(
        "processor_discover.runners.ghdl_runner.compile_incremental",
        side_effect=compile_attempt,
    ):
        result = incremental_compilation(
            str(tmp_path), "demo", ["Requested", "CpuCore"],
            [("Requested", "Requested.vhd"), ("CpuCore", "CpuCore.vhd")],
            context=context,
        )

    assert result[0] is True and result[3] == "CpuCore"
    assert [candidate.roles for candidate in context.candidates] == [
        ["requested"], ["first_heuristic"],
    ]
    assert context.candidates[0].errors == ["error: missing entity"]
    assert Path(context.candidates[0].log_path).read_text() == "error: missing entity"
    assert (config_dir / "discovery/demo/candidates/demo_Requested_attempt1.json").is_file()


def test_ghdl_no_success_preserves_each_failure(tmp_path):
    for name in ("Requested", "CpuCore"):
        (tmp_path / f"{name}.vhd").write_text(f"entity {name} is end entity;\n")
    context = RunContext(
        repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "configs",
        top_module_override="Requested",
    )
    context.cache["heuristic_first_top"] = "CpuCore"
    with patch(
        "processor_discover.runners.ghdl_runner.compile_incremental",
        side_effect=lambda _root, _repo, top, *_args, **_kwargs: (
            1, f"error: {top} failed", [f"{top}.vhd"], [], f"ghdl -a {top}.vhd"
        ),
    ):
        result = incremental_compilation(
            str(tmp_path), "demo", ["Requested", "CpuCore"],
            [("Requested", "Requested.vhd"), ("CpuCore", "CpuCore.vhd")],
            context=context,
        )

    assert result[0] is False
    assert len(context.candidates) == 2
    assert all(candidate.status == "failure" for candidate in context.candidates)
    assert len(list((tmp_path / "configs/discovery/demo/candidates").glob("*.json"))) == 2


def test_ghdl_diagnostics_bind_to_each_analyze_retry_and_elaboration(tmp_path):
    source = tmp_path / "CpuCore.vhd"
    source.write_text("entity CpuCore is end entity;\n")
    context = RunContext(repo_root=tmp_path, repo_name="demo")
    logs = [
        'CpuCore.vhd:1:1:error: no declaration for "first"',
        'CpuCore.vhd:1:2:error: syntax error near retry',
        'opaque elaboration failure',
    ]

    def compile_attempt(_root, _repo, _top, *_args, **kwargs):
        calls = kwargs["invocations"]
        for argv, log in zip((
            ["ghdl", "-a", "CpuCore.vhd"],
            ["ghdl", "-a", "CpuCore.vhd"],
            ["ghdl", "-e", "CpuCore"],
        ), logs):
            calls.append(CandidateInvocationRecord(
                command="ghdl", argv=argv, raw_log=log,
                outcome="failure", exit_code=1,
            ))
        return 1, logs[-1], ["CpuCore.vhd"], [], ["ghdl", "-e", "CpuCore"]

    with patch("processor_discover.runners.ghdl_runner.compile_incremental", side_effect=compile_attempt):
        incremental_compilation(
            str(tmp_path), "demo", ["CpuCore"], [("CpuCore", "CpuCore.vhd")],
            context=context,
        )

    candidate = context.candidates[0]
    assert [inv.invocation_index for inv in candidate.invocations] == [1, 2, 3]
    assert [diag.invocation_id for diag in candidate.diagnostics] == [
        inv.invocation_id for inv in candidate.invocations
    ]
    assert [diag.raw_message for diag in candidate.diagnostics] == [
        logs[0], logs[1], logs[-1],
    ]
    assert [diag.category for diag in candidate.diagnostics] == [
        "missing_entity", "syntax_error", "unknown",
    ]
    assert candidate.diagnostics[-1].recovery_class == "none"
    assert all(diag.candidate_id == candidate.candidate_id for diag in candidate.diagnostics)
    assert candidate.diagnostics[0].source_context == source.read_text().strip()


def test_missing_requested_vhdl_entity_has_partial_result(tmp_path):
    (tmp_path / "CpuCore.vhd").write_text("entity CpuCore is end entity;\n")
    context = RunContext(
        repo_root=tmp_path, repo_name="demo", config_path=tmp_path / "configs",
        top_module_override="Missing",
    )
    context.cache["heuristic_first_top"] = "CpuCore"
    with patch(
        "processor_discover.runners.ghdl_runner.compile_incremental",
        return_value=(0, "ok", ["CpuCore.vhd"], [], "ghdl -e CpuCore"),
    ):
        result = incremental_compilation(
            str(tmp_path), "demo", ["Missing", "CpuCore"],
            [("CpuCore", "CpuCore.vhd")], context=context,
        )

    assert result[0] is True
    missing = context.candidates[0]
    assert missing.roles == ["requested"]
    assert missing.to_dict()["validation_level"] == "analyze_elaborate"
    assert missing.status == "failure"
    assert missing.diagnostics[0].raw_message == missing.errors[0]
    assert missing.diagnostics[0].invocation_id == missing.invocations[0].invocation_id
    assert missing.compile_command == "" and missing.exit_code is None
    assert Path(missing.log_path).is_file()
    assert (tmp_path / "configs/discovery/demo/candidates/demo_Missing_attempt1.json").is_file()
