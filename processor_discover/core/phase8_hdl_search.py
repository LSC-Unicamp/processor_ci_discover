"""Opt-in local HDL search adapter for the frozen Phase 8 request and report shapes."""

from __future__ import annotations

import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from .api import RunContext
from .config_generator import (
    generate_processor_config, _validated_tool_options, _validated_vhdl_libraries,
)
from .output import save_discovery_report
from .file_manager import extract_modules
from .phase7_variants import publish_variant, select_variant_candidate, variant_id
from .phase8_search_request import parse_search_request
from .phase8_search_runner import ExecutionResult, run_coordinate_search
from .phase8_sv_domains import infer_sv_domain_evidence
from .phase8_vhdl_domains import build_vhdl_domain_proposals


class SearchInputError(ValueError):
    """Invalid or unsupported HDL search request before any tool call."""


class SearchBlockedError(SearchInputError):
    """A parsed search has no supported binding in this HDL slice."""


def _source_domains(repo: Path, request: Any, cap: int):
    root = repo.resolve()
    if not root.is_dir():
        raise SearchInputError("--local-repo must be an existing directory")
    if request.top_file:
        selected = (root / request.top_file).resolve()
        if not selected.is_relative_to(root) or not selected.is_file():
            raise SearchInputError("top_file must select a source inside the local repository")
        files = [selected]
    else:
        files = []
        for path in root.rglob("*"):
            if path.suffix.lower() not in {".v", ".sv", ".vhd", ".vhdl"}:
                continue
            if not path.resolve().is_relative_to(root):
                raise SearchInputError("HDL source must be inside the local repository")
            if path.is_file():
                files.append(path)
    matches: list[tuple[str, Path]] = []
    for name, path in extract_modules([str(p) for p in files]):
        source = Path(path).resolve()
        language = "vhdl" if source.suffix.lower() in {".vhd", ".vhdl"} else "sv"
        same_name = (name.lower() == request.top_module.lower() if language == "vhdl"
                     else name == request.top_module)
        if same_name:
            matches.append((language, source))
    if len(matches) != 1:
        raise SearchInputError("top source is missing or ambiguous; provide top_file")
    language, source = matches[0]
    rel = source.relative_to(root).as_posix()
    if language == "sv":
        domains = infer_sv_domain_evidence([rel], repo_root=str(root),
                                           top_name=request.top_module, family=request.family).evidence
    else:
        proposal = build_vhdl_domain_proposals([source], request.top_module, request.family,
                                                repository_root=root, selected_file=str(source),
                                                candidate_cap=cap)
        domains = tuple(item.evidence for item in proposal.proposals)
    by_name = {domain.name: domain for domain in domains}
    if len(by_name) != len(domains):
        raise SearchInputError("selected top has duplicate parameter domain names")
    if any(name not in by_name for name in request.parameter_names):
        raise SearchInputError("requested parameter is absent from the selected top source")
    selected = tuple(by_name[name] for name in request.parameter_names)
    if any(domain.binding is None or domain.binding.get("kind") not in
           {"verilog_top_param", "vhdl_generic"} for domain in selected):
        raise SearchBlockedError("requested parameter has no supported HDL top binding")
    return rel, selected


def run_local_hdl_search(args: Any, raw: dict) -> tuple[int, dict]:
    """Run a real bounded HDL search and return its machine-readable envelope."""
    request = parse_search_request(raw)
    request_id = request.request_id
    if args.max_variants is None or args.run_timeout is None:
        raise SearchInputError("search requires explicit --max-variants and --run-timeout")
    if not args.local_repo:
        raise SearchInputError("search requires --local-repo")
    catalog_rows = {row["name"]: row for row in request.catalog["parameters"]}
    if any(catalog_rows[name].get("application", {}).get("kind") not in
           {"verilog_top_param", "vhdl_generic"} for name in request.parameter_names):
        raise SearchBlockedError("stage-define and generator-backed search awaits reviewed binding integration")
    top_file, domains = _source_domains(Path(args.local_repo), request, args.max_variants)
    # The selected source is part of the execution identity even if the caller
    # omitted top_file after an unambiguous resolution.
    from dataclasses import replace
    request = replace(request, top_file=top_file)
    output_root = Path(args.config_path).resolve()
    entries: dict[str, dict] = {}
    reports: dict[str, tuple[RunContext, Any]] = {}
    pending: dict[str, tuple[dict, dict, Any, Any]] = {}

    def execute(values, remaining):
        choice = {"family": request.family, "catalog": request.catalog,
                  "top_module": request.top_module, "top_file": top_file,
                  "selected_values": dict(values)}
        if request.dependency_target:
            choice["dependency_target"] = request.dependency_target
        ident = variant_id(choice)
        staging = output_root / "discovery" / "variants" / ident
        context = RunContext(repo_root=Path("."), max_candidates=args.max_candidates,
                             run_timeout=remaining)
        context.cache["phase8_capture_report"] = True
        with redirect_stdout(sys.stderr):
            config = generate_processor_config(
                args.processor_url, str(staging), args.plot_graph, False,
                args.local_repo, request.top_module, context=context,
                core_name=args.core_name, top_file_override=top_file,
                dependency_target=request.dependency_target,
                max_candidates=args.max_candidates, run_timeout=remaining,
                define_mode=args.define_mode, explicit_defines=args.define,
                selected_values=dict(values), selection_family=request.family,
                selection_catalog=request.catalog,
            )
        report = context.report_data
        invocation_ids = tuple(dict.fromkeys(
            inv.get("invocation_id") for candidate in (report or {}).get("candidates", [])
            for inv in candidate.get("invocations", []) if inv.get("invocation_id")))
        entry = {"variant_id": ident, "status": "rejected", "config_path": None,
                 "report_path": context.report_path, "candidate_id": None,
                 "invocation_ids": list(invocation_ids)}
        selected = None
        if report and report.get("final_status") == "success":
            try:
                selected = select_variant_candidate(choice, context.candidates)
            except ValueError:
                pass
        if selected is not None and config and config.get("is_simulable") and invocation_ids:
            flat = dict(config)
            flat.update(top_module=selected.top_module, sim_files=list(selected.files),
                        include_dirs=list(selected.include_dirs))
            revision = report.get("source_revision")
            pending[ident] = (choice, flat, selected, revision)
            entry.update(status="validated", candidate_id=selected.candidate_id)
        elif report and report.get("final_status") == "blocked":
            entry["status"] = "blocked"
        entries[ident] = entry
        reports[ident] = (context, context.cache.get("phase8_report_object"))
        failure = next((str(error) for candidate in (report or {}).get("candidates", [])
                        for error in candidate.get("errors", []) if error), None)
        return ExecutionResult(entry["status"], invocation_ids,
                               reason=None if entry["status"] == "validated" else
                               failure or "HDL validation failed")

    result = run_coordinate_search(request, domains, max_attempts=args.max_variants,
                                   total_runtime_seconds=args.run_timeout, execute=execute)
    attempts = [attempt.to_dict() for attempt in result.attempts]
    untried = [{"variant_id": variant_id({"family": request.family,
                                           "top_module": request.top_module,
                                           "top_file": top_file,
                                           **({"dependency_target": request.dependency_target}
                                              if request.dependency_target else {}),
                                           "selected_values": dict(choice.selected_values)}),
                "selected_values": dict(choice.selected_values), "status": "untried",
                "reason": choice.reason, "config_path": None, "report_path": None}
               for choice in result.budgeted_out if choice.selected_values is not None]
    for attempt in result.attempts:
        pair = reports.get(attempt.variant_id)
        if attempt.outcome == "validated" and (
            pair is None or attempt.variant_id not in pending or
            entries[attempt.variant_id]["invocation_ids"] != list(attempt.invocation_ids)
        ):
            raise ValueError("validated attempt is missing matching HDL execution evidence")
        if pair is None:
            continue
        context, report_object = pair
        if report_object is None or context.report_path is None:
            if attempt.outcome == "validated":
                raise ValueError("validated attempt is missing its discovery report")
            continue
        report_object.parameter_search = {
            "request_id": request_id,
            "domains": [domain.to_dict() for domain in domains],
            "attempt": attempt.to_dict(),
        }
        report_dir = Path(context.report_path).parent
        saved_path = save_discovery_report(report_object, str(report_dir), report_dir.name)
        if attempt.outcome == "validated":
            choice, flat, selected, revision = pending[attempt.variant_id]
            publication = publish_variant(
                output_root, args.processor_url, choice, flat, validated=True,
                source_revision=revision if revision and revision != "unavailable" else None,
                vhdl=_validated_vhdl_libraries(selected, str(context.repo_root)),
                tool_options=_validated_tool_options(selected))
            entries[attempt.variant_id]["config_path"] = str(publication.path)
            entries[attempt.variant_id]["report_path"] = saved_path
    rows = []
    for attempt in result.attempts:
        row = entries.get(attempt.variant_id, {"variant_id": attempt.variant_id,
                                               "config_path": None, "report_path": None,
                                               "candidate_id": None})
        row.update(status=attempt.outcome, invocation_ids=list(attempt.invocation_ids))
        if attempt.outcome != "validated":
            row["config_path"] = None
        rows.append(row)
    validated = any(row["status"] == "validated" for row in rows)
    status = ("validated" if validated and all(row["status"] == "validated" for row in rows)
              else "partial" if validated else "blocked" if not rows or
              any(row["status"] == "blocked" for row in rows) else "no_success")
    return (0 if status == "validated" else 14 if status == "partial" else
            11 if status == "blocked" else 10), {
        "status": status, "request_id": request_id,
        "seed": {"status": result.seed.status, "origin": result.seed.origin,
                 "selected_values": result.seed.selected_values,
                 "provenance": result.seed.provenance,
                 "blocked": result.seed.blocked.__dict__ if result.seed.blocked else None},
        "attempts": attempts, "variants": rows, "untried": untried,
        "jobs_used": result.jobs_used, "stop_reason": result.stop_reason,
    }
