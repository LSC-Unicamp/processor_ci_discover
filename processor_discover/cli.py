"""CLI entrypoint for processor CI config discovery."""

import argparse
import json
import os
import shutil
import sys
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
            validation_level = discovery.get("validation", {}).get("level", "none") or "none"

    # Selected candidate
    selected_candidate_id = None
    if report_data is not None:
        sc = report_data.get("successful_candidate")
        if isinstance(sc, dict):
            selected_candidate_id = sc.get("candidate_id")

    # Canonical config path (only for validated runs when file exists)
    canonical_config_path = None
    if status == STATUS_VALIDATED and config:
        repo_name = config.get("repository", "") or config.get("repo_name", "")
        if repo_name:
            candidate_path = os.path.join(
                str(Path(config.get("config_path", "config"))),
                f"{repo_name}.json",
            )
            if os.path.isfile(candidate_path):
                canonical_config_path = candidate_path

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


def _detect_report_path(config_path: str, repo_name: str) -> str | None:
    """Heuristically locate the saved discovery report on disk."""
    candidate = os.path.join(config_path, "discovery", repo_name, "report.json")
    if os.path.isfile(candidate):
        return candidate
    # Fallback: look in config_path/discovery/ for any report.json
    discovery_dir = os.path.join(config_path, "discovery")
    if os.path.isdir(discovery_dir):
        for entry in sorted(os.listdir(discovery_dir)):
            rp = os.path.join(discovery_dir, entry, "report.json")
            if os.path.isfile(rp):
                return rp
    return None


def _load_report(report_path: str | None) -> dict | None:
    if report_path and os.path.isfile(report_path):
        try:
            with open(report_path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
    return None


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
            # Redirect generator progress (print calls) to stderr.
            old_stdout = sys.stdout
            sys.stdout = sys.stderr
            try:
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
            finally:
                sys.stdout = old_stdout
        else:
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

        # ---- Legacy mode: keep existing behaviour exactly ----
        if args.output_mode == "legacy":
            print("Result: ")
            print(json.dumps(config, indent=4))
            return 0 if config and config.get("is_simulable") else 1

        # ---- Non-legacy modes: build result object ----
        config = config or {}

        # Locate the saved report.
        report_path = None
        if run_context is not None:
            report_path = getattr(run_context, "report_path", None)
        if not report_path:
            repo_name = (run_context and run_context.repo_name) or ""
            report_path = _detect_report_path(args.config_path, repo_name)

        report_data = None
        if run_context is not None:
            report_data = getattr(run_context, "report_data", None)
        if report_data is None and report_path:
            report_data = _load_report(report_path)

        result = _build_cli_result(config, report_path, report_data)

        if args.output_mode == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            _print_text_mode(result)

        return _exit_code_for_status(result["status"])

    except Exception as e:
        # Bounded diagnostic on stderr, no traceback on stdout.
        print(f"\033[31m[ERROR] {e}\033[0m", file=sys.stderr)
        if os.path.exists("temp"):
            shutil.rmtree("temp")

        # For non-legacy modes, emit a tool_failure result on stderr
        # so stdout stays clean (argparse already uses exit 2).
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
                print(json.dumps(failure_result, indent=2, ensure_ascii=False), file=sys.stderr)
            else:
                _print_text_mode(failure_result)
            return EXIT_TOOL_FAILURE

        return EXIT_LEGACY_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
