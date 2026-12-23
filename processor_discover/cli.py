"""CLI entrypoint for processor CI config discovery."""

import argparse
import hashlib
import json
import os
import shutil
import sys
from contextlib import redirect_stdout
from pathlib import Path
import re

from processor_discover.core.api import UnsupportedResultVersion, negotiate_result_version

from processor_discover.utils.log import print_red

# ---------------------------------------------------------------------------
# Exit codes for the candidates subcommand
# ---------------------------------------------------------------------------
EXIT_CANDIDATES_INPUT_ERROR = 2


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------
EXIT_SUCCESS = 0          # validated
EXIT_NO_SUCCESS = 10      # no validated candidate after completed search
EXIT_BLOCKED = 11         # blocked / inconclusive (timeout, unavailable dep, resource limit)
EXIT_TOOL_FAILURE = 12    # internal / tool launch failure
EXIT_UNSUPPORTED_VERSION = 13  # explicit unsupported result major
EXIT_VARIANT_PARTIAL = 14  # some requested variants validated
EXIT_LEGACY_FAIL = 1      # legacy: not simulable

# ---------------------------------------------------------------------------
# CLI result statuses (machine-readable)
# ---------------------------------------------------------------------------
STATUS_VALIDATED = "validated"
STATUS_NO_SUCCESS = "no_success"
STATUS_BLOCKED = "blocked"
STATUS_TOOL_FAILURE = "tool_failure"
STATUS_UNSUPPORTED_VERSION = "unsupported_version"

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


def _result_version(value: str) -> str:
    if re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value) is None:
        raise argparse.ArgumentTypeError("result version must be MAJOR.MINOR (for example 1.0)")
    return value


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
    elif status == STATUS_UNSUPPORTED_VERSION:
        print("Discovery completed: unsupported_version")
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
    elif status == STATUS_UNSUPPORTED_VERSION:
        return EXIT_UNSUPPORTED_VERSION
    return EXIT_LEGACY_FAIL


def _run_variant_batch(args: argparse.Namespace) -> int:
    """Run each requested identity with its own candidate and report state."""
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import (
        generate_processor_config, _validated_tool_options, _validated_vhdl_libraries,
    )
    from processor_discover.search.variants import (
        parse_assembled_sweep_request, parse_variant_request, publish_variant,
        select_variant_candidate, variant_id,
    )

    try:
        raw = json.loads(Path(args.variant_request).read_text(encoding="utf-8"))
        if isinstance(raw, dict) and "search" in raw:
            from processor_discover.search.hdl_search import run_local_hdl_search
            code, result = run_local_hdl_search(args, raw)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return code
        request = (parse_assembled_sweep_request(raw, max_variants=args.max_variants or 1)
                   if isinstance(raw, dict) and "sweep" in raw else
                   parse_variant_request(raw, max_variants=args.max_variants or 1))
    except (OSError, ValueError, TypeError) as exc:
        from processor_discover.search.hdl_search import SearchBlockedError
        if isinstance(exc, SearchBlockedError):
            print(json.dumps({"status": "blocked", "reason": str(exc),
                              "variants": [], "attempts": [], "untried": [],
                              "jobs_used": 0}))
            return EXIT_BLOCKED
        print(f"[ERROR] invalid variant request: {exc}", file=sys.stderr)
        print(json.dumps({"status": "input_error", "variants": [], "untried": []}))
        return EXIT_CANDIDATES_INPUT_ERROR

    output_root = Path(args.config_path).resolve()
    entries = []
    for choice in request.variants:
        ident = variant_id(choice)
        # The generator's legacy files, logs and report stay within this
        # variant's durable private staging directory.
        staging = output_root / "discovery" / "variants" / ident
        context = RunContext(repo_root=Path("."), max_candidates=args.max_candidates,
                             run_timeout=args.run_timeout)
        entry = {"variant_id": ident, "status": STATUS_TOOL_FAILURE,
                 "config_path": None, "report_path": None, "candidate_id": None}
        try:
            with redirect_stdout(sys.stderr):
                config = generate_processor_config(
                    args.processor_url, str(staging), args.plot_graph, False,
                    args.local_repo, choice.get("top_module"), context=context,
                    core_name=args.core_name, top_file_override=choice.get("top_file"),
                    dependency_target=choice.get("dependency_target"),
                    max_candidates=args.max_candidates, run_timeout=args.run_timeout,
                    define_mode=args.define_mode, explicit_defines=args.define,
                    **({"selected_values": choice["selected_values"],
                        "selection_family": choice["family"],
                        "selection_catalog": choice["catalog"]}
                       if choice.get("selected_values") else {}),
                )
            entry["report_path"] = context.report_path
            if not context.report_path or context.report_data is None:
                raise RuntimeError("discovery report was not saved")
            report_status = context.report_data.get("final_status")
            entry["status"] = (STATUS_BLOCKED if report_status == "blocked"
                               else STATUS_NO_SUCCESS)
            try:
                selected = select_variant_candidate(choice, context.candidates)
            except ValueError:
                selected = None
            if selected is not None and config and config.get("is_simulable"):
                flat = dict(config)
                flat["top_module"] = selected.top_module
                flat["sim_files"] = list(selected.files)
                flat["include_dirs"] = list(selected.include_dirs)
                revision = context.report_data.get("source_revision")
                publication = publish_variant(
                    output_root, args.processor_url, choice, flat, validated=True,
                    source_revision=revision if revision and revision != "unavailable" else None,
                    vhdl=_validated_vhdl_libraries(selected, str(context.repo_root)),
                    tool_options=_validated_tool_options(selected),
                )
                entry.update(status=STATUS_VALIDATED, config_path=str(publication.path),
                             candidate_id=selected.candidate_id)
        except Exception as exc:
            print(f"[ERROR] variant {ident}: {' '.join(str(exc).split())[:500]}",
                  file=sys.stderr)
            entry["status"] = STATUS_TOOL_FAILURE
        entries.append(entry)

    untried = [{"variant_id": variant_id(choice), "status": "untried",
                "config_path": None, "report_path": None, "candidate_id": None}
               for choice in request.untried]
    print(json.dumps({"status": (STATUS_VALIDATED if all(e["status"] == STATUS_VALIDATED for e in entries)
                                 else "partial" if any(e["status"] == STATUS_VALIDATED for e in entries)
                                 else STATUS_TOOL_FAILURE if any(e["status"] == STATUS_TOOL_FAILURE for e in entries)
                                 else STATUS_BLOCKED if any(e["status"] == STATUS_BLOCKED for e in entries)
                                 else STATUS_NO_SUCCESS),
                      "variants": entries, "untried": untried,
                      **({"duplicate_indices": list(request.duplicate_indices)}
                         if isinstance(raw, dict) and "sweep" in raw else {})},
                     indent=2, ensure_ascii=False))
    if all(e["status"] == STATUS_VALIDATED for e in entries):
        return EXIT_SUCCESS
    if any(e["status"] == STATUS_VALIDATED for e in entries):
        return EXIT_VARIANT_PARTIAL
    if any(e["status"] == STATUS_TOOL_FAILURE for e in entries):
        return EXIT_TOOL_FAILURE
    if any(e["status"] == STATUS_BLOCKED for e in entries):
        return EXIT_BLOCKED
    return EXIT_NO_SUCCESS


# ---------------------------------------------------------------------------
# Candidates subcommand
# ---------------------------------------------------------------------------

_CANDIDATES_VERSION = "1.0"


def _build_candidates_parser() -> argparse.ArgumentParser:
    """Build the parser for the ``candidates`` subcommand."""
    parser = argparse.ArgumentParser(
        description="List candidate top modules from a local RTL tree.",
    )
    parser.add_argument(
        "--local-repo",
        type=str,
        required=True,
        help="Path to the local repository to inspect.",
    )
    parser.add_argument(
        "--top-module",
        type=str,
        default=None,
        help="Force a specific top module (added as a ``requested`` candidate).",
    )
    parser.add_argument(
        "--output-mode",
        type=str,
        choices=["json", "text"],
        default="json",
        help="Output mode: json (machine-readable, default), text (human summary).",
    )
    return parser


def _handle_candidates(args: argparse.Namespace) -> int:
    """Handle the ``candidates`` subcommand."""
    repo_path = Path(args.local_repo).resolve()

    # Validate repo path (input error -> stderr + nonzero exit).
    if not repo_path.exists():
        print(f"error: repository path does not exist: {repo_path}", file=sys.stderr)
        return EXIT_CANDIDATES_INPUT_ERROR
    if not repo_path.is_dir():
        print(f"error: repository path is not a directory: {repo_path}", file=sys.stderr)
        return EXIT_CANDIDATES_INPUT_ERROR

    # Run inspection.
    try:
        from processor_discover.sources.inspection import inspect_repo_to_dicts

        records = inspect_repo_to_dicts(
            repo_root=repo_path,
            top_module_override=args.top_module,
        )
    except Exception as exc:
        print(f"error: inspection failed: {exc}", file=sys.stderr)
        return EXIT_CANDIDATES_INPUT_ERROR

    # Build the output object.
    output: dict = {
        "version": _CANDIDATES_VERSION,
        "repo": str(repo_path),
        "requested_top": args.top_module,
        "candidates": records,
    }

    if args.output_mode == "json":
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        # Human-readable text output.
        print(f"Candidates (version {_CANDIDATES_VERSION}) from {repo_path}")
        print(f"Requested top: {args.top_module or '(none)'}")
        print(f"Total candidates: {len(records)}")
        print()
        for rec in records:
            rank = rec.get("heuristic_rank", 0)
            rank_str = f"#{rank}" if rank else "  -"
            print(f"  {rank_str} {rec['top_module']:<40s} {rec['status']:<12s} kind={rec['kind']}")
            if rec.get("top_file"):
                print(f"        file: {rec['top_file']}")
            if rec.get("evidence"):
                print(f"        evidence: {', '.join(rec['evidence'])}")
            print(f"        roles: {', '.join(rec['roles'])}")
            print(f"        candidate_id: {rec['candidate_id']}")
            print()

    return 0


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
        "--core-config", type=str, default=None,
        help="Neutral core config with an embedded validated patch to apply before discovery",
    )
    parser.add_argument(
        "--scratch-root", type=str, default=None,
        help="Existing disposable directory for an embedded patch workspace",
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
        "--selected-bindings",
        type=str,
        help="JSON file with family, catalog, and selected_values; requires --top-module",
    )
    parser.add_argument(
        "--variant-request", type=str, default=None, metavar="FILE",
        help="Versioned ordered variant or authored sweep request (requires --output-mode json)",
    )
    parser.add_argument(
        "--max-variants", type=_positive_integer, default=None, metavar="N",
        help="Maximum variant attempts; defaults to one",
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
    parser.add_argument(
        "--result-version", type=_result_version, default=None, metavar="MAJOR.MINOR",
        help="Request a v1 JSON/text result; unsupported majors exit 13 before discovery",
    )
    parser.add_argument(
        "--define-mode", choices=["legacy", "strict"], default="legacy",
        help="Preprocessor define policy (legacy default; strict is opt-in)",
    )
    parser.add_argument(
        "--define", action="append", default=[], metavar="NAME[=VALUE]",
        help="Explicit preprocessor define for strict mode; repeat to preserve order",
    )
    parser.add_argument(
        "--generator-tools", metavar="FILE", default=None,
        help="Opt-in JSON with digest-pinned offline Scala generator tools",
    )
    parser.add_argument(
        "--generator-make-var", action="append", default=[], metavar="NAME=VALUE",
        help="Explicit source Makefile variant selection for Scala generation",
    )
    parser.add_argument(
        "--bsc-selection", metavar="FILE", default=None,
        help="Explicit BSC defines and ordered source paths for a selected Bluespec variant",
    )

    return parser


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int | None:
    """Run the config discovery CLI."""
    # Detect the ``candidates`` subcommand before the existing discovery parser.
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "revalidate":
        replay_parser = argparse.ArgumentParser(description="Revalidate an immutable neutral core job")
        replay_parser.add_argument("--config", required=True)
        replay_parser.add_argument("--prior-report", required=True)
        replay_parser.add_argument("--local-repo", required=True)
        replay_parser.add_argument("--output-dir", required=True)
        replay_parser.add_argument("--timeout", type=_positive_number, default=60)
        replay_args = replay_parser.parse_args(argv[1:])
        from processor_discover.reporting.revalidation import revalidate_core
        try:
            result = revalidate_core(
                replay_args.config, replay_args.prior_report,
                replay_args.local_repo, replay_args.output_dir,
                timeout=replay_args.timeout,
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError,
                UnicodeError, json.JSONDecodeError) as exc:
            print(json.dumps({"status": "input_error", "result_schema_version": "1.0",
                              "error": str(exc), "receipt_path": None, "log_path": None}))
            return EXIT_CANDIDATES_INPUT_ERROR
        print(json.dumps(result))
        return EXIT_SUCCESS if result["status"] == STATUS_VALIDATED else EXIT_BLOCKED
    if argv and argv[0] == "repair":
        from processor_discover.repair_cli import main as repair_main
        return repair_main(argv[1:])
    if argv and argv[0] == "migrate":
        migration_parser = argparse.ArgumentParser(description="Migrate reviewed core evidence")
        migration_parser.add_argument("--report", required=True)
        migration_parser.add_argument("--config", required=True)
        migration_parser.add_argument("--config-sha256", required=True)
        migration_parser.add_argument("--config-version", required=True)
        migration_parser.add_argument("--output", required=True)
        migration_args = migration_parser.parse_args(argv[1:])
        from processor_discover.reporting.migration import MigrationError, migrate_core_config
        try:
            result = migrate_core_config(migration_args.report, migration_args.config,
                                         migration_args.config_sha256,
                                         migration_args.config_version, migration_args.output)
        except MigrationError as exc:
            print(json.dumps({"status": exc.status, "error": str(exc),
                              "report_path": migration_args.report}))
            if exc.status == "unsupported_version":
                return EXIT_UNSUPPORTED_VERSION
            if exc.status == "unavailable":
                return EXIT_BLOCKED
            return EXIT_CANDIDATES_INPUT_ERROR
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(json.dumps({"status": "invalid_evidence", "error": str(exc),
                              "report_path": migration_args.report}))
            return EXIT_CANDIDATES_INPUT_ERROR
        print(json.dumps(result))
        return EXIT_SUCCESS

    if argv and argv[0] == "candidates":
        candidates_parser = _build_candidates_parser()
        args = candidates_parser.parse_args(argv[1:])
        return _handle_candidates(args)

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.result_version is not None:
        if args.output_mode == "legacy":
            parser.error("--result-version requires --output-mode json or text")
        try:
            negotiate_result_version(args.result_version)
        except UnsupportedResultVersion as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            result = {
                "status": STATUS_UNSUPPORTED_VERSION,
                "validation_level": "none",
                "selected_candidate_id": None,
                "canonical_config_path": None,
                "report_path": None,
                "stop_reason": "none",
                "diagnostic_count": 0,
                # The rejection envelope itself still uses the supported v1 wire schema.
                "result_schema_version": "1.0",
            }
            if args.output_mode == "json":
                print(json.dumps(result, ensure_ascii=False))
            else:
                _print_text_mode(result)
            return EXIT_UNSUPPORTED_VERSION
    if args.define and args.define_mode != "strict":
        parser.error("--define requires --define-mode strict")
    if args.variant_request:
        if args.core_config:
            parser.error("--core-config cannot be combined with --variant-request")
        if args.output_mode != "json":
            parser.error("--variant-request requires --output-mode json")
        if (args.selected_bindings or args.bsc_selection or args.top_module or args.top_file or
                args.dependency_target or args.add_to_config):
            parser.error("--variant-request cannot be combined with single-core selectors or --add-to-config")
        return _run_variant_batch(args)
    if args.max_variants is not None:
        parser.error("--max-variants requires --variant-request")

    patch_workspace = None
    try:
        embedded_patch_config = None
        if args.core_config:
            if not args.local_repo or not args.scratch_root:
                raise ValueError("--core-config requires --local-repo and --scratch-root")
            if args.add_to_config:
                raise ValueError("embedded patch candidates cannot be added to the central config")
            from processor_ci_configuration_contracts import load_core
            from processor_discover.repair.patch_config import materialize_patch_config
            input_bytes = Path(args.core_config).read_bytes()
            if len(input_bytes) > 4 * 1024 * 1024:
                raise ValueError("embedded patch config exceeds input byte limit")
            embedded_patch_config = json.loads(input_bytes)
            load_core(embedded_patch_config)
            if embedded_patch_config["repository"] != args.processor_url:
                raise ValueError("core config repository differs from requested repository")
            if args.core_name and args.core_name != embedded_patch_config["config_key"]:
                raise ValueError("core name differs from embedded patch config")
            files = embedded_patch_config["source_sets"]["files"]
            if any(not isinstance(path, str) or Path(path).suffix.lower() not in {".v", ".sv"}
                   for path in files):
                raise ValueError("embedded patch discovery currently requires Verilog RTL files")
            patch_workspace = materialize_patch_config(
                embedded_patch_config, Path(args.local_repo), Path(args.scratch_root))
            args.local_repo = str(patch_workspace)
            args.core_name = embedded_patch_config["config_key"]
        selection = None
        if args.selected_bindings:
            selection = json.loads(Path(args.selected_bindings).read_text(encoding="utf-8"))
            if not isinstance(selection, dict) or not all(
                key in selection for key in ("family", "catalog", "selected_values")
            ):
                raise ValueError("selected-bindings requires family, catalog, selected_values")
        from processor_discover.core.config_generator import (
            generate_processor_config,
        )
        from processor_discover.core.api import RunContext

        generator_tools = json.loads(Path(args.generator_tools).read_text()) if args.generator_tools else None
        bsc_selection = json.loads(Path(args.bsc_selection).read_text()) if args.bsc_selection else None
        make_vars = {}
        for item in args.generator_make_var:
            if "=" not in item:
                raise ValueError("generator Make variable must be NAME=VALUE")
            name, value = item.split("=", 1)
            if (not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
                    or not re.fullmatch(r"[A-Za-z0-9_./-]+", value)
                    or name in make_vars):
                raise ValueError("invalid or duplicate generator Make variable")
            make_vars[name] = value

        run_context: RunContext | None = None
        if args.output_mode != "legacy" or selection is not None:
            run_context = RunContext(
                repo_root=Path("."),
                max_candidates=args.max_candidates,
                run_timeout=args.run_timeout,
            )
        if embedded_patch_config is not None:
            if run_context is None:
                run_context = RunContext(repo_root=Path("."), max_candidates=args.max_candidates,
                                         run_timeout=args.run_timeout)
            run_context.cache["embedded_patch_config"] = embedded_patch_config
            run_context.cache["embedded_patch_input_sha256"] = hashlib.sha256(input_bytes).hexdigest()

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
                    define_mode=args.define_mode,
                    explicit_defines=args.define,
                    generator_tools=generator_tools,
                    generator_make_vars=make_vars,
                    bsc_selection=bsc_selection,
                    **({"selected_values": selection["selected_values"],
                        "selection_family": selection["family"],
                        "selection_catalog": selection["catalog"]} if selection else {}),
                )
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
                define_mode=args.define_mode,
                explicit_defines=args.define,
                generator_tools=generator_tools,
                generator_make_vars=make_vars,
                bsc_selection=bsc_selection,
                **({"selected_values": selection["selected_values"],
                    "selection_family": selection["family"],
                    "selection_catalog": selection["catalog"]} if selection else {}),
            )

        # ---- Legacy text wrapper around the canonical config artifact ----
        if args.output_mode == "legacy":
            rendered = config
            if config and config.get("is_simulable"):
                name = config.get("name")
                path = Path(args.config_path) / f"{name}.json" if name else None
                if path is not None and path.is_file():
                    rendered = json.loads(path.read_text(encoding="utf-8"))
            print("Result: ")
            print(json.dumps(rendered, indent=4))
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
        if args.result_version is not None:
            result["result_schema_version"] = "1.0"
        if result["status"] == STATUS_VALIDATED and result["canonical_config_path"] is None:
            raise RuntimeError("validated configuration was not published")

        if args.output_mode == "json":
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            _print_text_mode(result)

        return _exit_code_for_status(result["status"])

    except Exception as e:
        patch_input_blocked = bool(args.core_config and patch_workspace is None
                                   and isinstance(e, (ValueError, OSError, KeyError, TypeError)))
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
                "status": STATUS_BLOCKED if patch_input_blocked else STATUS_TOOL_FAILURE,
                "validation_level": "none",
                "selected_candidate_id": None,
                "canonical_config_path": None,
                "report_path": None,
                "stop_reason": "none",
                "diagnostic_count": 0,
            }
            if args.result_version is not None:
                failure_result["result_schema_version"] = "1.0"
            if args.output_mode == "json":
                print(json.dumps(failure_result, ensure_ascii=False))
            else:
                _print_text_mode(failure_result)
            return EXIT_BLOCKED if patch_input_blocked else EXIT_TOOL_FAILURE

        return EXIT_LEGACY_FAIL
    finally:
        if patch_workspace is not None:
            shutil.rmtree(patch_workspace)


if __name__ == "__main__":
    raise SystemExit(main())
