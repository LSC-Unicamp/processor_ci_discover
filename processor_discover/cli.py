"""CLI entrypoint for processor CI config discovery."""

import argparse
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path

from processor_discover.utils.log import print_red


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------
EXIT_SUCCESS = 0          # validated
EXIT_NO_SUCCESS = 10      # no validated candidate after completed search
EXIT_BLOCKED = 11         # blocked / inconclusive (timeout, unavailable dep, resource limit)
EXIT_TOOL_FAILURE = 12    # internal / tool launch failure
EXIT_LEGACY_FAIL = 1      # legacy: not simulable

# ---------------------------------------------------------------------------
# CLI result statuses (machine-readable)
# ---------------------------------------------------------------------------
STATUS_VALIDATED = "validated"
STATUS_NO_SUCCESS = "no_success"
STATUS_BLOCKED = "blocked"
STATUS_TOOL_FAILURE = "tool_failure"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _positive_number(value: str) -> float:
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("value must be positive and finite")
    return number


def _positive_integer(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("value must be positive")
    return number


def _build_cli_result(
    config: dict,
    report_path: str | None,
    report_data: dict | None,
    canonical_config_path: str | None = None,
) -> dict:
    """Build the machine-readable CLI result object.

    Parameters
    ----------
    config : dict
        The config dict returned by ``generate_processor_config`` (may be empty).
    report_path : str or None
        Path to the saved discovery report, if available.
    report_data : dict or None
        Parsed report data, if available.
    """
    # Determine status from report first, then config fallback
    if report_data is not None:
        final_status = report_data.get("final_status", "no_success")
    elif config and config.get("is_simulable"):
        final_status = "success"
    else:
        final_status = "no_success"

    if final_status == "success":
        status = STATUS_VALIDATED
    elif final_status == "blocked":
        status = STATUS_BLOCKED
    else:
        status = STATUS_NO_SUCCESS

    # Validation level
    validation_level = "none"
    if config:
        discovery = config.get("discovery", {})
        if isinstance(discovery, dict):
            gate = discovery.get("validation_gate") or discovery.get("validation") or {}
            validation_level = gate.get("level", "none") or "none"

    # Selected candidate
    selected_candidate_id = None
    if report_data is not None:
        sc = report_data.get("successful_candidate")
        if isinstance(sc, dict):
            selected_candidate_id = sc.get("candidate_id")

    # Only expose the canonical file actually published for this run.
    if status != STATUS_VALIDATED or not canonical_config_path or not os.path.isfile(canonical_config_path):
        canonical_config_path = None

    # Stop reason
    stop_reason = "none"
    if report_data is not None:
        stop_reason = report_data.get("stop_reason", "none") or "none"

    # Diagnostic count
    diagnostic_count = 0
    if report_data is not None:
        for cand in report_data.get("candidates", []):
            diagnostic_count += len(cand.get("diagnostics", []))

    return {
        "status": status,
        "validation_level": validation_level,
        "selected_candidate_id": selected_candidate_id,
        "canonical_config_path": canonical_config_path,
        "report_path": report_path,
        "stop_reason": stop_reason,
        "diagnostic_count": diagnostic_count,
    }


def _print_text_mode(result: dict) -> None:
    """Print one stable summary line followed by available paths."""
    status = result["status"]
    if status == STATUS_VALIDATED:
        print(f"Discovery completed: validated")
    elif status == STATUS_BLOCKED:
        print(f"Discovery completed: blocked")
    elif status == STATUS_NO_SUCCESS:
        print(f"Discovery completed: no_success")
    else:
        print(f"Discovery completed: tool_failure")

    if result.get("canonical_config_path"):
        print(f"config={result['canonical_config_path']}")
    if result.get("report_path"):
        print(f"report={result['report_path']}")
    if result.get("selected_candidate_id"):
        print(f"candidate={result['selected_candidate_id']}")


def _exit_code_for_status(status: str) -> int:
    if status == STATUS_VALIDATED:
        return EXIT_SUCCESS
    elif status == STATUS_NO_SUCCESS:
        return EXIT_NO_SUCCESS
    elif status == STATUS_BLOCKED:
        return EXIT_BLOCKED
    elif status == STATUS_TOOL_FAILURE:
        return EXIT_TOOL_FAILURE
    return EXIT_LEGACY_FAIL


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for config discovery."""
    parser = argparse.ArgumentParser(description="Generate processor configurations")

    parser.add_argument(
        "-u",
        "--processor-url",
        type=str,
        required=True,
        help="URL of the processor repository",
    )
    parser.add_argument(
        "-p",
        "--config-path",
        type=str,
        default="config/",
        help="Path to save the configuration file",
    )
    parser.add_argument(
        "-g",
        "--plot-graph",
        action="store_true",
        help="Plot the module dependency graph",
    )
    parser.add_argument(
        "-a",
        "--add-to-config",
        action="store_true",
        help="Add the generated configuration to a central config file",
    )
    parser.add_argument(
        "-l",
        "--local-repo",
        type=str,
        default=None,
        help="Path to local repository (skips cloning if provided)",
    )
    parser.add_argument(
        "-t",
        "--top-module",
        type=str,
        default=None,
        help="Force a specific top module (tried first, then falls back to heuristics on failure)",
    )
    parser.add_argument(
        "--core-name",
        type=str,
        default=None,
        help="Override config and clone folder name (owner_repo is recommended for collisions)",
    )
    parser.add_argument(
        "--top-file",
        type=str,
        default=None,
        help="Select the source file when multiple files declare the requested top module",
    )
    parser.add_argument(
        "--dependency-target",
        type=str,
        default=None,
        help="Select a dependency-manager target (for example a Bender target)",
    )
    parser.add_argument(
        "--max-candidates",
        type=_positive_integer,
        default=3,
        help="Maximum attempted distinct configurations (default: 3)",
    )
    parser.add_argument(
        "--run-timeout",
        type=_positive_number,
        default=None,
        help="HDL validation wall-clock budget in seconds (default: unlimited)",
    )
    parser.add_argument(
        "--output-mode",
        type=str,
        choices=["legacy", "json", "text"],
        default="legacy",
        help="Output mode: legacy (default), json (machine-readable stdout), text (human summary)",
    )

    return parser


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int | None:
    """Run the config discovery CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        from processor_discover.core.config_generator import (
            generate_processor_config,
        )
        from processor_discover.core.api import RunContext

        run_context: RunContext | None = None
        if args.output_mode != "legacy":
            run_context = RunContext(
                repo_root=Path("."),
                max_candidates=args.max_candidates,
                run_timeout=args.run_timeout,
            )

        if args.output_mode != "legacy":
            # Keep human progress away from the machine result on stdout.
            with redirect_stdout(sys.stderr):
                config = generate_processor_config(
                    args.processor_url,
                    args.config_path,
                    args.plot_graph,
                    args.add_to_config,
                    args.local_repo,
                    args.top_module,
                    context=run_context,
                    core_name=args.core_name,
                    top_file_override=args.top_file,
                    dependency_target=args.dependency_target,
                    max_candidates=args.max_candidates,
                    run_timeout=args.run_timeout,
                )
        else:
            config = generate_processor_config(
                args.processor_url,
                args.config_path,
                args.plot_graph,
                args.add_to_config,
                args.local_repo,
                args.top_module,
                core_name=args.core_name,
                top_file_override=args.top_file,
                dependency_target=args.dependency_target,
                max_candidates=args.max_candidates,
                run_timeout=args.run_timeout,
            )

        # ---- Legacy mode: keep existing behaviour exactly ----
        if args.output_mode == "legacy":
            print("Result: ")
            print(json.dumps(config, indent=4))
            return 0 if config and config.get("is_simulable") else 1

        # ---- Non-legacy modes: build result object ----
        config = config or {}

        # Use only the report saved by this invocation. A pre-existing report
        # in the output directory cannot establish this run's status.
        report_path = run_context.report_path
        report_data = run_context.report_data
        if not report_path or report_data is None:
            raise RuntimeError("discovery report was not saved")
        canonical_path = None
        if config.get("is_simulable"):
            name = config.get("name") or run_context.repo_name
            if name:
                canonical_path = str(Path(args.config_path) / f"{name}.json")

        result = _build_cli_result(config, report_path, report_data, canonical_path)
        if result["status"] == STATUS_VALIDATED and result["canonical_config_path"] is None:
            raise RuntimeError("validated configuration was not published")

        if args.output_mode == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            _print_text_mode(result)

        return _exit_code_for_status(result["status"])

    except Exception as e:
        if args.output_mode == "legacy":
            print_red(f"[ERROR] {e}")
        else:
            diagnostic = " ".join(str(e).split())[:500]
            print(f"[ERROR] {diagnostic or type(e).__name__}", file=sys.stderr)
        if os.path.exists("temp"):
            shutil.rmtree("temp")

        # Even on failure, JSON mode emits exactly one result object.
        if args.output_mode != "legacy":
            failure_result = {
                "status": STATUS_TOOL_FAILURE,
                "validation_level": "none",
                "selected_candidate_id": None,
                "canonical_config_path": None,
                "report_path": None,
                "stop_reason": "none",
                "diagnostic_count": 0,
            }
            if args.output_mode == "json":
                print(json.dumps(failure_result, ensure_ascii=False))
            else:
                _print_text_mode(failure_result)
            return EXIT_TOOL_FAILURE

        return EXIT_LEGACY_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
