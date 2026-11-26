"""Bluespec invocation evidence in the saved discovery report."""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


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

    call_num = [0]

    def side_effect(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", [])
        if isinstance(cmd, list) and cmd[0] == "verilator":
            m = MagicMock()
            m.returncode = 0
            m.stdout = ""
            m.stderr = ""
            return m
        call_num[0] += 1
        m = MagicMock()
        if call_num[0] == 1:
            # First bsc attempt: missing package dependency
            m.returncode = 1
            m.stdout = ""
            m.stderr = 'Error: Cannot find package "Helper"\\n'
        else:
            # Second bsc attempt (after adding include dir): success
            m.returncode = 0
            m.stdout = "Generated Verilog\\n"
            m.stderr = ""
        return m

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
        patch("os.path.isfile", return_value=True),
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


@pytest.mark.parametrize("failure, outcome", [
    (FileNotFoundError("bsc missing"), "unavailable"),
    (subprocess.TimeoutExpired(["bsc"], 1), "timeout"),
])
def test_e2e_failed_bsc_keeps_inconclusive_report(tmp_path: Path, failure, outcome):
    _write_bsv(tmp_path, "Top.bsv", "module mkTop() ; endmodule\n")
    output = tmp_path / "output"
    with patch("subprocess.run", side_effect=failure):
        config = generate_processor_config(
            url="https://example.invalid/demo", config_path=str(output),
            local_repo=str(tmp_path), core_name="demo_repo", add_to_config=False,
        )
    assert config["discovery"]["has_successful_candidate"] is False
    report = json.loads((output / "discovery" / "demo_repo" / "report.json").read_text())
    candidate = report["candidates"][0]
    assert candidate["status"] == "inconclusive"
    assert candidate["exit_code"] is None
    assert candidate["errors"]
    assert candidate["invocations"][0]["outcome"] == outcome
    assert candidate["invocations"][0]["exit_code"] is None
