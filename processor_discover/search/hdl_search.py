"""Opt-in local HDL search adapter for the frozen request and report shapes."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

from processor_discover.core.api import RunContext
from processor_discover.core.config_generator import (
    generate_processor_config, _validated_tool_options, _validated_vhdl_libraries,
)
from processor_discover.reporting.output import save_discovery_report
from processor_discover.sources.file_manager import extract_modules
from processor_discover.search.variants import publish_variant, select_variant_candidate, variant_id
from processor_discover.search.catalog_parameters import adapt_ledger
from processor_discover.search.bindings import classify_unbound
from processor_discover.search.domain import DomainEvidence
from processor_discover.search.search_request import parse_search_request
from processor_discover.search.search_runner import ExecutionResult, run_coordinate_search, _identity
from processor_discover.search.seed_preflight import SeedBlock, SeedPreflight, preflight_seed
from processor_discover.search.stage_defines import project_stage_defines
from processor_discover.search.sv_domains import infer_sv_domain_evidence
from processor_discover.search.vhdl_domains import build_vhdl_domain_proposals
from processor_discover.search.generator_domains import scala_recipe_to_candidates
from processor_discover.generation.scala_recipes import ScalaGeneratorRecipe


_VEX_SOURCE = "src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala"
_VEX_EVIDENCE = "docs/evidence/phase7d-generator-selected/report.json"


def _vexriscv_search_domain(repo: Path, request: Any, args: Any):
    """Resolve the sole reviewed private recipe without trusting catalog defaults."""
    row = request.catalog["parameters"][0]
    if (request.family != "vexriscv" or request.top_module != "VexRiscv"
            or request.parameter_names != ("branch_prediction",)
            or request.top_file is not None or request.dependency_target is not None
            or args.core_name != "VexRiscv"
            or row.get("name") != "branch_prediction"
            or row.get("type") != "enum"
            or row.get("application") != {"kind": "private_recipe", "recipe": "vexriscv"}):
        raise SearchBlockedError("unsupported private recipe search binding")
    recipe = ScalaGeneratorRecipe(
        recipe_id="vexriscv-static-recipe", tool="sbt",
        target_or_preset="runMain vexriscv.demo.VexRiscvCachedWishboneForSim",
        authored_inputs=(_VEX_SOURCE,),
        declared_argv=("sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"),
        review_state="reviewed", review_reference=_VEX_EVIDENCE,
    )
    candidates = scala_recipe_to_candidates(recipe, repo_root=repo)
    if (len(candidates) != 1 or candidates[0].review_state != "reviewed"
            or candidates[0].evidence.candidates != ("STATIC",)):
        raise SearchBlockedError("pinned VexRiscv source digest mismatch")
    domain = candidates[0].evidence
    source_ref = domain.evidence_refs[0]
    domain = replace(domain, seed="STATIC", seed_evidence_ref=source_ref)
    # The legacy config is a sibling of the selected RV-Bench core checkout.
    # The existing checked generator verifies its bytes, name, repository URL,
    # source revision, recipe and build inputs before launching SBT.
    config_file = repo.resolve().parents[1] / "config/cores/VexRiscv.json"
    reviewed = {
        "profile": "rv_bench_rtl_validation",
        "source_revision": "2130484fe93c04edc0f17a4991108fdef9db89b3",
        "config_path": str(config_file),
        "config_sha256": "0b93b78d9e513a3dc690a4b1ab4616cf1e240725966b4d42f13a3f72b9c05ce6",
        "recipe_sha256": "955409e346199dd5ac6e9773f9237f8e34a9b5494ec2f9234427b1d4bc9b7191",
        "build_sbt_sha256": "b1b4955643853026cedbc39e31d5e79a46d2c5de406a56635a84b633ec997680",
        "build_properties_sha256": "b0ed4c2595135af38cd862ddc2e7293714be64ba3ea084990c7136f3d70b14c7",
        "main_class": "vexriscv.demo.VexRiscvCachedWishboneForSim",
        "provenance": "RV-Bench/config/cores/VexRiscv.json pre_script; generators/sbt.json SBT 1.6.0",
    }
    return domain, reviewed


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
    if len(catalog_rows) != len(request.catalog["parameters"]):
        raise SearchInputError("duplicate catalog parameter name")
    if any(not isinstance(catalog_rows[name].get("application"), dict)
           for name in request.parameter_names):
        raise SearchInputError("requested parameter application must be an object")
    generator_mode = any(catalog_rows[name].get("application", {}).get("kind") == "private_recipe"
                         for name in request.parameter_names)
    reviewed_chisel_sbt = None
    if generator_mode:
        if len(request.catalog["parameters"]) != 1:
            raise SearchBlockedError("private recipe search requires the exact reviewed catalog binding")
        generator_domain, reviewed_chisel_sbt = _vexriscv_search_domain(
            Path(args.local_repo), request, args)
    stage_names = tuple(name for name in request.parameter_names
                        if catalog_rows[name].get("application", {}).get("kind") == "stage_define")
    hdl_names = tuple(name for name in request.parameter_names if name not in stage_names)
    if any(catalog_rows[name].get("application", {}).get("kind") not in
           {"verilog_top_param", "vhdl_generic", "stage_define"}
           for name in request.parameter_names) and not generator_mode:
        raise SearchBlockedError("requested binding is unsupported by local HDL search")
    reviewed = None
    if stage_names:
        if args.define_mode != "strict":
            raise SearchInputError("stage macro search requires strict define mode")
        ledger = adapt_ledger()
        reviewed = {row.name: row for row in classify_unbound(ledger).rows
                    if row.family == request.family}
        declarations = {row.parameter: row for row in ledger.parameters
                        if row.family == request.family}
        for name in stage_names:
            row, declaration = reviewed.get(name), declarations.get(name)
            caller = catalog_rows[name]
            if (row is None or declaration is None or row.status != "searchable"
                    or row.input_class != "stage_macro"
                    or caller.get("id") != row.catalog_id
                    or caller.get("type") != declaration.catalog_type
                    or caller.get("application") != row.binding
                    or set(caller) - {"id", "name", "type", "application"}):
                raise SearchInputError(f"unapproved or mismatched stage macro binding: {name}")
        # The reviewed projector checks exact IDs, scalar types and targets.
        project_stage_defines(family=request.family,
                              selected_values={name: False if declarations[name].catalog_type == "bool" else 0
                                               for name in stage_names},
                              catalog_parameters=ledger.parameters,
                              binding_rows=tuple(reviewed.values()))
    if generator_mode:
        top_file, hdl_domains = None, (generator_domain,)
    else:
        top_file, hdl_domains = _source_domains(
            Path(args.local_repo), replace(request, parameter_names=hdl_names), args.max_variants)
    stage_domains = tuple(DomainEvidence(
        request.family, name, declarations[name].catalog_type, "unknown", "searchable",
        tuple(ref for ref in reviewed[name].evidence_refs if ref),
        candidates=(False, True) if declarations[name].catalog_type == "bool" else (),
        catalog_id=reviewed[name].catalog_id, binding=reviewed[name].binding)
        for name in stage_names)
    domain_by_name = {domain.name: domain for domain in (*hdl_domains, *stage_domains)}
    domains = tuple(domain_by_name[name] for name in request.parameter_names)
    neutral_catalog = {**request.catalog, "parameters": [row for row in request.catalog["parameters"]
                                                     if row["name"] not in stage_names]}

    def stage_preflight(all_domains, *, family, catalog, original_top,
                        explicit_selected_values=None, reviewed_preset=None,
                        incompatible_combinations=()):
        if explicit_selected_values is None and reviewed_preset is None:
            return SeedPreflight("blocked", None, {}, blocked=SeedBlock(
                "missing_seed", "stage macro needs an explicit typed seed or reviewed preset", stage_names))
        supplied = (explicit_selected_values if explicit_selected_values is not None
                    else reviewed_preset.selected_values)
        if any(name not in supplied for name in stage_names):
            return SeedPreflight("blocked", None, {}, blocked=SeedBlock(
                "missing_seed", "stage macro is absent from the authored seed", stage_names))
        try:
            project_stage_defines(family=family,
                                  selected_values={name: supplied[name] for name in stage_names},
                                  catalog_parameters=ledger.parameters,
                                  binding_rows=tuple(reviewed.values()))
        except ValueError as exc:
            return SeedPreflight("blocked", None, {}, blocked=SeedBlock(
                "invalid_stage_define", str(exc), stage_names))
        hdl_values = {name: value for name, value in supplied.items() if name not in stage_names}
        source_provenance = {}
        if any(name not in hdl_values for name in hdl_names):
            source_seed = preflight_seed(hdl_domains, family=family, catalog=neutral_catalog,
                                         original_top=original_top,
                                         incompatible_combinations=incompatible_combinations)
            if source_seed.status != "ready":
                return source_seed
            source_provenance = source_seed.provenance
            hdl_values = {**source_seed.selected_values, **hdl_values}
        if hdl_values:
            hdl_seed = preflight_seed(hdl_domains, family=family, catalog=neutral_catalog,
                                      original_top=original_top,
                                      explicit_selected_values=hdl_values,
                                      incompatible_combinations=incompatible_combinations)
        else:
            hdl_seed = SeedPreflight("ready", {}, {}, "source_declared")
        if hdl_seed.status != "ready":
            return hdl_seed
        values = {**hdl_seed.selected_values, **{name: supplied[name] for name in stage_names}}
        origin = "explicit" if explicit_selected_values is not None else "reviewed_preset"
        ref = "explicit_request" if explicit_selected_values is not None else reviewed_preset.evidence_ref
        return SeedPreflight("ready", values,
                             {**hdl_seed.provenance,
                              **{name: source_provenance[name] for name in source_provenance
                                 if name not in supplied},
                              **{name: ref for name in stage_names}}, origin)
    # The selected source is part of the execution identity even if the caller
    # omitted top_file after an unambiguous resolution.
    request = replace(request, top_file=top_file)
    output_root = Path(args.config_path).resolve()
    entries: dict[str, dict] = {}
    reports: dict[str, tuple[RunContext, Any]] = {}
    pending: dict[str, tuple[dict, dict, Any, Any]] = {}

    def split_values(values):
        stage_values = {name: values[name] for name in stage_names}
        neutral_values = {name: value for name, value in values.items() if name not in stage_names}
        tokens = (project_stage_defines(family=request.family, selected_values=stage_values,
                                        catalog_parameters=ledger.parameters,
                                        binding_rows=tuple(reviewed.values())).explicit_defines
                  if stage_names else ())
        return neutral_values, stage_values, tokens

    def execute(values, remaining):
        neutral_values, stage_values, tokens = split_values(values)
        choice = {"family": request.family, "catalog": neutral_catalog,
                  "top_module": request.top_module, "top_file": top_file,
                  "selected_values": neutral_values}
        if request.dependency_target:
            choice["dependency_target"] = request.dependency_target
        ident = _identity(request, values, tokens) if stage_names else variant_id(choice)
        staging = output_root / "discovery" / "variants" / ident
        context = RunContext(repo_root=Path("."), max_candidates=args.max_candidates,
                             run_timeout=remaining)
        context.cache["capture_search_report"] = True
        with redirect_stdout(sys.stderr):
            config = generate_processor_config(
                args.processor_url, str(staging), args.plot_graph, False,
                args.local_repo, request.top_module, context=context,
                core_name=args.core_name, top_file_override=top_file,
                dependency_target=request.dependency_target,
                max_candidates=args.max_candidates, run_timeout=remaining,
                define_mode=args.define_mode, explicit_defines=args.define,
                selected_values=neutral_values, selection_family=request.family,
                selection_catalog=neutral_catalog,
                stage_define_values=stage_values if stage_names else None,
                reviewed_chisel_sbt=reviewed_chisel_sbt,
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
                # The Chisel branch records its validated candidate in the
                # saved report, while the HDL branches also populate context.
                candidates = (context.cache["search_report_object"].candidates
                              if generator_mode else context.candidates)
                selected = select_variant_candidate(choice, candidates)
            except ValueError:
                pass
        generator_evidence = True
        if generator_mode:
            invocations = [inv for candidate in report.get("candidates", [])
                           for inv in candidate.get("invocations", [])] if report else []
            lineage = (report.get("generated_lineage") or {}) if report else {}
            generator_evidence = (
                [(inv.get("command"), inv.get("outcome")) for inv in invocations]
                == [("sbt", "success"), ("verilator", "success")]
                and all(inv.get("invocation_id") for inv in invocations)
                and bool(lineage.get("edges"))
                and lineage.get("errors") == []
                and any(recipe.get("source_to_output") for recipe in
                        report.get("generator_recipes", [])))
        if (selected is not None and config and config.get("is_simulable")
                and invocation_ids and generator_evidence):
            flat = dict(config)
            flat.update(top_module=selected.top_module, sim_files=list(selected.files),
                        include_dirs=list(selected.include_dirs))
            revision = report.get("source_revision")
            pending[ident] = (choice, flat, selected, revision)
            entry.update(status="validated", candidate_id=selected.candidate_id)
        elif report and report.get("final_status") == "blocked":
            entry["status"] = "blocked"
        entries[ident] = entry
        reports[ident] = (context, context.cache.get("search_report_object"))
        failure = next((str(error) for candidate in (report or {}).get("candidates", [])
                        for error in candidate.get("errors", []) if error), None)
        return ExecutionResult(entry["status"], invocation_ids, tokens,
                               reason=None if entry["status"] == "validated" else
                               failure or "HDL validation failed")

    def generator_preflight(all_domains, *, family, catalog, original_top,
                            explicit_selected_values=None, reviewed_preset=None,
                            incompatible_combinations=()):
        supplied = (explicit_selected_values if explicit_selected_values is not None
                    else reviewed_preset.selected_values if reviewed_preset is not None else None)
        if supplied is not None and supplied != {"branch_prediction": "STATIC"}:
            return SeedPreflight("blocked", None, {}, blocked=SeedBlock(
                "unsupported_private_value", "only the pinned STATIC recipe is reviewed",
                ("branch_prediction",)))
        if reviewed_preset is not None and (
                reviewed_preset.preset_id != "vexriscv-static-v1"
                or reviewed_preset.evidence_ref != _VEX_EVIDENCE):
            return SeedPreflight("blocked", None, {}, blocked=SeedBlock(
                "unreviewed_preset", "preset lacks the saved pinned evidence",
                ("branch_prediction",)))
        return preflight_seed(all_domains, family=family, catalog=catalog,
                              original_top=original_top,
                              explicit_selected_values=explicit_selected_values,
                              reviewed_preset=reviewed_preset,
                              incompatible_combinations=incompatible_combinations)

    result = run_coordinate_search(request, domains, max_attempts=args.max_variants,
                                   total_runtime_seconds=args.run_timeout, execute=execute,
                                   **({"preflight": stage_preflight} if stage_names else
                                      {"preflight": generator_preflight} if generator_mode else {}))
    attempts = [attempt.to_dict() for attempt in result.attempts]
    untried = [{"variant_id": (_identity(request, choice.selected_values,
                                          split_values(choice.selected_values)[2])
                               if stage_names else variant_id({"family": request.family,
                                           "top_module": request.top_module,
                                           "top_file": top_file,
                                           **({"dependency_target": request.dependency_target}
                                              if request.dependency_target else {}),
                                           "selected_values": dict(choice.selected_values)})),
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
                tool_options=_validated_tool_options(selected),
                identity=attempt.variant_id if stage_names else None)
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
