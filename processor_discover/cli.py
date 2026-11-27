"""CLI entrypoint for processor CI config discovery."""

import argparse
import json
import os
import shutil

from processor_discover.utils.log import print_red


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
    parser.add_argument("--run-timeout", type=_positive_number, default=None,
                        help="Total discovery wall-clock budget in seconds (default: unlimited)")

    return parser


def main(argv: list[str] | None = None) -> int | None:
    """Run the config discovery CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        from processor_discover.core.config_generator import (
            generate_processor_config,
        )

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
        print("Result: ")
        print(json.dumps(config, indent=4))
        # Return 0 on success (usable config produced), 1 on failure (not simulable)
        return 0 if config and config.get("is_simulable") else 1

    except Exception as e:
        print_red(f"[ERROR] {e}")
        if os.path.exists("temp"):
            shutil.rmtree("temp")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
