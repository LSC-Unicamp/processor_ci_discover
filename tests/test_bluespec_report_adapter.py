"""Bluespec invocation evidence in the saved discovery report."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.generation.preparation_execution import PreparationCommandResult


def _write_bsv(root: Path, name: str, content: str) -> None:
    (root / name).write_text(content)


def test_e2e_bluespec_branch_saved_report(tmp_path: Path):
    """Call the .bsv branch of config_generator through generate_processor_config,
    verify the saved report on disk contains the expected invocations, and
    validate that CandidateResult.exit_code / errors reflect the actual gate."""

    try:
        import jsonschema  # noqa: F401
    except ImportError:
        pytest.skip("jsonschema not installed")

    # Create BSV files with mk-prefixed module names so extract_bluespec_modules
    # picks them up (the module extractor filters for 'mk' prefix).
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    _write_bsv(tmp_path, "ALU.bsv", "module mkALU() ; endmodule\n")

    config_path = tmp_path / "output"

    def side_effect(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", [])
        if isinstance(cmd, list) and cmd[0] == "verilator":
            m = MagicMock()
            m.returncode = 0
            m.stdout = ""
            m.stderr = ""
            return m
        m = MagicMock()
        m.returncode = 1 if cmd[0] == "git" else 0
        m.stdout = "" if cmd[0] == "git" else "tool 1.0\n"
        m.stderr = ""
        return m

    attempts = []

    def sandbox_bsc(argv, **kwargs):
        attempts.append(list(argv))
        if len(attempts) == 1:
            output = b'Error: Cannot find package "Helper"\n'
            return PreparationCommandResult("failure", 1, output, len(output), 0.01, True, ())
        (kwargs["scratch_root"] / "mkTop.v").write_text("module mkTop; endmodule\n")
        output = b"Generated Verilog\n"
        return PreparationCommandResult("success", 0, output, len(output), 0.01, True, ())

    with (
        patch("subprocess.run", side_effect=side_effect),
        patch(
            "processor_discover.lang.bluespec_manager.parse_bsc_errors",
            return_value={
                "packages": ["Helper"],
                "types": [],
                "variables": [],
                "macros": [],
                "includes": [],
            },
        ),
        patch(
            "processor_discover.lang.bluespec_manager.find_bsv_package_file",
            side_effect=lambda d, p, f: "Helper_dir",
        ),
        patch("shutil.which", return_value="/usr/bin/verilator"),
        patch("processor_discover.core.config_generator.run_preparation_command", side_effect=sandbox_bsc),
    ):
        config = generate_processor_config(
            url="https://example.invalid/demo",
            config_path=str(config_path),
            local_repo=str(tmp_path),
            core_name="demo_repo",
            plot_graph=False,
            add_to_config=True,
            max_candidates=1,
        )

    # --- Read the saved report from disk (not manually rebuilt) ---
    report_path = config_path / "discovery" / "demo_repo" / "report.json"
    assert report_path.exists(), f"Report not saved at {report_path}"

    schema_path = (
        Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
    )
    schema = json.loads(schema_path.read_text())
    data = json.loads(report_path.read_text())
    jsonschema.validate(data, schema)

    # --- Assertions that exercise the gate-correctness requirements ---

    candidates = data["candidates"]
    assert len(candidates) >= 1

    # Failed BSC attempt, successful BSC retry, then generated RTL lint.
    assert len(candidates[0]["invocations"]) == 3
    assert len(attempts) == 2
    recipes = data["catalog_proposals"]["recipes"]
    assert [recipe["argv"] for recipe in recipes] == attempts
    assert all(recipe["source_files"] == ["ALU.bsv", "Top.bsv"] for recipe in recipes)
    assert all(recipe["review_state"] == "reviewed" and
               recipe["review_reference"] == "bluespec-reviewed-bsc-v1" for recipe in recipes)

    # First invocation is a failure, second is success
    assert candidates[0]["invocations"][0]["outcome"] == "failure"
    assert candidates[0]["invocations"][1]["outcome"] == "success"
    assert candidates[0]["invocations"][2]["command"] == "verilator"
    assert candidates[0]["invocations"][2]["outcome"] == "success"

    # exit_code in the second (successful) invocation is 0
    assert candidates[0]["invocations"][1]["exit_code"] == 0

    # The first attempt has a reason from the evidence
    assert candidates[0]["invocations"][0]["reason"]
    reason_lower = candidates[0]["invocations"][0]["reason"].lower()
    assert "failed" in reason_lower or "compilation" in reason_lower or "error" in reason_lower

    # Errors list is empty when at least one attempt succeeded
    # (config_generator logic: errors only set when ALL attempts fail)
    assert candidates[0]["errors"] == []

    # Every invocation has the required bsc fields
    for inv in candidates[0]["invocations"][:2]:
        assert inv["command"] == "bsc"
        assert inv["argv"]
        assert "exit_code" in inv
        assert "outcome" in inv
        assert "reason" in inv
        assert "raw_log" in inv
        assert "cwd" in inv

    # Report-level: compilation_success because at least one attempt succeeded
    assert candidates[0]["status"] == "compilation_success"
    assert candidates[0]["exit_code"] == 0


@pytest.mark.parametrize("outcome", ["unavailable", "timeout"])
def test_e2e_failed_bsc_keeps_inconclusive_report(tmp_path: Path, outcome):
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    sandbox = PreparationCommandResult("timeout", None, b"partial\n", 8, 0.01, True, ())
    with patch("shutil.which", side_effect=lambda tool: None if tool == "bsc" and outcome == "unavailable" else "/usr/bin/bsc"), patch(
        "processor_discover.core.config_generator.run_preparation_command", return_value=sandbox
    ) as run:
        config = generate_processor_config(
            url="https://example.invalid/demo", config_path=str(output),
            local_repo=str(tmp_path), core_name="demo_repo", add_to_config=False,
        )
    if outcome == "unavailable":
        run.assert_not_called()
    assert config["discovery"]["has_successful_candidate"] is False
    report = json.loads((output / "discovery" / "demo_repo" / "report.json").read_text())
    candidate = report["candidates"][0]
    assert candidate["status"] == "inconclusive"
    assert candidate["exit_code"] is None
    assert candidate["errors"]
    assert candidate["invocations"][0]["outcome"] == outcome
    assert candidate["invocations"][0]["exit_code"] is None
    recipes = report["catalog_proposals"]["recipes"]
    if outcome == "unavailable":
        assert recipes and all(recipe["review_state"] == "unreviewed" and
                               recipe["review_reference"] is None for recipe in recipes)
