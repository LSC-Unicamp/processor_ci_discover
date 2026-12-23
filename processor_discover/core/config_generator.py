"""
Processor Configuration Generator

This script analyzes processor repositories and generates processor configurations.
It includes the following functionality:
- Cloning processor repositories and analyzing their files.
- Extracting hardware modules and testbench files from the repository.
- Building module dependency graphs.
- Generating configuration files for the processor.
- Interactive simulation and file minimization.
- **Chisel/Scala support**: Automatic detection and processing of Chisel projects

Supported Languages:
-------------------
- Verilog (.v)
- SystemVerilog (.sv)
- VHDL (.vhd, .vhdl)
- **Chisel (.scala)** - Automatically detects, analyzes, and generates Verilog

Main Functions:
--------------
- **generate_processor_config**: Clones a repository, analyzes it, and generates a configuration
- **interactive_simulate_and_minimize**: Optimizes file lists through simulation
- **rank_top_candidates**: Identifies the best top module candidates

Command-Line Interface:
-----------------------
- `-u`, `--processor-url`: URL of the processor repository to clone.
- `-p`, `--config-path`: Path to save the configuration file.
- `-g`, `--plot-graph`: Plots the module dependency graph.
- `-a`, `--add-to-config`: Adds the generated configuration to a central config file.
- `-l`, `--local-repo`: Path to local repository (skips cloning if provided).
- `-t`, `--top-module`: Force a specific top module (tried first, then fallback to heuristics).
- `--max-candidates`: Maximum number of distinct candidates to preserve (default: 3).

Usage:
------
# Process a remote repository
python discover_config_generator.py -u <processor_url> -p config/

# Process a local repository (including Chisel projects)
python discover_config_generator.py -u <repo_url> -l /path/to/local/repo -p config/

# Force a specific top module first (fallback to heuristics if it fails)
python discover_config_generator.py -u <repo_url> -p config/ -t <top_module_name>
"""

import hashlib
import os
import sys
import time
import json
import shutil
import subprocess
import re
import stat
import hashlib
import tempfile
from types import SimpleNamespace
from pathlib import Path
from processor_discover.sources.target_language import classify_target_closure
from typing import Any, Dict, List
from processor_discover.core.config import (
    save_config,
    save_failed_candidate_config,
    save_successful_candidate_config,
    save_usable_config,
    is_usable_config,
)
from processor_discover.sources.file_manager import (
    remove_repo,
    find_include_dirs,
)
from processor_discover.sources.graph import plot_processor_graph, build_module_graph
from processor_discover.reporting.output import create_output_json, build_discovery_report, save_discovery_report
from processor_discover.reporting.candidate_export import candidate_identity, export_candidates, select_validated_candidate
from ..lang.bluespec_manager import find_bsv_files
from ..lang.chisel_manager import find_scala_files, extract_chisel_modules, generated_rtl_closure
from ..utils.log import print_green, print_red, print_yellow
from processor_discover.core.api import RunContext, CandidateResult, CandidateInvocationRecord
from processor_discover.generation.generated_lineage import build_lineage
from ..utils.runtime import build_run_context
from processor_discover.sources.top_selection import (
    _find_cpu_core_in_soc,
    _is_fpga_path,
    _candidate_source_priority,
    _readme_source_roots,
    _is_functional_unit_name,
    _is_interface_module_name,
    _is_micro_stage_name,
    _is_peripheral_like_name,
    _reachable_size,
    rank_top_candidates,
)
from ..lang.chisel_manager import process_chisel_project
from ..lang.bluespec_manager import (
    process_bluespec_project,
)
from ..runners.verilator_runner import (
    compile_incremental as verilator_incremental,
    build_verilator_diagnostics,
)
from ..runners.ghdl_runner import (
    incremental_compilation as ghdl_incremental,
)
from processor_discover.generation.preparation_execution import run_preparation_command
from processor_discover.generation.preparation_isolation import ArtifactRejected, digest_preparation_artifact
from processor_discover.sources.manifest_proposals import propose_manifest
from processor_discover.sources.fusesoc_targets import propose_fusesoc_targets, classify_target_status
from processor_discover.sources.source_order import SourcePlan, order_sources
from processor_discover.sources.define_policy import LEGACY_GLOBAL_DEFINES, define_record, parse_define


def _static_manifest_selection(
    repo_root: str, target: str | None,
) -> tuple[Dict[str, Any] | None, SourcePlan | None, bool, dict | None]:
    """Inspect root manager metadata without running a repository command.

    The last value says whether the legacy preparation path must be skipped.
    A supported default proposal is evidence only: its established bounded
    Bender/FuseSoC preparation path remains in use for compatibility.
    """
    root = Path(repo_root)
    bender = root / "Bender.yml"
    manifests = (["Bender.yml"] if bender.is_file() or bender.is_symlink() else [])
    manifests.extend(path.name for path in sorted(root.glob("*.core")))
    if not manifests:
        if target is None:
            return None, None, False, None
        return {"status": "no_manifest", "manifest_path": None, "target": target,
                "reason": "explicit target has no root Bender or CAPI 2 manifest"}, None, True, None
    if len(manifests) != 1:
        return {"status": "ambiguous_manifest", "manifest_path": None, "target": target,
                "reason": "multiple root manager manifests: " + ", ".join(manifests)}, None, True, None

    proposal = propose_manifest(repo_root, manifests[0], target=target)
    contract = None
    if target is not None and proposal.manager == "fusesoc" and (
        proposal.status == "supported" or
        "CAPI 2 file attributes require unsupported handling" in proposal.reason
    ):
        # The accepted CAPI adapter carries file-level metadata that the
        # older manifest proposal intentionally does not parse.
        try:
            parsed = propose_fusesoc_targets(repo_root, manifests[0], target=target)
            selected = parsed.targets[0]
            status = classify_target_status(selected)
            if status != "supported":
                raise ValueError(f"CAPI 2 target is {status}")
            paths = [entry.path for entry in selected.sources]
            if proposal.status == "supported" and paths != list(proposal.source_files):
                raise ValueError("CAPI 2 file metadata differs from manifest source proposal")
            if len(paths) != len(set(paths)):
                raise ValueError("CAPI 2 target repeats a source path")
            vhdl = [entry for entry in selected.sources
                    if Path(entry.path).suffix.lower() in {".vhd", ".vhdl"}]
            declared = [entry for entry in selected.sources if entry.vhdl_library is not None]
            if proposal.status != "supported" and not declared:
                raise ValueError("CAPI 2 file attributes have no bindable VHDL library metadata")
            if declared:
                if len(vhdl) != len(selected.sources):
                    raise ValueError("CAPI 2 library binding requires a VHDL-only target")
                if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", entry.vhdl_library)
                       for entry in vhdl if entry.vhdl_library is not None):
                    raise ValueError("CAPI 2 target has invalid VHDL library metadata")
                contract = {"source_sets": {"files": paths, "vhdl": {
                    "default_library": "work",
                    "library_overrides": {entry.path: entry.vhdl_library for entry in vhdl
                                          if entry.vhdl_library not in (None, "work")},
                }}}
            proposal = SimpleNamespace(
                status="supported", manager="fusesoc", manifest_path=parsed.manifest_path,
                target_id=selected.target_id, reason="", source_files=tuple(paths),
                include_dirs=selected.include_dirs, defines=selected.defines,
            )
        except (OSError, UnicodeError, ValueError, KeyError) as exc:
            proposal = SimpleNamespace(
                status="unsupported_manifest", manager="fusesoc",
                manifest_path=manifests[0], target_id=target, reason=str(exc),
                source_files=(), include_dirs=(), defines=(),
            )
    record: Dict[str, Any] = {
        "status": proposal.status, "manifest_path": proposal.manifest_path,
        "manager": proposal.manager,
        "target": proposal.target_id, "reason": proposal.reason,
        "source_files": list(proposal.source_files),
        "source_proposals": [
            {"order": index, "path": path, "manifest_path": proposal.manifest_path,
             "target": proposal.target_id, "origin": "authored_manifest_selection"}
            for index, path in enumerate(proposal.source_files)
        ],
        "include_dirs": list(proposal.include_dirs),
        "defines": list(proposal.defines),
        "effective_files": [], "diagnostics": [],
    }
    if proposal.status != "supported":
        # Unsupported metadata may use heuristic scanning only when no target
        # was required. The parser cannot authorize a manager script here.
        return record, None, True, None
    if target is None:
        return record, None, False, None
    try:
        plan = order_sources(repo_root, proposal.source_files, trust_manifest_order=True,
                             include_dirs=proposal.include_dirs, defines=proposal.defines)
    except ValueError as exc:
        record.update(status="unsafe_input", reason=str(exc))
        return record, None, True, None
    if contract is not None and list(plan.effective_files) != contract["source_sets"]["files"]:
        record.update(status="invalid_source_plan",
                      reason="CAPI 2 library metadata does not match validated manifest plan")
        return record, None, True, None
    record["effective_files"] = list(plan.effective_files)
    record["diagnostics"] = [
        {"code": item.code, "path": item.path, "details": item.details}
        for item in plan.diagnostics
    ]
    fatal = {"duplicate_path", "path_escape", "missing_source_file", "missing_include", "missing_include_dir",
             "unreadable_source", "cycle_detected", "ambiguous_package"}
    problems = [item for item in plan.diagnostics if item.code in fatal]
    if problems:
        record.update(status="invalid_source_plan", reason=problems[0].details)
        return record, None, True, None
    return record, plan, True, contract


def _static_default_after_missing_fusesoc(
    repo_root: str, record: dict[str, Any],
) -> tuple[dict[str, Any], SourcePlan] | None:
    """Use only a plain CAPI default fileset when FuseSoC is unavailable.

    Core-level parameter *declarations* do not affect an unparameterized
    default target. Any generator, dependency, tool directive, source
    attribute, or source-plan problem still requires the manager.
    """
    import yaml

    if (record.get("status") != "supported" or record.get("manager") != "fusesoc"
            or record.get("target") != "default" or record.get("include_dirs")
            or record.get("defines") or len(record.get("source_files", [])) != 1):
        return None
    manifest = Path(repo_root) / record["manifest_path"]
    if manifest.is_symlink() or not manifest.is_file():
        return None
    try:
        source = yaml.safe_load(manifest.read_text(encoding="utf-8").split("\n", 1)[1])
        target = source["targets"]["default"]
        parsed = propose_fusesoc_targets(repo_root, record["manifest_path"], target="default")
        selected = parsed.targets[0]
        if (set(target) != {"filesets"} or parsed.core_level_features not in ((), ("parameters",))
                or selected.unsupported_features != parsed.core_level_features
                or len(selected.sources) != 1 or selected.sources[0].file_type != "verilogSource"
                or selected.sources[0].vhdl_library is not None
                or [item.path for item in selected.sources] != record["source_files"]
                or selected.include_dirs or selected.defines):
            return None
        plan = order_sources(repo_root, record["source_files"], trust_manifest_order=True)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, IndexError, yaml.YAMLError):
        return None
    if plan.diagnostics or list(plan.effective_files) != record["source_files"]:
        return None
    return {
        **record, "effective_files": list(plan.effective_files),
        "reason": "static CAPI default fileset selected after FuseSoC executable unavailable",
    }, plan


def _source_plan_record(plan: SourcePlan) -> Dict[str, Any]:
    """Keep planner paths and dependency evidence repository-relative."""
    return {
        "effective_files": list(plan.effective_files),
        "ordered_include_dirs": list(plan.ordered_include_dirs),
        "ordered_defines": list(plan.ordered_defines),
        "edges": [{"prerequisite": edge.prerequisite, "consumer": edge.consumer,
                   "kind": edge.kind, "evidence": edge.evidence} for edge in plan.edges],
        "diagnostics": [{"code": item.code, "path": item.path, "details": item.details}
                        for item in plan.diagnostics],
    }


def _selected_hdl_job(candidate: CandidateResult) -> tuple[list[str], list[str]]:
    """Return ordered sources and include directories from successful HDL jobs.

    A manifest proposal alone cannot attest to the executed closure. GHDL may
    analyze files in several jobs, while Verilator records its full closure in
    one lint invocation. Neither frontend establishes a named source stage.
    """
    analyzed: list[str] = []
    includes: list[str] = []
    for invocation in candidate.invocations:
        if invocation.outcome != "success":
            continue
        if invocation.command == "verilator":
            analyzed = list(invocation.source_files)
            includes = list(invocation.include_dirs)
        elif invocation.command == "ghdl" and "-a" in invocation.argv:
            for path in invocation.source_files:
                if path not in analyzed:
                    analyzed.append(path)
            includes = list(invocation.include_dirs)
    return analyzed, includes


def _validated_vhdl_libraries(
    candidate: CandidateResult | None, repo_root: str,
) -> dict[str, Any] | None:
    """Project only libraries observed on the selected GHDL analyze job."""
    if candidate is None:
        return None
    root = Path(repo_root).resolve()
    known: dict[str, str] = {}
    for invocation in candidate.invocations:
        if invocation.command != "ghdl" or "-a" not in invocation.argv:
            continue
        library = next((arg.split("=", 1)[1] for arg in invocation.argv
                        if arg.startswith("--work=")), "work")
        for source in invocation.source_files or invocation.input_files:
            path = Path(source)
            if path.is_absolute():
                try:
                    path = path.relative_to(root)
                except ValueError:
                    continue
            if path.suffix.lower() in {".vhd", ".vhdl"}:
                known[path.as_posix()] = library
    if not known:
        return None
    selected_vhdl = {path for path in candidate.files
                     if Path(path).suffix.lower() in {".vhd", ".vhdl"}}
    if selected_vhdl - known.keys():
        raise ValueError("selected GHDL job lacks analyzed library evidence for every VHDL source")
    libraries = set(known.values())
    default = next(iter(libraries)) if len(libraries) == 1 else "work"
    return {"default_library": default,
            "library_overrides": {path: library for path, library in known.items()
                                  if library != default}}


def _validated_tool_options(
    candidate: CandidateResult | None, *, include_invoked_defines: bool = False,
) -> dict[str, Any] | None:
    """Promote only selected flags present on a successful HDL invocation."""
    if candidate is None or not candidate.extra_flags:
        return None
    selected = list(candidate.extra_flags)
    for invocation in reversed(candidate.invocations):
        tool = invocation.command.split(" ", 1)[0]
        if tool not in {"verilator", "ghdl"} or invocation.outcome != "success":
            continue
        if any(flag not in invocation.argv for flag in selected):
            continue
        if include_invoked_defines:
            # The unavailable-FuseSoC fallback must publish the same defines
            # that its successful frontend job actually used. Their default
            # legacy origin remains visible in the report, not reclassified
            # as authored manifest metadata.
            selected.extend(arg for arg in invocation.argv
                            if arg.startswith(("-D", "+define+")) and arg not in selected)
        defines: list[str] = []
        flags: list[str] = []
        for flag in selected:
            macro = (flag[2:] if flag.startswith("-D") else
                     flag[len("+define+"):] if flag.startswith("+define+") else "")
            if tool == "verilator" and re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.+\-]+)?", macro
            ) and macro not in defines:
                defines.append(macro)
            else:
                flags.append(flag)
        stage: dict[str, Any] = {}
        if defines:
            stage["defines"] = defines
        if flags:
            stage["flags"] = {tool: flags}
        return {"simulation": stage} if stage else None
    return None


def _save_report_with_context(
    report: "DiscoveryReport",
    output_dir: str,
    repo_name: str,
    run_context: "RunContext",
    canonical_config_path: str | None = None,
) -> str:
    """Save the discovery report and hand off the path/data on the context.

    On success, sets ``run_context.report_path`` and
    ``run_context.report_data`` to the saved path and the exact
    dictionary that was written to disk. On failure, clear both fields
    and preserve the caller's existing error handling.
    """
    import json as _json

    try:
        if run_context.cache.get("embedded_patch_input_sha256"):
            report.core_input_digest = run_context.cache["embedded_patch_input_sha256"]
        from processor_discover.core.api import compute_candidate_id, propose_source_sets
        lineage = report.generated_lineage or {}
        generated = ([item["path"] for item in lineage.get("generated_files", [])]
                     if not lineage.get("errors") and all(
                         edge.get("outcome") == "success" for edge in lineage.get("edges", []))
                     else [])
        authored = [item["path"] for item in lineage.get("authored_sources", [])]
        manifest = report.manifest_selection or run_context.cache.get("manifest_selection") or {}
        planned = manifest.get("effective_files", []) if manifest.get("status") == "supported" else []
        for candidate in report.candidates:
            if candidate.source_sets is not None:
                continue
            # A verified generator's authored inputs are provenance only; its
            # emitted RTL is the candidate's base closure.
            job_files, job_includes = _selected_hdl_job(candidate)
            base = (candidate.files if generated and set(candidate.files).issubset(set(generated))
                    else generated) if generated else (
                (job_files or planned) if planned else candidate.files
            )
            # A lint closure is not a simulation-stage selection. Without an
            # authored stage delta, the optional simulation delta is empty.
            source_files = authored or manifest.get("source_files") or base
            binding = candidate.build_context.get("vhdl_binding") or {}
            libraries = dict(binding.get("libraries") or {})
            if not libraries:
                # Legacy GHDL records its effective library in each analyze
                # argv. Infer only for files actually analyzed by this run.
                root = Path(run_context.repo_root).resolve()
                for invocation in candidate.invocations:
                    if invocation.command != "ghdl" or "-a" not in invocation.argv:
                        continue
                    work = next((arg.split("=", 1)[1] for arg in invocation.argv
                                 if arg.startswith("--work=")), "work")
                    for source in invocation.source_files:
                        path = Path(source)
                        if path.is_absolute():
                            try:
                                path = path.relative_to(root)
                            except ValueError:
                                continue
                        if path.suffix.lower() in {".vhd", ".vhdl"}:
                            libraries[path.as_posix()] = work
            default_library = (run_context.cache.get("vhdl_source_contract") or {}) \
                .get("source_sets", {}).get("vhdl", {}).get("default_library")
            vhdl_base = [path for path in base if Path(path).suffix.lower() in {".vhd", ".vhdl"}]
            if default_library is None and vhdl_base and all(path in libraries for path in vhdl_base):
                known = {libraries[path] for path in vhdl_base}
                if len(known) == 1:
                    default_library = next(iter(known))
            candidate.source_sets = propose_source_sets(
                str(run_context.repo_root), list(base), source_files=list(source_files),
                default_library=default_library,
                library_overrides={path: library for path, library in libraries.items()
                                   if path in base and library != default_library},
                generated_files=generated,
            )
            if planned:
                matched = bool(job_files) and job_files == planned and candidate.files == job_files
                hdl_jobs = [inv for inv in candidate.invocations
                            if inv.outcome == "success" and
                            (inv.command == "verilator" or
                             (inv.command == "ghdl" and "-a" in inv.argv))]
                candidate.source_sets["selected_target_evidence"] = {
                    "manifest_path": manifest["manifest_path"],
                    "manager": manifest["manager"],
                    "target": manifest["target"],
                    "source_proposals": list(manifest["source_proposals"]),
                    "planned_files": list(planned),
                    "job_files": job_files,
                    "job_include_dirs": job_includes,
                    "job_invocation_ids": [inv.invocation_id for inv in hdl_jobs],
                    "job_frontends": list(dict.fromkeys(inv.command for inv in hdl_jobs)),
                    "job_define_flags": [arg for inv in hdl_jobs for arg in inv.argv
                                         if arg.startswith(("+define+", "-D"))],
                    "job_language_flags": [
                        arg for inv in hdl_jobs for index, arg in enumerate(inv.argv)
                        if arg.startswith(("--language=", "--std="))
                        or arg == "--language"
                        or (index > 0 and inv.argv[index - 1] == "--language")
                    ],
                    "authored_include_dirs": list(manifest["include_dirs"]),
                    "authored_defines": list(manifest["defines"]),
                    "job_matches_plan": matched,
                    "stage_attribution": "unproven",
                }
                if candidate.status == "compilation_success" and not matched:
                    candidate.source_sets["status"] = "invalid"
                    candidate.source_sets["errors"].append(
                        "selected_target: successful HDL job does not match planned target closure")
            if lineage.get("errors") and candidate.source_sets["status"] == "proposed":
                candidate.source_sets["status"] = "invalid"
                candidate.source_sets["errors"].extend(
                    f"generated_lineage: {error}" for error in lineage["errors"])
        if report.successful_candidate is not None and report.successful_candidate.source_sets is None:
            matching = next((candidate for candidate in report.candidates
                             if candidate.candidate_id == report.successful_candidate.candidate_id), None)
            if matching is not None:
                report.successful_candidate.source_sets = matching.source_sets
        ranking = [dict(record) for record in run_context.cache.get("ranking", [])]
        repo_root = Path(run_context.repo_root).resolve()

        def _ranking_path(path: str | None) -> str | None:
            if path is None:
                return None
            source = Path(path)
            if source.is_absolute():
                try:
                    source = source.relative_to(repo_root)
                except ValueError:
                    pass
            return source.as_posix()

        for record in ranking:
            record["top_file"] = _ranking_path(record["top_file"])
        requested = run_context.top_module_override
        if (requested and not any(record["top_module"] == requested for record in ranking)
                and not any(candidate.top_module == requested for candidate in report.candidates)):
            ranking.append({"top_module": requested, "top_file": None,
                            "score": 0, "score_components": {},
                            "reasons": ["requested_top_not_found"],
                            "original_rank": 0, "declaration_order": 0,
                            "eligible": False, "kind": "unknown",
                            "evidence": [], "confidence": "low"})
        for record in ranking:
            matching = next((candidate for candidate in report.candidates
                             if candidate.top_module == record["top_module"]
                             and _ranking_path(candidate.top_file) == record["top_file"]), None)
            if matching is not None:
                record["candidate_id"] = matching.candidate_id
                record["build_context"] = matching.build_context
            else:
                record["build_context"] = {
                    "dependency_target": run_context.dependency_target,
                    "language_version": run_context.cache.get("ranking_language_version"),
                }
                if run_context.selected_projection is not None:
                    record["build_context"]["selected_binding"] = run_context.selected_projection
                record["candidate_id"] = compute_candidate_id(
                    record["top_module"], record["top_file"], [], [], [], {},
                    record["build_context"], repo_root=str(run_context.repo_root))
        first_heuristic = run_context.cache.get("heuristic_first_top")
        for record in ranking:
            roles = []
            if record["top_module"] == requested:
                roles.append("requested")
            if record["top_module"] == first_heuristic:
                roles.append("first_heuristic")
            record["roles"] = roles
        report.ranking = ranking
        report.manifest_selection = run_context.cache.get("manifest_selection")
        report.source_plan = run_context.cache.get("source_plan")
        from processor_discover.sources.effective_inputs import assemble_effective_inputs
        report.effective_compilation_inputs = assemble_effective_inputs(
            report, run_context.cache.get("vhdl_source_contract"))
        report.cache_evidence = run_context.cache.get("generated_cache_evidence")
        report.generator_recipes = _assembled_generator_recipes(report, run_context)
        # Phase 8's opt-in caller completes the exact attempt after the HDL job
        # and resaves this same report through the schema-valid publisher.
        if run_context.cache.get("capture_search_report"):
            run_context.cache["search_report_object"] = report
        _attach_dis_proposals(report, run_context)
        _attach_source_metadata(report, run_context)
        _attach_interface_clues(report, run_context)
        report.canonical_config_path = canonical_config_path
        path = save_discovery_report(report, output_dir, repo_name)
        with open(path, "r", encoding="utf-8") as fh:
            run_context.report_data = _json.load(fh)
        run_context.report_path = path
        return path
    except Exception:
        run_context.report_path = None
        run_context.report_data = None
        raise


def _attach_interface_clues(report: "DiscoveryReport", context: "RunContext") -> None:
    """Observe only the selected top declaration in its selected source file."""
    candidate = report.successful_candidate
    revision = report.provenance.get("repository_revision") or "unavailable"
    clue = {"status": "unknown", "candidate_id": candidate.candidate_id if candidate else None,
            "top_module": candidate.top_module if candidate else None,
            "top_file": candidate.top_file if candidate else None,
            "source_revision": revision, "ports": [], "diagnostics": []}
    report.interface_clues = clue
    if candidate is None or not candidate.top_module or not candidate.top_file:
        clue["reason"] = "selected top declaration is unavailable"
        return
    root = Path(context.repo_root).resolve()
    source = Path(candidate.top_file)
    try:
        if source.is_absolute():
            source = source.relative_to(root)
        if ".." in source.parts or not source.parts:
            raise ValueError("source path escapes repository")
        target = (root / source).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError("selected source is unavailable")
        source_bytes = target.read_bytes()
        content = source_bytes.decode("utf-8")
        clue["top_file_sha256"] = hashlib.sha256(source_bytes).hexdigest()
        if source.suffix.lower() in {".v", ".sv"}:
            from processor_discover.sources.sv_ports import extract_port_clues
            result = extract_port_clues(source.as_posix(), content, revision)
            selected = [port for port in result.ports if port.module_name == candidate.top_module]
            detail = "width_text"
        elif source.suffix.lower() in {".vhd", ".vhdl"}:
            from processor_discover.sources.vhdl_ports import extract_port_clues
            result = extract_port_clues(source.as_posix(), content, revision)
            selected = [port for port in result.ports
                        if port.entity_name.lower() == candidate.top_module.lower()]
            detail = "type_text"
        else:
            raise ValueError("selected source language has no port extractor")
    except (OSError, UnicodeError, ValueError) as exc:
        clue["reason"] = str(exc)
        return
    clue["top_file"] = source.as_posix()
    clue["diagnostics"] = list(result.diagnostics)
    if not selected:
        clue["reason"] = "selected top has no observed port declarations"
        return
    counts: dict[str, int] = {}
    for port in selected:
        key = port.port_name.lower() if detail == "type_text" else port.port_name
        counts[key] = counts.get(key, 0) + 1
    duplicate_diagnostics = [item for item in result.diagnostics if "duplicate port " in item]
    for port in selected:
        key = port.port_name.lower() if detail == "type_text" else port.port_name
        conflict = counts[key] > 1 or any(
            f"duplicate port {port.port_name} ".lower() in item.lower()
            for item in duplicate_diagnostics)
        unknown = conflict or not port.direction or (detail == "type_text" and port.type_text is None)
        record = {"name": port.port_name, "direction": port.direction or None,
                  "width_or_type_text": getattr(port, detail),
                  "source_location": port.source_location,
                  "source_revision": port.source_revision,
                  "ambiguous": port.ambiguous or unknown,
                  "status": "unknown" if unknown else "observed"}
        if unknown:
            record["reason"] = ("conflicting declaration" if conflict else
                                "direction or type is unavailable")
            record["direction"] = None
            record["width_or_type_text"] = None
        clue["ports"].append(record)
    clue["status"] = "observed" if any(p["status"] == "observed" for p in clue["ports"]) else "unknown"
    if clue["status"] == "unknown":
        clue["reason"] = "selected top declarations are unresolved"


def _attach_dis_proposals(report: "DiscoveryReport", context: "RunContext") -> None:
    """Attach review evidence only; no catalog search, command, or config mutation."""
    from processor_discover.search.catalog_proposals import extract_catalog_proposals
    from processor_discover.sources.provisional_clues import Observation, build_provisional_clues

    catalog = context.selection_catalog
    family = context.selection_family
    def recipe_dicts(proposals):
        return [{**recipe.to_dict(), "source_files": list(recipe.source_files),
                 "argv": list(recipe.argv)} for recipe in proposals.recipes]
    try:
        proposals = extract_catalog_proposals(
            {family: catalog} if catalog is not None and family else {},
            recipes=context.selection_recipes)
    except ValueError as exc:
        # Report-only extraction must not suppress a failed/no-command report.
        report.catalog_proposals = {
            "status": "invalid", "reason": str(exc),
            "declarations": [], "recipes": [], "selected_binding": None,
        }
    else:
        if catalog is None or not family:
            report.catalog_proposals = {
                "status": "unavailable", "reason": "caller_catalog_or_family_absent",
                "declarations": [], "recipes": recipe_dicts(proposals), "selected_binding": None,
            }
        else:
            report.catalog_proposals = {
                "status": "proposed", "declarations": [d.to_dict() for d in proposals.declarations],
                "recipes": recipe_dicts(proposals),
                "selected_binding": ({"status": "projected", "projection": context.selected_projection}
                                     if context.selected_projection is not None else None),
            }

    revision = report.provenance.get("repository_revision") or "unavailable"
    observations = []
    seen = set()

    def add(kind, value, origin, reference):
        if kind == "clock" and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str) or not value or not reference:
            return
        key = (kind, value, origin, reference)
        if key not in seen:
            seen.add(key)
            observations.append(Observation(kind, value, origin, reference, revision))

    for candidate in report.candidates:
        ref = f"candidate:{candidate.candidate_id}"
        for path in (candidate.source_sets or {}).get("source_files", candidate.files):
            add("source", path, "source_declaration", ref)
        if candidate.top_file:
            add("top", candidate.top_module, "source_declaration", ref)
    for record in report.ranking:
        if record.get("top_file"):
            add("top", record.get("top_module"), "source_declaration",
                f"ranking:{record['candidate_id']}:{record['top_file']}")
    if context.top_module_override:
        add("top", context.top_module_override, "user_claim", "request:top_module_override")
    if (context.selected_projection is not None and
            any(binding.get("kind") == "top_module" for binding in
                context.selected_projection.get("bindings", {}).values())):
        add("top", context.selected_projection.get("top_module"), "user_claim",
            "selection:selected_projection.top_module")
    for record in report.provenance_records or []:
        if record.get("origin") not in {"explicit_claim", "user_claim"}:
            continue
        kind = {"isa": "isa", "march": "isa", "clock": "clock", "clock_hz": "clock"}.get(record.get("property"))
        if kind:
            add(kind, record.get("value"), "user_claim",
                record.get("evidence_reference") or f"claim:{record['property']}")
    report.provisional_clues = [clue.to_dict() for clue in
                                build_provisional_clues(observations, source_revision=revision)]


def _attach_source_metadata(report: "DiscoveryReport", context: "RunContext") -> None:
    """Attach bounded source claims as report proposals, never as core values."""
    from processor_discover.sources.metadata import scan_source_metadata

    revision = report.provenance.get("repository_revision") or "unavailable"
    dirty = report.provenance.get("repository_dirty")
    provenance_state = "clean" if dirty is False and revision != "unavailable" else (
        "dirty" if dirty is True else "unavailable")
    files = [path for candidate in report.candidates for path in candidate.files]
    try:
        proposal = scan_source_metadata(context.repo_root, files, source_revision=revision)
    except (OSError, ValueError) as exc:
        report.metadata_proposals = {"status": "unavailable", "reason": str(exc),
                                     "provenance_state": provenance_state,
                                     "source_revision": revision}
        return
    report.metadata_proposals = {"status": "proposed", "provenance_state": provenance_state,
                                 **proposal.to_dict()}
    records = list(report.field_evidence or [])
    for kind in ("description", "license", "notes", "isa"):
        evidence = ([claim.source_ref for claim in proposal.text_claims if claim.kind == kind]
                    if kind != "isa" else
                    [hint.source_ref for hint in proposal.isa_hints if hint.source_ref])
        conflicting = (kind in {"description", "license"} and
                       len({claim.value for claim in proposal.text_claims
                            if claim.kind == kind and (kind != "license" or claim.scope == "repository")}) > 1)
        conflicting = conflicting or (kind == "isa" and any(
            hint.status == "conflicting" for hint in proposal.isa_hints))
        proposed = bool(evidence) and not conflicting and not (
            kind == "license" and proposal.license is None)
        records.append({"legacy_path": kind, "status": "proposed" if proposed else "unknown",
                        "value_pointer": f"/metadata_proposals/{'isa_hints' if kind == 'isa' else kind}",
                        "evidence_refs": evidence,
                        "reason": "conflicting_source_claims" if conflicting else (
                            "unreviewed_source_claim" if proposed else "no_repository_scoped_claim")})
    report.field_evidence = records


def _capture_staged_artifacts(stage: Path, original: Path, evidence: Dict[str, Any],
                              suffixes: tuple[str, ...]) -> None:
    """Record bounded new or changed regular outputs before scratch cleanup."""
    found: Dict[str, str] = {}
    visited = 0
    for directory, dirs, files in os.walk(stage, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(directory) / d).is_symlink())
        visited += len(dirs)
        if visited > 4096:
            break
        for name in sorted(files):
            visited += 1
            if visited > 4096 or len(found) >= 32:
                break
            relative = (Path(directory) / name).relative_to(stage)
            if not name.endswith(suffixes):
                continue
            try:
                digest = digest_preparation_artifact(stage, relative, max_bytes=16 * 1024 * 1024)
                prior = original / relative
                if prior.exists():
                    prior_digest = digest_preparation_artifact(original, relative, max_bytes=16 * 1024 * 1024)
                    if digest == prior_digest:
                        continue
                found[relative.as_posix()] = digest
            except (ArtifactRejected, OSError, ValueError):
                continue
        if visited > 4096 or len(found) >= 32:
            break
    if found:
        evidence.setdefault("artifact_digests", {}).update(found)


def _verify_generated_lineage(repo_root, stage, source_files, generated_files,
                              evidence, recipe_id):
    """Verify scratch bytes and recorded producer digests before promotion."""
    records = []
    producer_evidence = [item for item in evidence if item.get("command") != "verilator"]
    successful = [item for item in producer_evidence if item.get("outcome") == "success"]
    if successful and producer_evidence[-1].get("outcome") == "success":
        producer_evidence = successful[-1:]
    for item in producer_evidence:
        if item.get("command") == "verilator":
            continue
        records.append(CandidateInvocationRecord(
            command=item.get("command", recipe_id), argv=list(item.get("argv", [])),
            input_files=list(item.get("input_files", [])),
            source_files=list(source_files), raw_log=item.get("raw_log", ""),
            exit_code=item.get("exit_code"), outcome=item.get("outcome", "failure"),
            reason=item.get("reason", ""),
            artifact_digests=dict(item.get("artifact_digests", {})),
        ))
    # The reviewed recipe version alone is insufficient: the selected main
    # class, SBT/Mill command and retry order are effective recipe inputs.
    # Normalize disposable paths before they enter the lineage identity.
    recipe_commands = [
        (item.get("command", ""), [
            str(arg).replace(str(stage), "__WORKDIR__").replace(
                str(repo_root), "__REPO__")
            for arg in item.get("argv", [])
        ])
        for item in producer_evidence
    ]
    effective_recipe = hashlib.sha256(json.dumps(
        [recipe_id, recipe_commands], sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    lineage = build_lineage(
        authored_root=Path(repo_root), isolation_root=Path(stage),
        authored_sources=list(dict.fromkeys(source_files)),
        expected_generated_files=list(generated_files), invocations=records,
        recipe_id=effective_recipe,
    )
    return lineage


def _bluespec_rtl_closure(stage: Path, authored_root: Path, top: str) -> tuple[list[str], list[str]]:
    """Select emitted modules and repository RTL providers needed by a BSC top.

    An emitted file is new or differs from the authored checkout.  When the
    checkout contains several providers for one library module, prefer the
    shortest repository path and let the actual frontend validate the choice.
    No reference configuration participates in this selection.
    """
    from ..lang.chisel_manager import generated_rtl_closure

    staged = []
    for path in stage.rglob("*.v"):
        rel = path.relative_to(stage)
        if ".git" in rel.parts or path.is_symlink() or not path.is_file():
            continue
        staged.append(rel.as_posix())
    if len(staged) > 4096:
        raise ArtifactRejected("too many Bluespec RTL files to plan")
    staged.sort()
    generated = []
    static = []
    for rel in staged:
        current = stage / rel
        original = authored_root / rel
        current_digest = digest_preparation_artifact(stage, rel, max_bytes=16 * 1024 * 1024)
        if not original.exists() or original.is_symlink():
            generated.append(rel)
        elif digest_preparation_artifact(authored_root, rel, max_bytes=16 * 1024 * 1024) != current_digest:
            generated.append(rel)
        else:
            static.append(rel)
    # A static file can declare several modules. Keep one deterministic
    # provider per module; duplicate declarations in selected files still
    # make generated_rtl_closure fail closed.
    generated_modules = set()
    for rel in generated:
        content = (stage / rel).read_text(encoding="utf-8", errors="replace")
        generated_modules.update(re.findall(r"(?m)^\s*module\s+(\w+)", content))
    providers: dict[str, str] = {}
    for rel in static:
        content = (stage / rel).read_text(encoding="utf-8", errors="replace")
        for module in re.findall(r"(?m)^\s*module\s+(\w+)", content):
            if module in generated_modules:
                continue
            candidate = (len(Path(rel).parts), len(rel), rel)
            previous = providers.get(module)
            if previous is None or candidate < (len(Path(previous).parts), len(previous), previous):
                providers[module] = rel
    selected_static = sorted(set(providers.values()))
    paths = [str(stage / rel) for rel in generated + selected_static]
    selected = generated_rtl_closure(paths, top)
    if not selected:
        raise ArtifactRejected("Bluespec RTL dependency closure is ambiguous or missing")
    closure = [Path(path).relative_to(stage).as_posix() for path in selected]
    emitted = [rel for rel in closure if rel in set(generated)]
    if not emitted:
        raise ArtifactRejected("Bluespec top has no emitted RTL")
    return closure, emitted


def _record_recipe_proposals(context, family, language, authored_sources, evidence,
                             launched_argv, recipe_id):
    """Project ordered branch evidence; only our bounded launches attest review."""
    # Authored occurrences are provenance, including intentional repeats.
    source_files = list(authored_sources)
    launch_index = 0
    for item in evidence:
        argv = item.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            continue
        review_reference = None
        # A manager record must match an actual invocation of this branch's
        # Bubblewrap runner. Command spelling and exit status alone prove nothing.
        for index in range(launch_index, len(launched_argv)):
            launched, sandbox_started = launched_argv[index]
            if argv == launched:
                launch_index = index + 1
                if sandbox_started and ((language == "chisel" and argv[0] in {"sbt", "mill"})
                                        or (language == "bluespec" and argv[0] == "bsc")):
                    review_reference = recipe_id
                break
        proposal = {"family": family, "language": language,
                    "source_files": source_files, "argv": list(argv)}
        if review_reference:
            proposal["review_reference"] = review_reference
        context.selection_recipes.append(proposal)


def _assembled_generator_recipes(report, context):
    """Bind branch-local reviewed declarations to captured commands and bytes."""
    from processor_discover.generation.scala_recipes import adapt_invocation, make_scala_recipe
    from processor_discover.generation.bsc_recipes import extract_bsc_recipe_proposals

    records = [inv for candidate in report.candidates for inv in candidate.invocations]
    lineage = report.generated_lineage or {}
    publishable = (bool(lineage.get("generated_files")) and not lineage.get("errors")
                   and all(edge.get("outcome") == "success" for edge in lineage.get("edges", [])))
    recipes = []
    used = set()
    for index, proposal in enumerate(context.selection_recipes):
        argv = proposal.get("argv", [])
        tool = argv[0] if argv else None
        language = proposal.get("language")
        if (language == "chisel" and tool not in {"sbt", "mill"}) or (
                language == "bluespec" and tool != "bsc"):
            continue
        matched = next(((position, inv) for position, inv in enumerate(records)
                        if position not in used and inv.command == tool and inv.argv == argv), None)
        if matched:
            used.add(matched[0])
        invocation = matched[1] if matched else None
        reviewed = bool(proposal.get("review_reference") and invocation
                        and invocation.isolation_mode == "bubblewrap")
        # The runner records the exact command; declaration remains a separate
        # review claim, even when the two argument vectors have equal bytes.
        target = None
        if tool == "sbt":
            target = next((arg for arg in argv[1:] if arg.startswith("runMain ")), None)
        elif tool == "mill" and len(argv) > 1:
            target = argv[1]
        elif tool == "bsc" and "-g" in argv:
            position = argv.index("-g")
            target = argv[position + 1] if position + 1 < len(argv) else None
        recipe_id = hashlib.sha256(json.dumps([proposal.get("review_reference"), language, argv],
                                              separators=(",", ":")).encode()).hexdigest()
        try:
            if language == "chisel":
                declared = make_scala_recipe(
                    recipe_id=recipe_id, tool=tool, target_or_preset=target,
                    authored_inputs=proposal.get("source_files", []), declared_argv=argv,
                    unresolved_fields=("build_tool", "scala_version"),
                    review_state="reviewed" if reviewed else "unreviewed",
                    review_reference=proposal.get("review_reference") if reviewed else None,
                )
                if invocation:
                    adapted = adapt_invocation(declared, {"command": invocation.command,
                                                          "argv": invocation.argv, "outcome": invocation.outcome})
                    reviewed = reviewed and adapted.actual_argv == tuple(argv)
            else:
                # The pure BSC adapter validates ordered inputs and the
                # declaration; execution remains proven by the runner record.
                extract_bsc_recipe_proposals([{
                    "recipe_id": recipe_id, "tool": "bsc", "target": target,
                    "source_files": proposal.get("source_files", []), "argv": argv,
                    "review_reference": proposal.get("review_reference") if reviewed else None,
                }])
        except ValueError:
            reviewed = False
        jdk = None
        if tool == "sbt" and "-java-home" in argv:
            position = argv.index("-java-home")
            jdk = argv[position + 1] if position + 1 < len(argv) else None
        if jdk is None and invocation:
            match = re.search(r"(?i)(?:java|jdk)[^\n]*?\b(\d+(?:\.\d+)+)\b", invocation.raw_log)
            jdk = match.group(1) if match else None
        links = []
        produced_by_record = bool(
            matched and invocation and any(
                edge.get("invocation_index") == invocation.invocation_index
                and edge.get("command") == tool
                and edge.get("outcome") == "success"
                and edge.get("generated_files")
                and edge.get("authored_sources") == proposal.get("source_files")
                and edge.get("authored_sources") == [
                    source.get("path") for source in lineage.get("authored_sources", [])
                ]
                for edge in lineage.get("edges", [])
            )
        )
        if reviewed and invocation and invocation.outcome == "success" and publishable and produced_by_record:
            for source in lineage.get("authored_sources", []):
                for output in lineage.get("generated_files", []):
                    links.append({"source": source["path"], "source_sha256": source["sha256"],
                                  "output": output["path"], "output_sha256": output["sha256"]})
        recipes.append({
            "recipe_id": recipe_id,
            "language": language, "tool": tool, "target": target, "preset": None,
            "authored_inputs": list(proposal.get("source_files", [])),
            "declared_argv": list(argv), "actual_argv": list(invocation.argv) if invocation else None,
            "review_state": "reviewed" if reviewed else "unreviewed",
            "review_reference": proposal.get("review_reference") if reviewed else None,
            "invocation_status": invocation.outcome if invocation else "skipped",
            "environment": {"tool_version": report.provenance.get("tool_versions", {}).get(tool, "unavailable"),
                            "jdk": jdk, "network": "isolated" if invocation and invocation.isolation_mode == "bubblewrap" else "unavailable"},
            "source_to_output": links,
            "unresolved_legacy_fields": ["build_tool", "scala_version"],
        })
    return recipes or None


def _build_bluespec_candidate_result(
    invocation_evidence: "List[Dict[str, Any]]",
    top_module: str,
    files: List[str],
    exit_code: int | None,
    errors: "List[str]",
    status: str,
    log_path: str,
    extra_flags: "List[str]",
    parameters: dict | None = None,
) -> CandidateResult:
    """Build a CandidateResult from Bluespec invocation evidence.

    This is extracted from the .bsv branch of ``generate_processor_config``
    so that the report-building logic can be tested in isolation.
    """
    invocations: List[CandidateInvocationRecord] = []
    for evid in invocation_evidence:
        invocations.append(
            CandidateInvocationRecord(
                command=evid.get("command", "bsc"),
                argv=evid.get("argv", []),
                input_files=evid.get("input_files", []),
                source_files=list(evid.get("input_files", [])),
                include_dirs=list(evid.get("include_dirs", [])),
                raw_log=evid.get("raw_log", ""),
                exit_code=evid.get("exit_code"),
                outcome=evid.get("outcome", "failure"),
                reason=evid.get("reason", ""),
                cwd=evid.get("cwd"),
                artifact_digests=dict(evid.get("artifact_digests", {})),
                artifact_inputs={path: list(evid.get("input_files", [])) for path in evid.get("artifact_digests", {})},
                isolation_mode=evid.get("isolation_mode"),
                elapsed_seconds=evid.get("elapsed_seconds"),
                output_truncated=evid.get("output_truncated", False),
                output_bytes_seen=evid.get("output_bytes_seen"),
                output_limit_bytes=evid.get("output_limit_bytes"),
            )
        )

    return CandidateResult(
        top_module=top_module,
        top_file="",
        roles=["first_heuristic"],
        heuristic_rank=1,
        status=status,
        files=files,
        include_dirs=[],
        extra_flags=extra_flags,
        parameters=dict(parameters or {}),
        compile_command="",
        exit_code=exit_code,
        errors=errors,
        log_path=log_path,
        invocations=invocations,
    )


def normalize_generated_config(
    config: dict,
    repo_root: str | None = None,
    invocation_sink: list | None = None,
    context: RunContext | None = None,
    comparison_profile: str | None = None,
    phase7_cache: dict | None = None,
) -> dict:
    """Apply the shared contract and validate generated RTL when a checkout is available.

    Record each executed Verilator lint call in *invocation_sink* when supplied.
    """
    if comparison_profile not in (None, "rv_bench_rtl_validation"):
        raise ValueError("unsupported generated RTL comparison profile")
    config["schema_version"] = "2.0"
    config["sim_files"] = list(config.get("sim_files") or config.get("files") or [])
    config.setdefault("march", "rv32i")
    config.setdefault("two_memory", False)
    generated = bool(config.get("is_simulable") and config["sim_files"] and config.get("top_module"))
    success = False
    status = "failure"
    evidence = "generator did not produce a complete RTL configuration"
    command = []
    cache_decision = None
    cache_root = None
    cache_disposition = None
    if generated and repo_root:
        missing = [path for path in config["sim_files"] if not os.path.isfile(os.path.join(repo_root, path))]
        if missing:
            evidence = f"missing generated source: {missing[0]}"
        else:
            command = ["verilator", "--lint-only", "--no-timing", "-Wno-fatal", "--top-module", config["top_module"]]
            command += [f"-I{path}" for path in config.get("include_dirs", [])]
            command += list(config.get("extra_flags", []))
            command += list(config["sim_files"])
            if comparison_profile == "rv_bench_rtl_validation":
                from processor_discover.core.legacy_input import _RV_BENCH_WARNINGS
                if (config["sim_files"] != ["VexRiscv.v"] or
                        config["top_module"] != "VexRiscv" or
                        config.get("include_dirs", []) or config.get("extra_flags", [])):
                    raise ValueError("unsupported pinned VexRiscv generated RTL profile inputs")
                command = ["verilator", "--lint-only", "-Wall", "--no-timing",
                           "-Wno-PROCASSWIRE", "--relative-includes", "-DEN_EXCEPT",
                           "-DEN_RVZICSR", "--language", "1800-2017", "--sv",
                           *_RV_BENCH_WARNINGS, "--top-module", "VexRiscv",
                           os.path.abspath(os.path.join(repo_root, "VexRiscv.v"))]
            if phase7_cache is not None:
                from processor_discover.generation.cache import cache_identity, read_artifact
                policy = phase7_cache if isinstance(phase7_cache, dict) else {}
                cache_root = Path(policy["cache_root"]) if isinstance(policy.get("cache_root"), (str, Path)) else Path(repo_root)
                source_root = Path(policy["source_root"]) if isinstance(policy.get("source_root"), (str, Path)) else Path(repo_root)
                source_files = policy.get("source_files", [])
                input_files = policy.get("input_files", [])
                # This opt-in path is limited to fully observed generated RTL.
                # Include directories and arbitrary switches can hide inputs.
                safe_flags = all(isinstance(flag, str) and re.fullmatch(r"-D[A-Za-z_][A-Za-z_0-9]*(?:=[A-Za-z_0-9]+)?", flag)
                                 for flag in config.get("extra_flags", []))
                required = {"cache_root", "source_root", "source_files", "input_files",
                            "repository_revision", "tool_versions", "selections", "frontend_version",
                            "container_version", "environment_policy", "effective_inputs_status", "lineage_status"}
                well_formed = (required <= policy.keys() and isinstance(policy.get("cache_root"), (str, Path))
                               and isinstance(policy.get("source_root"), (str, Path))
                               and isinstance(source_files, list)
                               and all(isinstance(item, (list, tuple)) and len(item) == 2
                                       and isinstance(item[0], str) and isinstance(item[1], str) for item in source_files)
                               and isinstance(input_files, list)
                               and all(isinstance(item, (list, tuple)) and len(item) == 2
                                       and isinstance(item[0], str) and isinstance(item[1], str) for item in input_files)
                               and isinstance(policy.get("selections"), dict)
                               and isinstance(policy.get("tool_versions"), dict)
                               and isinstance(policy["tool_versions"].get("verilator"), str))
                selected = [item[0] for item in source_files] if well_formed else []
                complete = (well_formed and comparison_profile is None and not config.get("include_dirs")
                            and safe_flags and bool(input_files) and selected == config["sim_files"])
                complete = complete and (context is None or
                    (context.stop_reason == "none" and context.remaining() != 0))
                if complete:
                    try:
                        # Verify paths with the bounded, no-symlink reader before
                        # examining source text for hidden include dependencies.
                        complete = all(digest_preparation_artifact(
                            Path(repo_root), path, max_bytes=16 * 1024 * 1024) == digest
                            for path, digest in source_files)
                        if complete:
                            complete = not any(b"`include" in (Path(repo_root) / path).read_bytes()
                                               for path in selected)
                        revision = subprocess.run(["git", "-C", str(source_root), "rev-parse", "HEAD"],
                                                  capture_output=True, text=True, check=True).stdout.strip()
                        dirty = bool(subprocess.run(["git", "-C", str(source_root), "status", "--porcelain"],
                                                    capture_output=True, text=True, check=True).stdout.strip())
                        version = subprocess.run(["verilator", "--version"], capture_output=True,
                                                 text=True, check=True).stdout.strip()
                        complete = complete and revision == policy["repository_revision"] and not dirty
                        complete = complete and version == policy["tool_versions"]["verilator"]
                    except (ArtifactRejected, OSError, KeyError, ValueError, subprocess.SubprocessError):
                        complete = False
                if complete:
                    cache_decision = cache_identity(
                        source_root=Path(repo_root), source_files=source_files,
                        input_root=source_root, input_files=input_files, argv=command,
                        selections={**policy["selections"], "selected_top": config["top_module"],
                                    "selected_files": list(config["sim_files"]),
                                    "selected_flags": list(config.get("extra_flags", []))},
                        tool_versions=policy["tool_versions"],
                        frontend_version=policy["frontend_version"],
                        container_version=policy["container_version"],
                        environment_policy=policy["environment_policy"],
                        repository_revision=revision, repository_dirty=dirty,
                        effective_inputs_status=policy["effective_inputs_status"],
                        lineage_status=policy["lineage_status"],
                        validation_gate_version="generated-verilator-lint-v2")
                if cache_decision is None:
                    cache_disposition = {"status": "bypassed", "reason": "incomplete selected job evidence"}
                elif not cache_decision.reusable:
                    cache_disposition = {"status": "bypassed", "reason": cache_decision.reason}
                else:
                    hit = read_artifact(cache_root, cache_decision.key, max_bytes=1024 * 1024)
                    entry_exists = (cache_root / (cache_decision.key + ".entry")).exists()
                    if hit is not None:
                        try:
                            payload = json.loads(hit.artifact)
                            if (payload.get("gate") != "generated-verilator-lint-v2" or
                                    payload.get("status") != "success" or
                                    not isinstance(payload.get("evidence"), str)):
                                hit = None
                        except (ValueError, AttributeError):
                            hit = None
                    cache_disposition = ({**hit.evidence} if hit is not None else
                                         {"status": "corrupt_rebuild" if entry_exists else "miss_rebuild",
                                          "cache_key": cache_decision.key})
                    if hit is not None:
                        # Revalidate bytes at the point of use. Publication performs
                        # its own current-output validation after this function.
                        again = cache_identity(
                            source_root=Path(repo_root), source_files=source_files,
                            input_root=source_root, input_files=input_files, argv=command,
                            selections={**policy["selections"], "selected_top": config["top_module"],
                                        "selected_files": list(config["sim_files"]),
                                        "selected_flags": list(config.get("extra_flags", []))},
                            tool_versions=policy["tool_versions"],
                            frontend_version=policy["frontend_version"], container_version=policy["container_version"],
                            environment_policy=policy["environment_policy"], repository_revision=revision,
                            repository_dirty=dirty, effective_inputs_status=policy["effective_inputs_status"],
                            lineage_status=policy["lineage_status"], validation_gate_version="generated-verilator-lint-v2")
                        if again.key == cache_decision.key:
                            success, status, evidence = True, "compilation_success", payload["evidence"]
                        else:
                            cache_disposition = {"status": "bypassed", "reason": "inputs changed during cache read"}
                            cache_decision = None
            stopped = context is not None and (
                context.remaining() == 0 or context.stop_reason in
                {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"}
            )
            if success and stopped:
                success = False
                cache_disposition = {"status": "bypassed", "reason": "run stopped before cached validation"}
            if success:
                pass
            elif not stopped and not shutil.which("verilator"):
                status = "inconclusive"
                evidence = "Verilator is unavailable for generated RTL validation"
                if invocation_sink is not None:
                    invocation_sink.append({
                        "command": "verilator",
                        "argv": list(command),
                        "input_files": list(config["sim_files"]),
                        "include_dirs": list(config.get("include_dirs", [])),
                        "raw_log": "",
                        "exit_code": None,
                        "outcome": "unavailable",
                        "reason": evidence,
                        "cwd": repo_root,
                    })
            else:
                remaining = context.remaining() if context else None
                if stopped:
                    status = "inconclusive"
                    evidence = f"{context.stop_reason} stopped generated RTL lint before launch"
                    if invocation_sink is not None:
                        invocation_sink.append({"command": "verilator", "argv": list(command),
                            "input_files": list(config["sim_files"]), "include_dirs": list(config.get("include_dirs", [])),
                            "raw_log": "", "exit_code": None, "outcome": "skipped", "reason": evidence, "cwd": repo_root})
                else:
                    lint_timeout = min(240, remaining) if remaining is not None else 240
                    run_limited = remaining is not None and remaining <= 240
                    try:
                        result = subprocess.run(command, cwd=repo_root, capture_output=True, text=True, timeout=lint_timeout)
                        raw_log = (result.stdout or "") + (result.stderr or "")
                        success = result.returncode == 0 and not re.search(r"(?m)^%Error(?:-|:)", raw_log)
                        status = "compilation_success" if success else "failure"
                        evidence = raw_log.strip() or "Verilator lint completed"
                        if success and cache_decision is not None and cache_decision.reusable:
                            from processor_discover.generation.cache import store_artifact
                            # A changed selected input must never be stored under
                            # the pre-run identity.
                            fresh = cache_identity(
                                source_root=Path(repo_root), source_files=source_files,
                                input_root=source_root, input_files=input_files, argv=command,
                                selections={**policy["selections"], "selected_top": config["top_module"],
                                            "selected_files": list(config["sim_files"]),
                                            "selected_flags": list(config.get("extra_flags", []))},
                                tool_versions=policy["tool_versions"],
                                frontend_version=policy["frontend_version"], container_version=policy["container_version"],
                                environment_policy=policy["environment_policy"], repository_revision=revision,
                                repository_dirty=dirty, effective_inputs_status=policy["effective_inputs_status"],
                                lineage_status=policy["lineage_status"], validation_gate_version="generated-verilator-lint-v2")
                            if fresh.key == cache_decision.key:
                                try:
                                    artifact = json.dumps({"gate": "generated-verilator-lint-v2", "status": "success",
                                                           "evidence": evidence}, sort_keys=True).encode()
                                    store_artifact(cache_root, cache_decision.key, artifact, max_bytes=1024 * 1024)
                                except (OSError, ValueError):
                                    cache_disposition = {"status": "store_failed", "cache_key": cache_decision.key}
                            else:
                                cache_disposition = {"status": "bypassed", "reason": "inputs changed during lint"}
                                success, status = False, "failure"
                                evidence = "selected inputs changed during lint"
                        if invocation_sink is not None:
                            invocation_sink.append({
                                "command": "verilator",
                                "argv": list(command),
                                "input_files": list(config["sim_files"]),
                                "include_dirs": list(config.get("include_dirs", [])),
                                "raw_log": raw_log,
                                "exit_code": result.returncode,
                                "outcome": "success" if success else "failure",
                                "reason": "" if success else evidence,
                                "cwd": repo_root,
                            })
                    except subprocess.TimeoutExpired as exc:
                        status = "inconclusive"
                        evidence = f"Verilator lint timed out after {lint_timeout} seconds"
                        if context is not None:
                            context.stop_reason = "run_timeout" if run_limited else "command_timeout"
                        if invocation_sink is not None:
                            def _decode(value):
                                return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")

                            invocation_sink.append({
                                "command": "verilator",
                                "argv": list(command),
                                "input_files": list(config["sim_files"]),
                                "include_dirs": list(config.get("include_dirs", [])),
                                "raw_log": _decode(exc.stdout) + _decode(exc.stderr),
                                "exit_code": None,
                                "outcome": "timeout",
                                "reason": evidence,
                                "cwd": repo_root,
                            })
                    except FileNotFoundError as exc:
                        status = "inconclusive"
                        evidence = f"Verilator is unavailable: {exc}"
                        if invocation_sink is not None:
                            invocation_sink.append({
                                "command": "verilator",
                                "argv": list(command),
                                "input_files": list(config["sim_files"]),
                                "include_dirs": list(config.get("include_dirs", [])),
                                "raw_log": "",
                                "exit_code": None,
                                "outcome": "unavailable",
                                "reason": evidence,
                                "cwd": repo_root,
                            })
    config["is_simulable"] = success
    if phase7_cache is not None and context is not None:
        context.cache["generated_cache_evidence"] = cache_disposition or {"status": "bypassed", "reason": "lint not eligible"}
    config["discovery"] = {
        "schema_version": "2.0",
        "has_successful_candidate": success,
        "candidate_status": status,
        "defaults": {"march": "default", "two_memory": "default"},
        "validation_gate": {"passed": success, "level": "verilator_lint" if command else "none", "command": command, "evidence": evidence},
    }
    return config


def _source_linked_generated_plans(
    repo_root: str, generated_files: list[str], primary_top: str,
    repo_name: str, limit: int,
) -> list[tuple[str, list[str]]]:
    """Choose bounded emitted tops also declared by the Scala source tree."""
    if limit <= 0 or not generated_files:
        return []
    root = Path(repo_root).resolve()
    paths: list[Path] = []
    emitted: set[str] = set()
    for name in generated_files:
        path = root / name
        if (Path(name).is_absolute() or ".." in Path(name).parts or path.is_symlink()
                or not path.is_file() or not path.resolve().is_relative_to(root)):
            return []
        paths.append(path)
        emitted.update(re.findall(r"(?m)^\s*module\s+([A-Za-z_]\w*)\b",
                                  path.read_text(encoding="utf-8", errors="replace")))
    declared: set[str] = set()
    for scala_file in find_scala_files(repo_root):
        source = Path(scala_file).read_text(encoding="utf-8", errors="replace")
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.DOTALL)
        declared.update(re.findall(r"(?m)^\s*(?:class|object)\s+([A-Za-z_]\w*)\b", source))
    normalize = lambda value: re.sub(r"[^a-z0-9]", "", value.lower())
    repo_key = normalize(repo_name)
    repo_parts = [normalize(part) for part in re.split(r"[-_]", repo_name) if len(part) >= 4]

    def rank(name: str) -> tuple[int, str]:
        key = normalize(name)
        score = 100 if key == repo_key else 0
        score += 20 if name.lower().endswith(("core", "cpu", "processor", "tile")) else 0
        score += 10 if any(key.startswith(part) for part in repo_parts) else 0
        return (-score, name)

    plans: list[tuple[str, list[str]]] = []
    for name in sorted((emitted & declared) - {primary_top}, key=rank):
        if len(plans) >= limit:
            break
        if not (rank(name)[0] < 0):
            continue
        closure = generated_rtl_closure([str(path) for path in paths], name)
        if closure:
            plans.append((name, [Path(path).relative_to(root).as_posix() for path in closure]))
    return plans


def _generated_scala_alternatives(
    config: dict, repo_root: str, context: RunContext,
    plans: list[tuple[str, list[str]]] | None = None,
) -> list[tuple[dict, CandidateResult]]:
    """Lint bounded source-declared processor tops in one generated RTL set."""
    from copy import deepcopy

    remaining = max(0, context.max_candidates - 1)
    if not remaining or context.stop_reason != "none" or context.remaining() == 0:
        return []
    base = list(config.get("sim_files") or [])
    if not base:
        return []
    if plans is None:
        plans = _source_linked_generated_plans(
            repo_root, base, config.get("top_module", ""), config.get("name", ""), remaining)
    results: list[tuple[dict, CandidateResult]] = []
    for name, selected in plans:
        if len(results) >= remaining or context.stop_reason != "none" or context.remaining() == 0:
            break
        alternative = deepcopy(config)
        alternative.update(top_module=name, files=selected, sim_files=selected, is_simulable=True)
        lint_evidence: list[dict] = []
        normalize_generated_config(alternative, repo_root, invocation_sink=lint_evidence, context=context)
        gate = alternative["discovery"]["validation_gate"]
        invocations = [CandidateInvocationRecord(
            command=item["command"], argv=list(item["argv"]), input_files=list(item["input_files"]),
            source_files=list(item["input_files"]), include_dirs=list(item.get("include_dirs", [])),
            raw_log=item.get("raw_log", ""), exit_code=item.get("exit_code"),
            outcome=item.get("outcome", "failure"), reason=item.get("reason", ""), cwd=item.get("cwd"),
        ) for item in lint_evidence]
        candidate = CandidateResult(
            top_module=name, top_file="", roles=["fallback"], heuristic_rank=len(results) + 2,
            status=alternative["discovery"]["candidate_status"], files=selected,
            include_dirs=list(alternative.get("include_dirs", [])),
            extra_flags=list(alternative.get("extra_flags", [])), parameters={},
            build_context={"generated_from": config.get("top_module", "")},
            compile_command=list(gate["command"]),
            exit_code=invocations[-1].exit_code if invocations else None,
            errors=[] if gate["passed"] else [gate["evidence"]], log_path=None,
            invocations=invocations,
        )
        results.append((alternative, candidate))
    return results


def _recheck_generated_cache_before_publication(config: dict, context: RunContext,
                                                policy: dict | None) -> None:
    """Refuse publication if a verified hit's current source or output changed."""
    if policy is None or context.cache.get("generated_cache_evidence", {}).get("status") != "verified_hit":
        return
    try:
        source_root = Path(policy["source_root"])
        revision = subprocess.run(["git", "-C", str(source_root), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(source_root), "status", "--porcelain"],
                               capture_output=True, text=True, check=True).stdout.strip()
        if revision != policy["repository_revision"] or dirty:
            raise ArtifactRejected("source provenance changed")
        for root, items in ((Path(context.repo_root), policy["source_files"]),
                            (source_root, policy["input_files"])):
            for path, expected in items:
                if digest_preparation_artifact(root, path, max_bytes=16 * 1024 * 1024) != expected:
                    raise ArtifactRejected("selected bytes changed")
    except (ArtifactRejected, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        config["is_simulable"] = False
        config["discovery"]["has_successful_candidate"] = False
        config["discovery"]["candidate_status"] = "failure"
        config["discovery"]["validation_gate"]["passed"] = False
        config["discovery"]["validation_gate"]["evidence"] = "selected bytes changed before publication"
        context.cache["generated_cache_evidence"] = {"status": "bypassed", "reason": "selected bytes changed before publication"}


def missing_config_inputs(repo_root: str, files: list[str], include_dirs: list[str]) -> list[str]:
    """Apply RV-Bench's source and include existence checks before publishing."""
    missing = []
    for file_path in files:
        if not os.path.isfile(os.path.join(repo_root, file_path)):
            missing.append(f"Missing source file: {file_path}")
    for include_dir in include_dirs:
        if not os.path.isdir(os.path.join(repo_root, include_dir)):
            missing.append(f"Missing include directory: {include_dir}")
    return missing

# Top-selection helpers live in processor_discover.sources.top_selection.


def convert_vhdl_to_verilog_with_ghdl(
    vhdl_files: List[str], repo_root: str, output_dir: str = None
) -> tuple[List[str], bool]:
    """
    Convert VHDL files to Verilog using GHDL's synthesis feature.

    Args:
        vhdl_files: List of VHDL file paths (relative to repo_root)
        repo_root: Root directory of the repository
        output_dir: Directory to place generated Verilog files (default: repo_root/vhdl_synth)

    Returns:
        (converted_verilog_files, success)
    """
    if not vhdl_files:
        return [], True

    if output_dir is None:
        output_dir = os.path.join(repo_root, "vhdl_synth")

    os.makedirs(output_dir, exist_ok=True)

    print_yellow(
        f"[VHDL→Verilog] Converting {len(vhdl_files)} VHDL files to Verilog using GHDL..."
    )

    converted_files = []
    failed_files = []

    for vhdl_file in vhdl_files:
        vhdl_path = (
            os.path.join(repo_root, vhdl_file)
            if not os.path.isabs(vhdl_file)
            else vhdl_file
        )

        if not os.path.exists(vhdl_path):
            print_yellow(f"[VHDL→Verilog] Warning: File not found: {vhdl_path}")
            continue

        # Extract entity name from VHDL file
        entity_name = None
        try:
            with open(vhdl_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
                match = re.search(
                    r"^\s*entity\s+(\w+)\s+is", content, re.MULTILINE | re.IGNORECASE
                )
                if match:
                    entity_name = match.group(1)
        except Exception as e:
            print_yellow(f"[VHDL→Verilog] Error reading {vhdl_file}: {e}")
            continue

        if not entity_name:
            print_yellow(
                f"[VHDL→Verilog] Could not find entity name in {vhdl_file}, skipping"
            )
            continue

        output_v_file = os.path.join(output_dir, f"{entity_name}.v")

        # Try GHDL synthesis: ghdl --synth --out=verilog file.vhd -e entity_name > output.v
        # Try with -fsynopsys first (for std_logic_arith, std_logic_unsigned support)
        try:
            cmd = [
                "ghdl",
                "--synth",
                "--out=verilog",
                "-fsynopsys",
                vhdl_path,
                "-e",
                entity_name,
            ]
            print(f"[VHDL→Verilog] Converting {entity_name}: {' '.join(cmd)}")

            result = subprocess.run(
                cmd, cwd=repo_root, capture_output=True, text=True, timeout=30
            )

            if result.returncode == 0 and result.stdout:
                # Write Verilog output to file
                with open(output_v_file, "w") as f:
                    f.write(result.stdout)
                converted_files.append(os.path.relpath(output_v_file, repo_root))
                print_green(
                    f"[VHDL→Verilog] ✓ Converted {entity_name} → {os.path.basename(output_v_file)}"
                )
            else:
                print_yellow(f"[VHDL→Verilog] ✗ Failed to convert {entity_name}")
                if result.stderr:
                    print_yellow(f"  Error: {result.stderr[:200]}")
                failed_files.append(vhdl_file)

        except subprocess.TimeoutExpired:
            print_yellow(f"[VHDL→Verilog] Timeout converting {entity_name}")
            failed_files.append(vhdl_file)
        except FileNotFoundError:
            print_red(
                f"[VHDL→Verilog] GHDL not found! Please install GHDL for mixed-language support"
            )
            return [], False
        except Exception as e:
            print_yellow(f"[VHDL→Verilog] Error converting {entity_name}: {e}")
            failed_files.append(vhdl_file)

    if failed_files:
        print_yellow(
            f"[VHDL→Verilog] Failed to convert {len(failed_files)} files: {failed_files[:3]}"
        )

    success = len(converted_files) > 0
    if success:
        print_green(
            f"[VHDL→Verilog] ✓ Successfully converted {len(converted_files)}/{len(vhdl_files)} files"
        )

    return converted_files, success


def try_incremental_approach(
    repo_root: str,
    repo_name: str,
    top_candidates: list,
    modules: list,
    module_graph: dict,
    language_version: str = "1800-2023",
    verilator_extra_flags: list = None,
    timeout: int = 300,
    top_module_override: str | None = None,
    context: RunContext | None = None,
    config_path: str = "",
) -> tuple:
    """
    Try the incremental bottom-up approach for Verilog/SystemVerilog files.

    Returns: (final_files, final_includes, last_log, selected_top, is_simulable)
    """
    print_green(f"[INCREMENTAL] Trying bottom-up incremental approach for {repo_name}")
    if context is not None and context.top_module_override is not None:
        top_module_override = context.top_module_override

    bender_files = context.cache.get("bender_files", []) if context else []
    if (bender_files and context and context.dependency_target and top_module_override
            and context.selected_projection is None):
        manifest_files = []
        for file_path in bender_files:
            if os.path.isabs(file_path):
                file_path = os.path.relpath(file_path, repo_root)
            manifest_files.append(file_path)
        manifest_includes = set(context.cache.get("bender_includes", []))
        manifest_flags = list(verilator_extra_flags or [])
        manifest_flags.extend(context.cache.get("bender_defines", []))
        cmd = [
            "verilator", "--lint-only", "-Wall", "--no-timing",
            "--relative-includes", "--language", "1800-2023", "--sv",
            "--top-module", top_module_override,
        ]
        cmd.extend(f"-I{path}" for path in sorted(manifest_includes))
        cmd.extend(manifest_flags)
        cmd.extend(manifest_files)
        try:
            result = subprocess.run(
                cmd, cwd=repo_root, capture_output=True, text=True,
                timeout=context.command_timeout(timeout) if context else timeout
            )
            manifest_log = result.stdout + result.stderr
        except subprocess.TimeoutExpired as exc:
            if context is not None:
                context.stop_reason = "run_timeout" if context.remaining() == 0 else "command_timeout"
            manifest_log = (exc.stdout or "") + (exc.stderr or "")
            result = None
        if result is not None and result.returncode == 0:
            print_green(
                f"[INCREMENTAL] ✓ Bender target '{context.dependency_target}' compiled successfully"
            )
            return (
                manifest_files,
                manifest_includes,
                manifest_log + "\n[LANG-EFFECTIVE] 1800-2023 mode=sv",
                top_module_override,
                True,
            )
        print_yellow(
            f"[INCREMENTAL] Bender target compile failed; trying dependency recovery"
        )

    # A source-file override identifies one exact top declaration.  Falling
    # back to another module after that top fails can silently produce a config
    # for an unrelated arithmetic unit in large multi-core repositories.
    if (
        context is not None
        and context.top_file_override is not None
        and top_module_override
    ):
        top_candidates = [top_module_override]
    elif context is not None and context.selected_projection is not None:
        # A selected value belongs to the requested top. A successful fallback
        # without that binding cannot publish the requested build context.
        top_candidates = [entry for entry in top_candidates
                          if (entry[0] if isinstance(entry, tuple) else entry) == top_module_override]

    # A clean compile is not sufficient evidence that a module is a processor.
    # In particular, pipeline registers and functional units are intentionally
    # small and therefore tend to compile after the real CPU top has failed.
    # Trying those candidates produces plausible-looking but unusable configs.
    if top_candidates:
        repo_token = re.sub(r"[^a-z0-9]", "", (repo_name or "").lower())
        repo_stem = re.split(r"[^a-z0-9]+", (repo_name or "").lower())[0]
        max_candidates_limit = context.max_candidates if context else 3

        def _is_plausible_cpu_top(candidate: str, rank: int) -> bool:
            normalized = re.sub(r"[^a-z0-9]", "", candidate.lower())
            core_named = any(
                term in candidate.lower()
                for term in ("cpu", "core", "processor", "risc")
            )
            repo_named = bool(
                repo_token
                and normalized
                and (normalized == repo_token or normalized in repo_token)
            )
            # Some repositories name the CPU wrapper after their project
            # (for example ibex_top in ibex_min). Keep an exact project-top
            # name only while it is among the candidates we can try. An
            # exact suffix avoids admitting board, FPGA, and testbench tops.
            repo_top_named = bool(
                rank <= max_candidates_limit
                and len(repo_stem) >= 4
                and repo_stem not in {"board", "fpga", "test", "testbench", "example"}
                and normalized in {repo_token + "top", repo_stem + "top"}
            )
            # A processor-sized top normally reaches several architectural
            # blocks.  A threshold of five avoids accepting tiny FIFOs, clock
            # gates, branch units, and pipeline registers merely because they
            # instantiate one or two helpers.
            connected = _reachable_size(module_graph, candidate) >= 5
            # A connected integration platform can outrank a CPU top while
            # spending the entire bounded validation run on a test harness.
            # Keep it only when its name also identifies the processor.
            integration_scaffold = bool(re.search(
                r"(?:^|_)(?:integration|platform)(?:_|$)", candidate.lower()
            )) and not (core_named or repo_named)
            return (core_named or repo_named or repo_top_named or connected) and not (
                integration_scaffold
                or
                _is_peripheral_like_name(candidate)
                or _is_functional_unit_name(candidate)
                or _is_micro_stage_name(candidate)
                or _is_interface_module_name(candidate)
            )

        def _is_processor_bus_wrapper(candidate: str) -> bool:
            name = candidate if isinstance(candidate, str) else candidate[0]
            return (name.lower().startswith(("wb_", "axi_", "ahb_"))
                    and context is not None
                    and any(record.get("top_module") == name
                            and record.get("kind") == "cpu_core"
                            for record in context.cache.get("ranking", [])))

        filtered_candidates = [
            candidate
            for rank, candidate in enumerate(top_candidates, 1)
            if (candidate if isinstance(candidate, str) else candidate[0]) == top_module_override
            or (context is not None and (candidate if isinstance(candidate, str) else candidate[0]) == context.cache.get("heuristic_first_top"))
            or _is_processor_bus_wrapper(candidate)
            or (
                not any(check(candidate if isinstance(candidate, str) else candidate[0])
                        for check in (_is_peripheral_like_name, _is_functional_unit_name,
                                      _is_micro_stage_name, _is_interface_module_name))
                and (
                    (context is not None and any(
                        record.get("top_module") == (candidate if isinstance(candidate, str) else candidate[0])
                        and record.get("kind") == "cpu_core"
                        for record in context.cache.get("ranking", [])))
                    or _is_plausible_cpu_top(candidate if isinstance(candidate, str) else candidate[0], rank)
                )
            )
        ]
        dropped = [c[0] if isinstance(c, tuple) else c for c in top_candidates if c not in filtered_candidates]
        if dropped:
            print_yellow(
                "[INCREMENTAL] Skipping non-CPU fallback candidates: "
                + ", ".join(dropped)
            )
        top_candidates = filtered_candidates

        # Once the strongest heuristic has been tried, give a connected
        # *_top declared beside it in the CPU RTL directory a chance before
        # unrelated wrappers consume the remaining candidate/time budget.
        # This uses only source structure and graph evidence, never a
        # reference configuration or a repository-specific module name.
        if (not top_module_override and len(top_candidates) >= 3
                and isinstance(top_candidates[0], tuple)):
            first_dir = os.path.dirname(top_candidates[0][1])
            directory_parts = {part.lower() for part in first_dir.replace("\\", "/").split("/")}
            if {"cpu", "rtl"} <= directory_parts:
                cpu_tops = [c for c in top_candidates[1:]
                            if isinstance(c, tuple)
                            and os.path.dirname(c[1]) == first_dir
                            and c[0].lower().endswith("_top")
                            and _reachable_size(module_graph, c[0]) >= 5]
                if cpu_tops:
                    top_candidates = ([top_candidates[0]] + cpu_tops
                                      + [c for c in top_candidates[1:] if c not in cpu_tops])

    # A repeated top with the same build context is one attempted configuration.
    # Phase 3C: deduplicate by (name, file) pair instead of name only.
    top_candidates = list(dict.fromkeys(top_candidates))
    # Limit the number of attempted candidates, including a requested top.
    max_candidates_limit = context.max_candidates if context else 3
    if len(top_candidates) > max_candidates_limit:
        if context is not None:
            context.stop_reason = "candidate_limit"
            context.untried_candidates.extend(
                ({"top_module": c[0], "top_file": c[1], "reason": "candidate_limit"}
                 if isinstance(c, tuple) else
                 {"top_module": c, "reason": "candidate_limit"})
                for c in top_candidates[max_candidates_limit:]
            )
        print_yellow(
            f"[INCREMENTAL] Limiting to top {max_candidates_limit} candidates (out of {len(top_candidates)})"
        )
        top_candidates = top_candidates[:max_candidates_limit]

    candidate_names = [c[0] if isinstance(c, tuple) else c for c in top_candidates]
    print_green(f"[INCREMENTAL] Candidates to try: {', '.join(candidate_names)}")

    # Build module->file map (name -> ordered list of files).
    # Phase 3C: keep every declaration so duplicate-name tops are attempted
    # as distinct (name, file) pairs rather than collapsed.
    module_to_file: Dict[str, list] = {}
    for mname, mfile in modules or []:
        module_to_file.setdefault(mname, []).append(mfile)
    if context is not None and context.top_file_override is not None:
        requested_file = str(context.top_file_override).replace("\\", "/")
        for mname, paths in list(module_to_file.items()):
            matching = [path for path in paths
                        if (os.path.relpath(path, repo_root) if os.path.isabs(path)
                            else path).replace("\\", "/") == requested_file]
            if matching:
                module_to_file[mname] = matching

    # Try each top candidate with incremental compilation
    # idx is 1-based: position in the candidate list (after override prepend).
    # This position doubles as the heuristic rank.
    has_override = (
        context is not None and context.top_module_override is not None
    )

    # Track the first successful candidate so we can still try remaining
    # heuristic candidates before returning (Blocker 1).
    first_success: tuple | None = None
    _first_success_roles: list[str] | None = None
    # Track independent heuristic rank for non-override candidates (Blocker 2).
    heuristic_rank = int(bool(
        has_override and context.cache.get("heuristic_first_top") == context.top_module_override
    ))

    for idx, _entry in enumerate(top_candidates, 1):
        # Phase 3C: top_candidates are (name, file) pairs; handle legacy strings too.
        if isinstance(_entry, tuple):
            top_module, top_module_file = _entry[0], _entry[1]
        else:
            top_module = _entry
            top_module_file = module_to_file.get(top_module, [""])[0] if top_module in module_to_file else ""
        if context is not None and (context.remaining() == 0 or context.stop_reason in {"command_timeout", "output_limit", "interrupted", "resource_limit"}):
            reason = "run_timeout" if context.remaining() == 0 else context.stop_reason
            context.untried_candidates.extend(
                ({"top_module": c[0], "top_file": c[1], "reason": reason}
                 if isinstance(c, tuple) else {"top_module": c, "reason": reason})
                for c in top_candidates[idx - 1:]
            )
            break
        print_green(
            f"[INCREMENTAL] === Candidate {idx}/{len(top_candidates)}: {top_module} ({top_module_file}) ==="
        )
        if top_module not in module_to_file:
            print_yellow(f"[INCREMENTAL] Skipping {top_module} - no file mapping found")
            # If this was an explicitly requested top, record the failure
            # and save a failed config so it is exported (Blocker 3 residual).
            if has_override and top_module == context.top_module_override and context is not None:
                message = f"Module '{top_module}' not found in module list"
                missing_log = None
                if context.config_path is not None:
                    log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                    os.makedirs(log_dir, exist_ok=True)
                    missing_log = os.path.join(log_dir, f"{top_module}_attempt.log")
                    with open(missing_log, "w", encoding="utf-8") as log_file:
                        log_file.write(message + "\n")
                context.candidates.append(
                    CandidateResult(
                        top_module=top_module,
                        top_file=None,
                        roles=["requested"],
                        heuristic_rank=1,
                        status="failure",
                        files=[],
                        include_dirs=[],
                        extra_flags=list(verilator_extra_flags or []),
                        parameters={},
                        build_context=({"selected_binding": context.selected_projection}
                                       if context.selected_projection is not None else {}),
                        compile_command="",
                        exit_code=None,
                        errors=[message],
                        log_path=missing_log,
                        repo_root=repo_root,
                        invocations=[
                            CandidateInvocationRecord(
                                command="verilator",
                                argv=[],
                                input_files=[],
                                raw_log=message,
                                exit_code=-1,
                                outcome="skipped",
                                reason=message,
                            )
                        ],
                    )
                )
                if context.config_path is None:
                    continue
                output_cfg = create_output_json(
                    repo_name=repo_name,
                    url=context.repository_url or "",
                    filtered_files=[],
                    include_dirs=set(),
                    top_module=top_module,
                    language_version=language_version,
                    is_simulable=False,
                )
                output_cfg["discovery"] = {
                    "schema_version": "2.0",
                    "has_successful_candidate": False,
                    "candidate_status": "failure",
                    "candidate_count": len(context.candidates),
                    "max_candidates": context.max_candidates,
                }
                save_failed_candidate_config(
                    str(context.config_path),
                    output_cfg,
                    repo_name,
                    top_module=top_module,
                    attempt_index=idx,
                )
            continue

        # Make sure it's a relative path
        if os.path.isabs(top_module_file):
            top_module_file = os.path.relpath(top_module_file, repo_root)

        # A relative path may genuinely start with the repository's basename
        # (for example FemtoRV/RTL inside the FemtoRV checkout). Only remove
        # an outer checkout prefix when the original path is not a repo file.
        repo_basename = os.path.basename(repo_root)
        root_path = Path(repo_root).resolve()

        def _repo_file(relative_path: str) -> bool:
            resolved = (root_path / relative_path).resolve()
            return resolved.is_relative_to(root_path) and resolved.is_file()

        if not _repo_file(top_module_file):
            prefixed_file = None
            if top_module_file.startswith(f"{repo_basename}/"):
                prefixed_file = top_module_file[len(repo_basename) + 1 :]
            elif top_module_file.startswith(f"temp/{repo_basename}/"):
                prefixed_file = top_module_file[len("temp/") + len(repo_basename) + 1 :]
            if prefixed_file and _repo_file(prefixed_file):
                top_module_file = prefixed_file

        print_green(f"[INCREMENTAL] Testing top module: {top_module}")
        print_green(f"[INCREMENTAL] Top module file (final): {top_module_file}")
        print_yellow(f"[INCREMENTAL] Repo root: {repo_root}")
        print_yellow(f"[INCREMENTAL] Repo basename: {repo_basename}")

        # Verify the file exists
        full_path = os.path.join(repo_root, top_module_file)
        if not _repo_file(top_module_file):
            print_red(f"[INCREMENTAL] ERROR: File does not exist: {full_path}")
            print_red(f"[INCREMENTAL] Skipping {top_module}")
            if context is not None:
                roles = ["requested"] if top_module == context.top_module_override else ["first_heuristic" if top_module == context.cache.get("heuristic_first_top") else "fallback"]
                message = f"Missing source file: {top_module_file}"
                log_path = None
                if context.config_path is not None:
                    log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                    os.makedirs(log_dir, exist_ok=True)
                    log_path = os.path.join(log_dir, f"missing-source-{idx}.log")
                    with open(log_path, "w", encoding="utf-8") as log_file:
                        log_file.write(message + "\n")
            context.candidates.append(CandidateResult(
                    top_module=top_module, top_file=top_module_file, roles=roles,
                    status="failure", files=[top_module_file], errors=[message], log_path=log_path,
                    build_context=({"selected_binding": context.selected_projection}
                                   if context.selected_projection is not None else {}),
                    repo_root=repo_root,
                    invocations=[
                        CandidateInvocationRecord(
                            command="verilator",
                            argv=[],
                            input_files=[],
                            raw_log=message,
                            exit_code=-1,
                            outcome="skipped",
                            reason=message,
                        )
                    ],
                ))
            continue
        else:
            print_green(f"[INCREMENTAL] ✓ File exists: {full_path}")

        invocations: list = []

        candidate_flags = list(verilator_extra_flags or [
            "-Wno-lint", "-Wno-fatal", "-Wno-style",
            "-Wno-BLKANDNBLK", "-Wno-SYMRSVDWORD",
        ])
        if context and context.selected_projection is not None and top_module == top_module_override:
            candidate_flags.extend(
                f"-G{name}={value}"
                for name, value in context.selected_projection["verilog_params"].items()
            )
        rc, log, final_files, final_includes, _verilator_last_cmd = verilator_incremental(
            repo_root=repo_root,
            top_module=top_module,
            top_module_file=top_module_file,
            module_graph=module_graph,
            language_version=language_version,
            extra_flags=candidate_flags,
            max_iterations=context.maximize_attempts if context is not None else 20,
            timeout=timeout,
            context=context,
            invocations=invocations,
        )

        build_context = {
            "dependency_target": context.dependency_target if context else None,
            "language_version": language_version,
        }
        if context and context.selected_projection is not None:
            build_context["selected_binding"] = context.selected_projection
        if context and (context.cache.get("define_mode") == "strict" or context.cache.get("define_evidence")):
            build_context["define_mode"] = context.cache["define_mode"]
            build_context["define_evidence"] = context.cache["define_evidence"]
        attempt_key = candidate_identity(CandidateResult(
            top_module=top_module, top_file=top_module_file,
            files=list(final_files), include_dirs=list(final_includes),
            extra_flags=candidate_flags, build_context=build_context,
        ))
        _existing_idx = next(
            (i for i, prior in enumerate(context.candidates) if candidate_identity(prior) == attempt_key),
            None,
        ) if context else None

        # Determine the role / provenance for this candidate.
        # Blocker 2 fix: the override candidate is separate from heuristics.
        # Non-override candidates track their own independent rank.
        if has_override and top_module == context.top_module_override:
            role = "requested"
            requested_rank = 1 if context.cache.get("heuristic_first_top") == top_module else 0
        else:
            heuristic_rank += 1
            role = "first_heuristic" if heuristic_rank == 1 else "fallback"
        roles = [role]
        if (context is not None and idx == 1
                and context.cache.get("heuristic_first_top") == top_module
                and "first_heuristic" not in roles):
            roles.append("first_heuristic")

        if rc == 0:
            print_green(f"[INCREMENTAL] ✓ Success with top module: {top_module}")
            success_log_path = None
            if context is not None and context.config_path is not None:
                log_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                os.makedirs(log_dir, exist_ok=True)
                success_log_path = os.path.join(log_dir, f"verilator-attempt-{idx}.log")
                with open(success_log_path, "w", encoding="utf-8") as log_file:
                    log_file.write(log or "")
            # Record the successful candidate. If already seen, merge the role
            # instead of duplicating (Blocker 2).
            if _existing_idx is not None and context is not None:
                context.candidates[_existing_idx].roles = list(dict.fromkeys(context.candidates[_existing_idx].roles + roles))
            else:
                if context is not None:
                    context.candidates.append(
                        CandidateResult(
                            top_module=top_module,
                            top_file=top_module_file,
                            roles=roles,
                            heuristic_rank=requested_rank if role == "requested" else heuristic_rank,
                            status="compilation_success",
                            files=list(final_files),
                            include_dirs=list(final_includes),
                            extra_flags=candidate_flags,
                            parameters={},
                            build_context=build_context,
                            compile_command=_verilator_last_cmd,
                            exit_code=0,
                            errors=[],
                            log_path=success_log_path,
                            repo_root=repo_root,
                            invocations=invocations,
                        )
                    )
                    candidate = context.candidates[-1]
                    for invocation in candidate.invocations:
                        if invocation.outcome != "skipped" and invocation.raw_log:
                            candidate.diagnostics.extend(build_verilator_diagnostics(
                                invocation.raw_log, candidate.candidate_id,
                                invocation.invocation_id, repo_root=repo_root,
                            ))
            # Record the first successful candidate and continue trying
            # remaining heuristic candidates before returning (Blocker 1).
            if first_success is None:
                first_success = (final_files, final_includes, log, top_module, True)
                _first_success_roles = roles
        else:
            # Capture diagnostics from the runner log for the failure report.
            error_lines = []
            if log:
                for line in log.splitlines():
                    stripped = line.strip()
                    if any(
                        kw in stripped.lower()
                        for kw in ("error", "undefined", "fatal", "could not find", "syntax error", "conflict")
                    ):
                        error_lines.append(stripped)
            # If no explicit error lines found, use the last 5 log lines as diagnostics.
            if not error_lines and log:
                error_lines = log.splitlines()[-5:]

            failure_log_path = None
            if context is not None and context.config_path is not None:
                discovery_dir = os.path.join(context.config_path, "discovery", repo_name, "logs")
                os.makedirs(discovery_dir, exist_ok=True)
                safe_top = re.sub(r"[^a-zA-Z0-9_]", "_", top_module or "unknown")
                failure_log_path = os.path.join(
                    discovery_dir, f"{safe_top}_attempt-{idx}.log"
                )
                try:
                    with open(failure_log_path, "w", encoding="utf-8") as lf:
                        lf.write(log or "")
                except Exception:
                    failure_log_path = None

            # Record failure candidate. If already seen, merge the role
            # instead of duplicating (Blocker 2).
            if _existing_idx is not None and context is not None:
                context.candidates[_existing_idx].roles = list(dict.fromkeys(context.candidates[_existing_idx].roles + roles))
            else:
                if context is not None:
                    context.candidates.append(
                        CandidateResult(
                            top_module=top_module,
                            top_file=top_module_file,
                            roles=roles,
                            heuristic_rank=requested_rank if role == "requested" else heuristic_rank,
                            status="inconclusive" if (context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"} or any(i.outcome in {"timeout", "unavailable", "interrupted", "output_limit", "resource_limit"} for i in invocations) or "[TIMEOUT]" in (log or "")) else "failure",
                            files=list(final_files),
                            include_dirs=list(final_includes),
                            extra_flags=candidate_flags,
                            parameters={},
                            build_context=build_context,
                            compile_command=_verilator_last_cmd,
                            exit_code=rc,
                            errors=error_lines,
                            log_path=failure_log_path,
                            repo_root=repo_root,
                            invocations=invocations,
                        )
                    )
                    # Each raw log belongs to one call, including recovery retries.
                    candidate = context.candidates[-1]
                    for invocation in candidate.invocations:
                        if invocation.outcome != "skipped" and invocation.raw_log:
                            candidate.diagnostics.extend(build_verilator_diagnostics(
                                invocation.raw_log, candidate.candidate_id,
                                invocation.invocation_id, repo_root=repo_root,
                            ))
                    if not candidate.invocations and log:
                        candidate.diagnostics = build_verilator_diagnostics(
                            log, candidate.candidate_id, "", repo_root=repo_root,
                        )

            # Save the failed config to candidates/ directory
            if _existing_idx is None and context is not None and context.config_path is not None:
                output_cfg = create_output_json(
                    repo_name=repo_name,
                    url=context.repository_url or "",
                    filtered_files=list(final_files),
                    include_dirs=final_includes,
                    top_module=top_module,
                    language_version=language_version,
                    is_simulable=False,
                )
                output_cfg["discovery"] = {
                    "schema_version": "2.0",
                    "has_successful_candidate": False,
                    "candidate_status": "inconclusive" if "[TIMEOUT]" in (log or "") else "failure",
                    "candidate_count": len(context.candidates),
                    "max_candidates": context.max_candidates,
                }
                save_failed_candidate_config(
                    str(context.config_path),
                    output_cfg,
                    repo_name,
                    top_module=top_module,
                    attempt_index=idx,
                )

            if (
                top_module_override
                and top_module == top_module_override
                and len(top_candidates) > 1
            ):
                print_yellow(
                    f"[INCREMENTAL] Override '{top_module_override}' failed, falling back to heuristic candidates..."
                )
            print_yellow(f"[INCREMENTAL] ✗ Failed with top module: {top_module}")

    # Return the first successful candidate (if any), otherwise the failure result
    if first_success is not None:
        files, includes, _log, top_module, _success = first_success
        # Coordinator claim (b) fix: save standalone config for successful
        # candidates so downstream consumers can inspect role-selected artifacts.
        if context is not None and context.config_path is not None and _first_success_roles is not None:
            output_cfg = create_output_json(
                repo_name=repo_name,
                url=context.repository_url or "",
                filtered_files=list(files),
                include_dirs=includes,
                top_module=top_module,
                language_version=language_version,
                is_simulable=False,
            )
            save_successful_candidate_config(
                str(context.config_path),
                output_cfg,
                repo_name,
                top_module=top_module,
                roles=_first_success_roles,
            )
        return first_success
    return [], set(), "", "", False


def interactive_simulate_and_minimize(
    repo_root: str,
    repo_name: str,
    url: str,
    tb_files: list,
    candidate_files: list,
    include_dirs: set,
    modules: list,
    module_graph: dict,
    module_graph_inverse: dict,
    language_version: str,
    maximize_attempts: int = 6,
    verilator_extra_flags: list | None = None,
    ghdl_extra_flags: list | None = None,
    top_module_override: str | None = None,
    context: RunContext | None = None,
) -> tuple:
    """
    Interactive flow is now delegated to runners. Core only selects candidates and passes to runners.
    """
    if context is not None:
        if context.top_module_override is not None:
            top_module_override = context.top_module_override
        if context.maximize_attempts:
            maximize_attempts = context.maximize_attempts

    if context is not None and context.top_file_override is not None:
        requested_file = str(context.top_file_override).replace("\\", "/")
        requested_root = os.path.dirname(requested_file)
        if requested_root:
            def _in_requested_tree(path: str) -> bool:
                normalized = str(path).replace("\\", "/")
                return normalized.startswith(requested_root + "/") or f"/{requested_root}/" in normalized

            scoped_candidates = [f for f in candidate_files if _in_requested_tree(f)]
            scoped_modules = [(m, f) for m, f in modules if _in_requested_tree(f)]
            if scoped_candidates and scoped_modules:
                candidate_files = scoped_candidates
                tb_files = [f for f in tb_files if _in_requested_tree(f)]
                modules = scoped_modules
                print_yellow(f"[TOP] Scoped dependency discovery to source tree: {requested_root}/")

    # Prefer non-board RTL when it exists, but some repositories keep their
    # entire synthesizable core under fpga/src.  Dropping every such file made
    # those repositories appear to contain no HDL at all.
    non_fpga_candidates = [f for f in candidate_files if not _is_fpga_path(f)]
    if non_fpga_candidates:
        candidate_files = non_fpga_candidates
        tb_files = [f for f in tb_files if not _is_fpga_path(f)]
    elif candidate_files:
        print_yellow("[FILTER] All candidate RTL is under FPGA paths; retaining it")

    # Filter out unit-test verification trees that frequently redefine parameters and test-only scaffolding
    def _is_unittest_path(p: str) -> bool:
        try:
            pl = p.replace("\\", "/").lower()
            return "/verification/unittest/" in pl
        except Exception:
            return False

    before_cf, before_tb = len(candidate_files), len(tb_files)
    candidate_files = [f for f in candidate_files if not _is_unittest_path(f)]
    tb_files = [f for f in tb_files if not _is_unittest_path(f)]
    dropped_cf, dropped_tb = before_cf - len(candidate_files), before_tb - len(tb_files)
    if dropped_cf or dropped_tb:
        print_yellow(
            f"[FILTER] Excluded Verification/UnitTest files -> non-tb:{dropped_cf} tb:{dropped_tb}"
        )
    # Rank candidates using existing heuristics
    preferred_source_roots = _readme_source_roots(repo_root)
    ranking_records = []
    candidates, cpu_core_matches = rank_top_candidates(
        module_graph, module_graph_inverse, repo_name=repo_name, modules=modules,
        ranking_records=ranking_records, preferred_source_roots=preferred_source_roots,
    )
    if context is not None:
        context.cache["ranking"] = ranking_records
        context.cache["ranking_language_version"] = language_version
    if not candidates:
        candidates = [m for m, _ in modules] if modules else []
    if context is not None:
        context.cache["heuristic_first_top"] = candidates[0] if candidates else None

    # Build module->file map (name -> ordered list of files).
    # Phase 3C: keep every declaration so that duplicate-name heuristic tops
    # are attempted as distinct (name, file) pairs rather than collapsed.
    module_to_file: Dict[str, list] = {}
    for mname, mfile in modules or []:
        module_to_file.setdefault(mname, []).append(mfile)
    if context is not None and context.top_file_override is not None:
        requested_file = str(context.top_file_override).replace("\\", "/")
        for mname, paths in list(module_to_file.items()):
            matching = [path for path in paths
                        if (os.path.relpath(path, repo_root) if os.path.isabs(path)
                            else path).replace("\\", "/") == requested_file]
            if matching:
                module_to_file[mname] = matching
                print_yellow(f"[TOP] Using source-file override for {mname}: {requested_file}")

    # Expand name-only candidates into (name, file) pairs, preserving
    # declaration order and deduplicating by pair.
    _pair_candidates: list[tuple[str, str]] = []
    _seen_pairs: set[tuple[str, str]] = set()
    for _name in candidates:
        for _file in sorted(set(module_to_file.get(_name, [])),
                            key=lambda path: _candidate_source_priority(path, repo_name, preferred_source_roots)):
            relative_file = os.path.relpath(_file, repo_root) if os.path.isabs(_file) else _file
            _pair = (_name, relative_file)
            if _pair not in _seen_pairs:
                _seen_pairs.add(_pair)
                _pair_candidates.append(_pair)
    candidates = _pair_candidates

    # Determine primary top candidate and refine if it looks peripheral-like (AXI/memory/fabric)
    primary_top = candidates[0][0] if candidates else None
    if top_module_override:
        if top_module_override in module_to_file:
            print_yellow(
                f"[TOP] Using user-specified top module override: {top_module_override}"
            )
        else:
            print_yellow(
                f"[TOP] Warning: top module override '{top_module_override}' not found in extracted modules; will still attempt to record failure"
            )
        primary_top = top_module_override
        # Always prepend the override so it is tried first and failures are
        # recorded (fix for coordinator discrepancy: unreachable branch).
        # Phase 3C: expand the override name to all its (name, file) pairs
        # and remove matching pairs from the rest of the list.
        override_pairs = [
            (top_module_override, os.path.relpath(fpath, repo_root)
             if os.path.isabs(fpath) else fpath)
            for fpath in module_to_file.get(top_module_override, [])
        ]
        remaining = [
            c for c in candidates if c[0] != top_module_override
        ]
        candidates = (override_pairs or [(top_module_override, "")]) + remaining
    if context is not None and context.selected_projection is not None:
        candidates = [pair for pair in candidates if pair[0] == top_module_override]
    if (
        primary_top
        and not top_module_override
        and (
            _is_peripheral_like_name(primary_top)
            or _is_functional_unit_name(primary_top)
            or _is_micro_stage_name(primary_top)
            or _is_interface_module_name(primary_top)
        )
    ):
        refined = _find_cpu_core_in_soc(primary_top, module_graph, modules)
        if refined and refined != primary_top:
            print_yellow(
                f"[TOP] Refined top from peripheral-like '{primary_top}' to CPU core '{refined}'"
            )
            primary_top = refined
        else:
            # Fallback to first non-peripheral and non-functional candidate if available
            non_periph_cands = [
                c
                for c in candidates
                if not _is_peripheral_like_name(c[0])
                and not _is_functional_unit_name(c[0])
                and not _is_micro_stage_name(c[0])
                and not _is_interface_module_name(c[0])
            ]
            if non_periph_cands:
                print_yellow(
                    f"[TOP] Swapping peripheral-like top '{candidates[0][0]}' to '{non_periph_cands[0][0]}'"
                )
                primary_top = non_periph_cands[0][0]
            else:
                # As a last attempt, strongly prefer modules containing 'core', 'cpu', or repo name tokens
                prefer_terms = ["core", "cpu", "processor", (repo_name or "").lower()]
                strong_cands = [
                    c
                    for c in candidates
                    if any(t and t in c[0].lower() for t in prefer_terms)
                ]
                if strong_cands:
                    print_yellow(
                        f"[TOP] Fallback to strong core-like candidate '{strong_cands[0][0]}'"
                    )
                    primary_top = strong_cands[0][0]

    # Reorder candidates to ensure primary_top is first
    if primary_top and candidates:
        candidates = [
            c for c in candidates if c[0] == primary_top
        ] + [
            c for c in candidates if c[0] != primary_top
        ]

    # Determine file extension of the chosen primary top (first file for that name)
    primary_ext = None
    if primary_top and primary_top in module_to_file:
        try:
            primary_ext = os.path.splitext(module_to_file[primary_top][0])[1].lower()
        except Exception:
            primary_ext = None

    # Split files and candidates by language
    verilog_exts = {".v", ".sv", ".vh", ".svh"}
    vhdl_exts = {".vhd", ".vhdl"}
    verilog_files = [
        f for f in candidate_files if os.path.splitext(f)[1].lower() in verilog_exts
    ]
    vhdl_files = [
        f for f in candidate_files if os.path.splitext(f)[1].lower() in vhdl_exts
    ]
    tb_verilog = [f for f in tb_files if os.path.splitext(f)[1].lower() in verilog_exts]
    tb_vhdl = [f for f in tb_files if os.path.splitext(f)[1].lower() in vhdl_exts]

    verilog_candidates = [
        (name, fpath)
        for name, fpath in candidates
        if os.path.splitext(fpath)[1].lower() in verilog_exts
    ]
    vhdl_candidates = [
        (name, fpath)
        for name, fpath in candidates
        if os.path.splitext(fpath)[1].lower() in vhdl_exts
    ]

    # Filter out peripheral-like candidates if we still have others left; keep primary_top if it's the only option
    cpu_bus_wrappers = {
        record.get("top_module") for record in ranking_records
        if record.get("kind") == "cpu_core"
        and str(record.get("top_module", "")).lower().startswith(("wb_", "axi_", "ahb_"))
    }
    non_periph_verilog = [
        c
        for c in verilog_candidates
        if c[0] in cpu_bus_wrappers or (
            not _is_peripheral_like_name(c[0])
            and not _is_functional_unit_name(c[0])
            and not _is_micro_stage_name(c[0])
            and not _is_interface_module_name(c[0])
        )
    ]
    if non_periph_verilog:
        first_heuristic = context.cache.get("heuristic_first_top") if context else None
        if first_heuristic and any(c[0] == first_heuristic for c in verilog_candidates) \
                and not any(c[0] == first_heuristic for c in non_periph_verilog):
            non_periph_verilog.insert(0, next(c for c in verilog_candidates if c[0] == first_heuristic))
        # Preserve order and keep primary_top first when present
        if any(c[0] == primary_top for c in non_periph_verilog):
            non_periph_verilog = [
                c for c in non_periph_verilog if c[0] == primary_top
            ] + [
                c for c in non_periph_verilog if c[0] != primary_top
            ]
        # Keep user override even if it looks peripheral-like
        if top_module_override and not any(
            c[0] == top_module_override for c in non_periph_verilog
        ):
            verilog_candidates = [
                (top_module_override, os.path.relpath(f, repo_root)
                 if os.path.isabs(f) else f)
                for f in module_to_file.get(top_module_override, [])
            ] + non_periph_verilog
        else:
            verilog_candidates = non_periph_verilog

    non_periph_vhdl = [
        c
        for c in vhdl_candidates
        if not _is_peripheral_like_name(c[0])
        and not _is_functional_unit_name(c[0])
        and not _is_micro_stage_name(c[0])
        and not _is_interface_module_name(c[0])
    ]
    if non_periph_vhdl:
        first_heuristic = context.cache.get("heuristic_first_top") if context else None
        if first_heuristic and any(c[0] == first_heuristic for c in vhdl_candidates) \
                and not any(c[0] == first_heuristic for c in non_periph_vhdl):
            non_periph_vhdl.insert(0, next(c for c in vhdl_candidates if c[0] == first_heuristic))
        if primary_top and any(c[0] == primary_top for c in non_periph_vhdl):
            non_periph_vhdl = [
                c for c in non_periph_vhdl if c[0] == primary_top
            ] + [
                c for c in non_periph_vhdl if c[0] != primary_top
            ]
        # Keep user override even if it looks peripheral-like
        if top_module_override and not any(
            c[0] == top_module_override for c in non_periph_vhdl
        ):
            vhdl_candidates = [
                (top_module_override, os.path.relpath(f, repo_root)
                 if os.path.isabs(f) else f)
                for f in module_to_file.get(top_module_override, [])
            ] + non_periph_vhdl
        else:
            vhdl_candidates = non_periph_vhdl

    if top_module_override and not module_to_file.get(top_module_override):
        # Preserve the requested-unknown failure record and any later
        # heuristic fallback, even though no declaration supplied a pair.
        if verilog_files:
            verilog_candidates.insert(0, (top_module_override, ""))
        elif vhdl_files:
            vhdl_candidates.insert(0, (top_module_override, ""))

    # The graph can expose a cross-language dependency even when there is no
    # manifest. A same-language lint of that top would omit a required entity.
    # Keep unrelated candidates available, but record each mixed pair before
    # asking either single-language frontend to run.
    available_files = {
        os.path.relpath(path, repo_root) if os.path.isabs(path) else path
        for path in candidate_files
    }

    def _mixed_required_files(top_name: str, top_file: str) -> tuple[str, ...]:
        reachable = [top_name]
        seen: set[str] = set()
        required = {top_file}
        while reachable:
            name = reachable.pop()
            if name in seen:
                continue
            seen.add(name)
            if name != top_name:
                required.update(
                    os.path.relpath(path, repo_root) if os.path.isabs(path) else path
                    for path in module_to_file.get(name, ())
                )
            reachable.extend(module_graph.get(name, ()))
        return tuple(
            os.path.relpath(path, repo_root) if os.path.isabs(path) else path
            for path in candidate_files
            if (os.path.relpath(path, repo_root) if os.path.isabs(path) else path)
            in required & available_files
        )

    active_pairs = set(verilog_candidates) | set(vhdl_candidates)
    ranked_pairs = [pair for pair in candidates if pair in active_pairs]
    blocked_pairs: set[tuple[str, str]] = set()
    for rank, (name, top_file) in enumerate(ranked_pairs, 1):
        if not top_file or (name, top_file) in blocked_pairs:
            continue
        required = _mixed_required_files(name, top_file)
        if not required:
            continue
        closure = classify_target_closure(repo_root, name, required)
        if closure.status != "unsupported_mixed_language":
            continue
        blocked_pairs.add((name, top_file))
        evidence = closure.unsupported_mixed
        assert evidence is not None
        if context is not None:
            context.candidates.append(CandidateResult(
                top_module=name, top_file=top_file,
                roles=["requested" if name == top_module_override else
                       "first_heuristic" if rank == 1 else "fallback"],
                heuristic_rank=rank,
                status="failure", files=list(evidence.required_files),
                repo_root=repo_root,
                build_context={
                    "target_language_status": "unsupported_mixed_language",
                    "required_sv_files": list(evidence.required_sv_files),
                    "required_vhd_files": list(evidence.required_vhd_files),
                    "missing_capability": evidence.missing_capability,
                },
                errors=["unsupported_mixed_language: required closure needs "
                        + evidence.missing_capability],
            ))
    if blocked_pairs:
        verilog_candidates = [pair for pair in verilog_candidates if pair not in blocked_pairs]
        vhdl_candidates = [pair for pair in vhdl_candidates if pair not in blocked_pairs]
        if top_module_override and any(pair[0] == top_module_override for pair in blocked_pairs):
            return [], set(), "unsupported_mixed_language", top_module_override, False
        remaining = [pair for pair in ranked_pairs if pair not in blocked_pairs]
        if not remaining:
            return [], set(), "unsupported_mixed_language", primary_top, False
        primary_top = remaining[0][0]
        primary_ext = os.path.splitext(remaining[0][1])[1].lower()

    # In an inferred repository, each ranked top selects its own language
    # family. Other language files remain independent ranking candidates.
    prefer_ghdl = False
    if primary_ext is not None:
        required = vhdl_files if primary_ext in vhdl_exts else verilog_files
        independent = verilog_files if primary_ext in vhdl_exts else vhdl_files
        closure = classify_target_closure(
            repo_root, primary_top, [os.path.relpath(f, repo_root) if os.path.isabs(f) else f
                                     for f in required],
            independent_files=[os.path.relpath(f, repo_root) if os.path.isabs(f) else f
                               for f in independent],
        )
        prefer_ghdl = closure.status == "ready" and closure.closure.language == "vhd"
    else:
        # Fallback: if majority of candidates are VHDL, prefer GHDL
        prefer_ghdl = len(vhdl_candidates) >= len(verilog_candidates)

    if context is not None and context.selected_projection is not None:
        projection = context.selected_projection
        mismatched = (projection["verilog_params"] if prefer_ghdl
                      else projection["vhdl_generics"])
        if mismatched:
            frontend = "GHDL" if prefer_ghdl else "Verilator"
            message = f"selected bindings do not apply to {frontend}: {', '.join(mismatched)}"
            context.candidates.append(CandidateResult(
                top_module=top_module_override, roles=["requested"],
                status="failure", errors=[message], repo_root=repo_root,
                build_context={"selected_binding": projection},
                invocations=[CandidateInvocationRecord(
                    command=frontend.lower(), argv=[], input_files=[], raw_log="",
                    exit_code=None, outcome="skipped", reason=message,
                )],
            ))
            return [], set(), message, top_module_override, False

    excluded_share = set()

    if prefer_ghdl and vhdl_candidates:
        print_green(
            f"[CORE] Selecting GHDL (VHDL) | top={primary_top} vhdl_candidates={len(vhdl_candidates)} files={len(vhdl_files)}"
        )

        print_green(f"[CORE] Trying incremental bottom-up GHDL approach first...")
        ghdl_invocations: list = []
        is_simulable, last_log, final_files, top_module, _ghdl_last_cmd = ghdl_incremental(
            repo_root=repo_root,
            repo_name=repo_name,
            top_candidates=vhdl_candidates,
            modules=modules,
            ghdl_extra_flags=ghdl_extra_flags or ["-frelaxed"],
            timeout=240,
            top_module_override=top_module_override,
            context=context,
            invocations=ghdl_invocations,
        )
        if is_simulable:
            print_green(f"[CORE] ✓ Incremental GHDL approach succeeded!")
            return final_files, set(), last_log, top_module, is_simulable
        else:
            print_yellow(
                f"[CORE] Incremental GHDL approach failed, returning failure..."
            )
            return final_files, set(), last_log, top_module, is_simulable

        if is_simulable:
            return final_files, final_includes, last_log, top_module, is_simulable

    # Try Verilator if preferred path failed or primary is Verilog
    if verilog_candidates:
        print_green(
            f"[CORE] Selecting Verilator (Verilog/SV) | top={primary_top} verilog_candidates={len(verilog_candidates)} files={len(verilog_files)} includes={len(include_dirs)}"
        )

        print_green(f"[CORE] Trying incremental bottom-up approach first...")
        final_files, final_includes, last_log, top_module, is_simulable = (
            try_incremental_approach(
                repo_root=repo_root,
                repo_name=repo_name,
                top_candidates=verilog_candidates,
                modules=modules,
                module_graph=module_graph,
                language_version=language_version,
                verilator_extra_flags=verilator_extra_flags,
                timeout=240,
                top_module_override=top_module_override,
                context=context,
            )
        )
        if is_simulable:
            print_green(f"[CORE] ✓ Incremental approach succeeded!")
            return final_files, final_includes, last_log, top_module, is_simulable
        else:
            print_yellow(f"[CORE] Incremental approach failed, returning failure...")
            return final_files, final_includes, last_log, top_module, is_simulable

        # Return empty result if incremental is disabled
        return [], set(), "", "", False

    # Final fallback: try GHDL if not yet tried or both lists empty
    if vhdl_candidates:
        print_yellow(
            f"[CORE] Fallback to GHDL (VHDL) after Verilator path | candidates={len(vhdl_candidates)}"
        )

        print_green(f"[CORE] Trying fallback incremental GHDL approach...")
        ghdl_invocations: list = []
        is_simulable, last_log, final_files, top_module, _ghdl_last_cmd = ghdl_incremental(
            repo_root=repo_root,
            repo_name=repo_name,
            top_candidates=vhdl_candidates,
            modules=modules,
            ghdl_extra_flags=ghdl_extra_flags or ["-frelaxed"],
            timeout=240,
            top_module_override=top_module_override,
            context=context,
            invocations=ghdl_invocations,
        )
        return final_files, set(), last_log, top_module, is_simulable

    # If we get here, nothing worked; return empty result
    return [], set(), "", "", False


def determine_language_version(
    extension: str, files: list = None, base_path: str = None
) -> str:
    """
    Determines a starting language version based on file extension.
    The actual language will be detected per-file-set during incremental compilation.
    """
    # Return a reasonable default based on extension
    # The incremental compiler will do the actual detection on the selected files
    base_version = {
        ".vhdl": "08",
        ".vhd": "08",
        ".sv": "1800-2017",  # SystemVerilog files default to SV
        ".svh": "1800-2017",
        ".v": "1800-2017",  # .v files default to SV (will be downgraded if needed)
    }.get(extension, "1800-2017")

    return base_version


def _remove_stale_core_output(config_path: str, repo_name: str) -> None:
    """Remove stale canonical output for *repo_name* in *config_path*.

    Only removes regular files or symlinks at the expected paths.  Missing
    paths are silently ignored.  The central ``config.json`` directory
    itself is never removed, nor are sibling entries.  Symlinks are removed
    as symlinks (their targets are not followed).
    """
    stale = os.path.join(config_path, f"{repo_name}.json")
    if os.path.isfile(stale) or os.path.islink(stale):
        try:
            os.remove(stale)
        except OSError as exc:
            print(
                f"[ERROR] Failed to remove stale config: {stale}: {exc}",
                file=sys.stderr,
            )

    central_dir = os.path.join(config_path, "config.json")
    if os.path.isdir(central_dir) and not os.path.islink(central_dir):
        stale_central = os.path.join(central_dir, f"{repo_name}.json")
        if os.path.isfile(stale_central) or os.path.islink(stale_central):
            try:
                os.remove(stale_central)
            except OSError as exc:
                print(
                    f"[ERROR] Failed to remove stale central config: "
                    f"{stale_central}: {exc}",
                    file=sys.stderr,
                )


def _requested_top_file(repo_root: str, requested: Path) -> tuple[str | None, str | None]:
    """Resolve an exact repository file selector without following an escape."""
    root = Path(repo_root).resolve()
    raw = str(requested)
    if not raw or any(ord(char) < 32 for char in raw):
        return None, "invalid --top-file: empty path or control character"
    path = Path(raw)
    if ".." in path.parts:
        return None, "invalid --top-file: path escapes repository"
    resolved = (path if path.is_absolute() else root / path).resolve()
    if not resolved.is_relative_to(root):
        return None, "invalid --top-file: path escapes repository"
    if not resolved.is_file():
        return None, "invalid --top-file: file does not exist"
    return resolved.relative_to(root).as_posix(), None


def _reject_top_selection(
    *, context: RunContext, config_path: str, repo_name: str, url: str,
    repo_root: str, message: str, declarations: list[str],
    preparation_invocations: list[CandidateInvocationRecord] | None = None,
    core_input_path: str | None = None,
) -> None:
    """Preserve distinct declaration evidence without launching an arbitrary top."""
    _remove_stale_core_output(config_path, repo_name)
    files = list(context.cache.get("source_plan", {}).get("effective_files", []))
    reason = ("ambiguous_top" if message.startswith("ambiguous top")
              else "invalid_top_file")
    for declaration in declarations or [None]:
        context.untried_candidates.append({
            "top_module": context.top_module_override or "",
            "top_file": declaration, "reason": reason,
        })
        context.candidates.append(CandidateResult(
            top_module=context.top_module_override,
            top_file=declaration,
            roles=["requested"], status="failure", files=files,
            build_context={
                "dependency_target": context.dependency_target,
                **({"selected_binding": context.selected_projection}
                   if context.selected_projection is not None else {}),
            },
            errors=[message], repo_root=repo_root,
        ))
    report = build_discovery_report(
        repo_name=repo_name, repository_url=url, candidates=context.candidates,
        output_json=None, repo_root=repo_root,
        preparation_invocations=preparation_invocations or [],
        core_input_path=core_input_path,
    )
    report.stop_reason = context.stop_reason
    report.untried_candidates = list(context.untried_candidates)
    _save_report_with_context(
        report, os.path.join(config_path, "discovery", repo_name), repo_name, context,
    )


def _reviewed_sbt_report_provenance(report, request, invocation_evidence):
    """Record verified external legacy input and the executed SBT banner."""
    if request is None:
        return
    report.core_input_digest = request["config_sha256"]
    for item in invocation_evidence:
        if item.get("command") != "sbt":
            continue
        banner = re.search(r"(?m)^\[info\] welcome to sbt (1\.6\.0) \(",
                           item.get("raw_log", ""))
        if banner:
            report.provenance.setdefault("tool_versions", {})["sbt"] = f"sbt {banner.group(1)}"
            break


def generate_processor_config(
    url: str,
    config_path: str,
    plot_graph: bool = False,
    add_to_config: bool = False,
    local_repo: str = None,
    top_module_override: str | None = None,
    context: RunContext | None = None,
    core_name: str | None = None,
    top_file_override: str | None = None,
    dependency_target: str | None = None,
    max_candidates: int = 3,
    run_timeout: float | None = None,
    selected_values: dict | None = None,
    selection_family: str | None = None,
    selection_catalog: dict | None = None,
    define_mode: str = "legacy",
    explicit_defines: List[str] | None = None,
    vhdl_source_contract: dict | None = None,
    legacy_input: dict | None = None,
    reviewed_chisel_sbt: dict | None = None,
    phase7_cache: dict | None = None,
    stage_define_values: dict[str, bool | int] | None = None,
    generator_tools: dict | None = None,
    generator_make_vars: dict[str, str] | None = None,
    bsc_selection: dict | None = None,
) -> dict:
    """
    Main function to generate a processor configuration.

    Args:
        url: Repository URL
        config_path: Path to save configuration
        plot_graph: Whether to plot dependency graphs
        add_to_config: Whether to add to central config
        local_repo: Path to local repository (skips cloning if provided)
        max_candidates: Maximum number of distinct candidates to explore
    """
    if stage_define_values is not None and legacy_input is not None:
        raise ValueError("stage defines cannot be used with legacy_input")
    if legacy_input is not None:
        from processor_discover.core.legacy_input import run_legacy_candidate
        return run_legacy_candidate(url, config_path, local_repo, legacy_input, context,
                                    run_timeout=run_timeout)
    # Resolve caller choices before any clone, preparation, or HDL command.
    if define_mode not in {"legacy", "strict"}:
        raise ValueError("define_mode must be legacy or strict")
    if explicit_defines and define_mode != "strict":
        raise ValueError("explicit defines require strict define mode")
    explicit_define_flags = [parse_define(raw) for raw in (explicit_defines or [])]
    if bsc_selection is not None:
        from processor_discover.generation.bluespec_selection import parse_bsc_selection
        bsc_selection = parse_bsc_selection(bsc_selection)
        if define_mode != "legacy" or explicit_defines or selected_values is not None:
            raise ValueError("BSC selection cannot be combined with other define or binding selections")
    if stage_define_values is not None:
        from processor_discover.search.catalog_parameters import adapt_ledger
        from processor_discover.search.bindings import classify_unbound
        from processor_discover.search.stage_defines import project_stage_defines

        if not selection_family or not top_module_override:
            raise ValueError("stage defines require selection_family and an explicit top_module_override")
        if define_mode != "strict":
            raise ValueError("stage defines require strict define mode")
        catalog = adapt_ledger()
        stage_projection = project_stage_defines(
            family=selection_family, selected_values=stage_define_values,
            catalog_parameters=catalog.parameters,
            binding_rows=classify_unbound(catalog).rows,
        )
        handled = set(stage_projection.handled_names)
        if selected_values is not None and handled.intersection(selected_values):
            raise ValueError("stage defines overlap neutral selected_values")
        if handled.intersection(flag[2:].partition("=")[0] for flag in explicit_define_flags):
            raise ValueError("stage defines overlap explicit_defines")
        explicit_define_flags.extend(parse_define(token) for token in stage_projection.explicit_defines)
    if selected_values is not None:
        try:
            from processor_ci_configuration_contracts import project_selected_values
        except ImportError as exc:
            raise RuntimeError("selected bindings require processor_ci_configuration_contracts on PYTHONPATH") from exc
        if not top_module_override:
            raise ValueError("selected bindings require an explicit top_module_override")
        projection = project_selected_values(
            family=selection_family, selected_values=selected_values,
            catalog=selection_catalog, original_top=top_module_override,
        )
        projection["catalog_sha256"] = hashlib.sha256(
            json.dumps(selection_catalog, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        top_module_override = projection["top_module"]
    else:
        projection = None
    if generator_tools is not None:
        from processor_discover.generation.generator_tools import validate_generator_tools
        generator_tools = validate_generator_tools(generator_tools)
    if generator_make_vars:
        if not isinstance(generator_make_vars, dict) or any(
            not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
            or not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", value)
            for name, value in generator_make_vars.items()
        ):
            raise ValueError("invalid generator Make variable selection")
        pinned_firtool = (generator_tools or {}).get("executables", {}).get("firtool")
        if "FIRTOOL" in generator_make_vars and pinned_firtool and generator_make_vars["FIRTOOL"] != pinned_firtool:
            raise ValueError("generator FIRTOOL selection conflicts with pinned executable")
    if reviewed_chisel_sbt is not None:
        import subprocess
        if not local_repo or not core_name or not isinstance(reviewed_chisel_sbt, dict):
            raise ValueError("reviewed SBT selection requires local_repo, core_name and recipe")
        if reviewed_chisel_sbt.get("profile") not in (None, "rv_bench_rtl_validation"):
            raise ValueError("unsupported reviewed SBT comparison profile")
        if reviewed_chisel_sbt.get("profile") == "rv_bench_rtl_validation" and (
                core_name != "VexRiscv" or
                reviewed_chisel_sbt.get("source_revision") != "2130484fe93c04edc0f17a4991108fdef9db89b3" or
                reviewed_chisel_sbt.get("config_sha256") != "0b93b78d9e513a3dc690a4b1ab4616cf1e240725966b4d42f13a3f72b9c05ce6" or
                reviewed_chisel_sbt.get("recipe_sha256") != "955409e346199dd5ac6e9773f9237f8e34a9b5494ec2f9234427b1d4bc9b7191" or
                reviewed_chisel_sbt.get("main_class") != "vexriscv.demo.VexRiscvCachedWishboneForSim"):
            raise ValueError("unsupported pinned VexRiscv comparison source/config/recipe")
        revision = subprocess.run(["git", "-C", local_repo, "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        if revision != reviewed_chisel_sbt.get("source_revision"):
            raise ValueError("reviewed SBT source revision mismatch")
        tracked_changes = subprocess.run(
            ["git", "-C", local_repo, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, check=True).stdout
        if tracked_changes:
            raise ValueError("reviewed SBT source has tracked changes")
        config_file = Path(reviewed_chisel_sbt.get("config_path", ""))
        if (not config_file.is_file() or
                hashlib.sha256(config_file.read_bytes()).hexdigest() != reviewed_chisel_sbt.get("config_sha256")):
            raise ValueError("reviewed SBT legacy config digest mismatch")
        pinned = json.loads(config_file.read_text())
        if (pinned.get("name") != core_name or pinned.get("repository") != url or
                hashlib.sha256(pinned.get("pre_script", "").encode()).hexdigest() != reviewed_chisel_sbt.get("recipe_sha256") or
                pinned.get("pre_script", "").split('"runMain ')[-1].rstrip('"') != reviewed_chisel_sbt.get("main_class")):
            raise ValueError("reviewed SBT recipe differs from legacy config")
    repo_name = core_name or _extract_repo_name(url)
    if core_name is None:
        existing_config = Path(config_path) / f"{repo_name}.json"
        if existing_config.exists():
            try:
                existing_repository = json.loads(
                    existing_config.read_text(encoding="utf-8")
                ).get("repository", "")
            except (OSError, json.JSONDecodeError):
                existing_repository = ""
            normalized_existing = existing_repository.rstrip("/")
            normalized_url = url.rstrip("/")
            if normalized_existing.endswith(".git"):
                normalized_existing = normalized_existing[:-4]
            if normalized_url.endswith(".git"):
                normalized_url = normalized_url[:-4]
            if existing_repository and normalized_existing != normalized_url:
                owner = re.sub(
                    r"[^a-zA-Z0-9_-]+", "_", extract_repo_owner(url)
                ).strip("_").lower()
                if owner:
                    repo_name = f"{owner}_{repo_name}"
                    print_yellow(
                        f"[NAME] Config name collision; using '{repo_name}'"
                    )
    run_context = context or build_run_context(
        repo_root=Path("."),
        repo_name=repo_name,
        repository_url=url,
        config_path=config_path,
        local_repo=local_repo,
        plot_graph=plot_graph,
        add_to_config=add_to_config,
        top_module_override=top_module_override,
        top_file_override=top_file_override,
        dependency_target=dependency_target,
        max_candidates=max_candidates,
        run_timeout=run_timeout,
    )
    if context is not None:
        run_context.repo_name = repo_name
        if run_timeout is not None:
            run_context.run_timeout = run_timeout
        run_context.repository_url = url
        run_context.config_path = Path(config_path)
        run_context.local_repo = Path(local_repo) if local_repo is not None else None
        run_context.plot_graph = plot_graph
        run_context.add_to_config = add_to_config
        run_context.top_module_override = (
            top_module_override or run_context.top_module_override
        )
        run_context.top_file_override = Path(top_file_override) if top_file_override else run_context.top_file_override
        run_context.dependency_target = dependency_target or run_context.dependency_target
    run_context.selected_projection = projection
    run_context.selection_recipes = []
    run_context.selection_family = selection_family or run_context.selection_family
    run_context.selection_catalog = selection_catalog if selection_catalog is not None else run_context.selection_catalog
    # API-only audited source request. The read-only neutral resolver is called
    # by the GHDL adapter against the actual checkout before any HDL command.
    if vhdl_source_contract is not None:
        if not top_module_override:
            raise ValueError("VHDL source contract requires an explicit top")
        run_context.cache["vhdl_source_contract"] = vhdl_source_contract
    else:
        run_context.cache.pop("vhdl_source_contract", None)

    run_context.report_path = None
    run_context.report_data = None
    run_context.cache.pop("ranking", None)
    run_context.cache.pop("ranking_language_version", None)
    run_context.cache.pop("ambiguous_names", None)
    run_context.cache.pop("manifest_selection", None)
    run_context.cache.pop("bender_defines", None)
    run_context.cache.pop("source_plan", None)
    run_context.cache.pop("vhdl_binding_evidence", None)

    run_context.start_deadline()

    config_path = str(run_context.config_path or config_path)
    local_repo = (
        str(run_context.local_repo)
        if run_context.local_repo is not None
        else local_repo
    )
    plot_graph = run_context.plot_graph
    add_to_config = run_context.add_to_config

    # An explicit local path must be valid even when the selected build cannot
    # execute; otherwise a typo would be reported as an unsupported recipe.
    if local_repo and not os.path.exists(local_repo):
        raise FileNotFoundError(f"Local repository path does not exist: {local_repo}")

    if projection is not None and projection["generator_inputs"]:
        # This one pinned main class fixes the value in its authored Scala
        # source. It accepts no value argument. Reuse the reviewed SBT route
        # only when the selected value describes that exact recipe output.
        pinned_source = (Path(local_repo) / "src/main/scala/vexriscv/demo/"
                         "VexRiscvCachedWishboneForSim.scala") if local_repo else None
        reviewed_selection = (
            reviewed_chisel_sbt is not None
            and reviewed_chisel_sbt.get("profile") == "rv_bench_rtl_validation"
            and selection_family == "vexriscv"
            and top_module_override == "VexRiscv"
            and projection["generator_inputs"] == {"branch_prediction": "STATIC"}
            and projection["bindings"] == {"branch_prediction": {
                "kind": "private_recipe", "recipe": "vexriscv"}}
            and pinned_source is not None and pinned_source.is_file()
            and hashlib.sha256(pinned_source.read_bytes()).hexdigest()
                == "3f1faab1c1988a8a36216f681e91b4993a846f9b70c0cdde44760b3f46c81ff2"
        )
        if not reviewed_selection:
            # A private binding cannot be converted into a CLI option or
            # applied to a different generator. Retain distinct evidence.
            if local_repo and Path(local_repo).is_dir():
                run_context.repo_root = Path(local_repo).resolve()
            message = ("private recipe selection lacks an exact reviewed value-to-recipe "
                       "mapping; required: pinned VexRiscv SBT main class, "
                       "branch_prediction=STATIC and matching authored Scala source")
            run_context.candidates.append(CandidateResult(
                top_module=top_module_override, roles=["requested"],
                status="inconclusive", errors=[message],
                build_context={"dependency_target": run_context.dependency_target,
                               "selected_binding": projection},
                repo_root=str(run_context.repo_root),
                invocations=[CandidateInvocationRecord(
                    command="generator", argv=[], input_files=[], outcome="skipped",
                    reason=message,
                )],
            ))
            _remove_stale_core_output(config_path, repo_name)
            report = build_discovery_report(
                repo_name=repo_name, repository_url=url, candidates=run_context.candidates,
                output_json=None, repo_root=str(run_context.repo_root),
            )
            _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name),
                                      repo_name, run_context)
            return {}

    # Use local repo if provided, otherwise clone.  Supplying -l is an explicit
    # request not to clone, so a typo must be reported rather than silently
    # changing the execution mode and accessing the network.
    if local_repo:
        # Check if local_repo is the actual repo or a parent directory containing it
        if os.path.isdir(os.path.join(local_repo, ".git")):
            # It's the actual repository
            destination_path = os.path.abspath(local_repo)
            print_green(f"[LOG] Using local repository: {destination_path}")
        else:
            # Check if local_repo is a parent directory containing repo_name
            potential_path = os.path.join(local_repo, repo_name)
            if os.path.exists(potential_path) and os.path.isdir(
                os.path.join(potential_path, ".git")
            ):
                destination_path = os.path.abspath(potential_path)
                print_green(
                    f"[LOG] Found repository in parent directory: {destination_path}"
                )
            else:
                # Treat it as the repo path anyway (might be a non-git directory)
                destination_path = os.path.abspath(local_repo)
                print_yellow(
                    f"[LOG] Using provided path (no .git found): {destination_path}"
                )
    else:
        blocked_clone_hook: Dict[str, str] = {}
        destination_path = _clone_and_validate_repo(url, repo_name, blocked_hook=blocked_clone_hook)
        if not destination_path:
            if blocked_clone_hook:
                hook = blocked_clone_hook["script"]
                record = CandidateInvocationRecord(
                    command="config hook", argv=[], input_files=[hook], source_files=[hook],
                    outcome="blocked", reason="unreviewed clone configuration hook blocked before execution",
                    isolation_mode="blocked",
                )
                report = build_discovery_report(
                    repo_name=repo_name, repository_url=url, candidates=[], output_json=None,
                    repo_root=blocked_clone_hook["repo_root"], preparation_invocations=[record],
                )
                report.stop_reason = run_context.stop_reason
                _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context)
            return {}

    run_context.repo_root = Path(destination_path)
    if run_context.top_file_override is not None:
        selected_file, selection_error = _requested_top_file(
            destination_path, run_context.top_file_override,
        )
        if selection_error:
            _reject_top_selection(
                context=run_context, config_path=config_path, repo_name=repo_name,
                url=url, repo_root=destination_path, message=selection_error,
                declarations=[],
            )
            if not local_repo:
                remove_repo(repo_name)
            return {}
        run_context.top_file_override = Path(selected_file)
    manifest_record, manifest_plan, skip_manager, manifest_vhdl_contract = _static_manifest_selection(
        destination_path, run_context.dependency_target)
    if manifest_record is not None:
        run_context.cache["manifest_selection"] = manifest_record
    if manifest_vhdl_contract is not None:
        existing = run_context.cache.get("vhdl_source_contract")
        if existing is not None and existing != manifest_vhdl_contract:
            manifest_record.update(status="unsupported_manifest",
                                   reason="caller VHDL contract conflicts with selected CAPI 2 libraries")
            manifest_plan = None
        else:
            run_context.cache["vhdl_source_contract"] = manifest_vhdl_contract

    # Handle dependency managers (Bender, FuseSoC, etc.)
    # This must be done BEFORE scanning for files since it fetches external dependencies
    preparation_evidence: List[Dict[str, Any]] = []
    deps_fetched = False if skip_manager else _handle_dependency_manager(
        destination_path, repo_name, top_module_override, run_context.dependency_target,
        invocation_evidence=preparation_evidence,
        config_root=config_path, context=run_context,
    )
    # A missing FuseSoC binary does not invalidate a default target whose
    # complete, dependency-free source closure can be read from its CAPI 2
    # manifest. Keep actual setup failures and unsupported metadata blocked.
    static_fusesoc_default = False
    if (run_context.dependency_target is None and not deps_fetched
            and manifest_record is not None
            and manifest_record.get("manager") == "fusesoc"
            and manifest_record.get("status") == "supported"
            and len(preparation_evidence) == 1
            and preparation_evidence[0].get("command") == "fusesoc"
            and preparation_evidence[0].get("outcome") == "unavailable"
            and preparation_evidence[0].get("reason") == "FuseSoC fusesoc executable unavailable"):
        fallback = _static_default_after_missing_fusesoc(destination_path, manifest_record)
        if fallback is not None:
            default_record, default_plan = fallback
            manifest_record, manifest_plan = default_record, default_plan
            run_context.cache["manifest_selection"] = default_record
            static_fusesoc_default = True
    run_context.cache["dependency_manifest"] = deps_fetched
    if deps_fetched:
        print_green(f"[DEPS] Dependencies fetched - rescanning files and includes...")

    # Convert Bender / FuseSoC preparation evidence to report-level records.
    preparation_invocations: List[CandidateInvocationRecord] = []
    for evid in preparation_evidence:
        argv = list(evid.get("argv", []))
        replay_argv: List[str]
        if evid.get("command") == "fusesoc" and len(argv) == 11:
            # Detect the exact FuseSoC setup shape:
            #   [fusesoc, --cores-root, <path>, run, --setup, --no-export,
            #    --work-root, <work>, --target, <target>, <vlnv>]
            if (argv[1] == "--cores-root"
                    and argv[3] == "run"
                    and argv[4] == "--setup"
                    and argv[5] == "--no-export"
                    and argv[6] == "--work-root"
                    and argv[8] == "--target"):
                replay_argv = list(argv)
                replay_argv[0] = "fusesoc"
                replay_argv[2] = "."
                replay_argv[7] = "__WORKDIR__"
            else:
                replay_argv = list(argv)
        else:
            replay_argv = list(argv)
        preparation_invocations.append(
            CandidateInvocationRecord(
                command=evid.get("command", "bender"),
                argv=argv,
                replay_argv=replay_argv,
                input_files=list(evid.get("input_files", [])),
                source_files=list(evid.get("input_files", [])),
                include_dirs=list(evid.get("include_dirs", [])),
                raw_log=evid.get("raw_log", ""),
                exit_code=evid.get("exit_code"),
                outcome=evid.get("outcome", "failure"),
                reason=evid.get("reason", ""),
                cwd=evid.get("cwd"),
                elapsed_seconds=evid.get("elapsed_seconds"),
                artifact_digests=dict(evid.get("artifact_digests", {})),
                artifact_inputs={path: list(evid.get("input_files", [])) for path in evid.get("artifact_digests", {})},
                isolation_mode=evid.get("isolation_mode"),
                output_truncated=evid.get("output_truncated", False),
                output_bytes_seen=evid.get("output_bytes_seen"),
                output_limit_bytes=evid.get("output_limit_bytes"),
            )
        )

    core_input_path = next((e["input_files"][0] for e in preparation_evidence
                            if e.get("command") in {"bender", "fusesoc"} and e.get("input_files")), None)
    if core_input_path is None and manifest_record is not None:
        core_input_path = manifest_record.get("manifest_path")

    # An explicit target is a requirement, never permission to switch to a
    # heuristic or run a manager after static selection failed.
    selection_failed = manifest_record is not None and (
        (run_context.dependency_target is not None and manifest_plan is None)
        or manifest_record["status"] == "unsafe_input"
    )
    if selection_failed:
        _remove_stale_core_output(config_path, repo_name)
        report = build_discovery_report(
            repo_name=repo_name, repository_url=url, candidates=[], output_json=None,
            repo_root=destination_path, preparation_invocations=preparation_invocations,
            core_input_path=core_input_path,
        )
        report.stop_reason = run_context.stop_reason
        _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context)
        if not local_repo:
            remove_repo(repo_name)
        return {}

    # A detected Bender manifest requires a successful isolated preparation.
    # Report the recorded failure without continuing to a usable config.
    if any(e.get("command") == "bender" for e in preparation_evidence) and not deps_fetched:
        report = build_discovery_report(
            repo_name=repo_name, repository_url=url, candidates=[],
            output_json=None, repo_root=destination_path,
            preparation_invocations=preparation_invocations, core_input_path=core_input_path,
        )
        report.stop_reason = run_context.stop_reason
        _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context)
        if not local_repo:
            remove_repo(repo_name)
        return {}

    fusesoc_digest = next((
        evid.get("artifact_digests", {}).get(".fusesoc_flist")
        for evid in preparation_evidence
        if evid.get("command") == "fusesoc" and evid.get("outcome") == "success"
    ), None)
    if manifest_plan is not None:
        files = [str(Path(destination_path) / name) for name in manifest_plan.effective_files]
        extension = next((Path(name).suffix.lower() for name in manifest_plan.effective_files
                          if Path(name).suffix.lower() in {".sv", ".v", ".vhd", ".vhdl"}), "")
        run_context.cache["bender_defines"] = ["+define+" + name for name in manifest_plan.ordered_defines]
    else:
        files, extension = _find_and_log_files(destination_path, fusesoc_digest)
    run_context.repo_root = Path(destination_path)

    # Check if this is a Bluespec project
    if bsc_selection is not None and extension != ".bsv":
        raise ValueError("BSC selection requires a Bluespec source project")
    if extension == ".bsv":
        print_green("[LOG] Processando projeto Bluespec\n")
        recipe_id = "bluespec-reviewed-bsc-v1"
        if bsc_selection is not None:
            recipe_id += ":" + hashlib.sha256(json.dumps(
                bsc_selection, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest()
        invocation_evidence: List[Dict[str, Any]] = []
        launched_recipes = []
        preparation_blocked = False
        lineage = None
        # BSC sees only a disposable writable checkout. Its argv still uses
        # source-relative inputs, so the recorded command can be replayed.
        with tempfile.TemporaryDirectory(prefix="processor-ci-bluespec-") as work:
            stage = Path(work)
            try:
                shutil.copytree(destination_path, stage, dirs_exist_ok=True,
                                symlinks=True, ignore=shutil.ignore_patterns(".git"))
                if bsc_selection is not None:
                    from processor_discover.generation.bluespec_selection import validate_bsc_selection_paths
                    validate_bsc_selection_paths(bsc_selection, stage)
                protected_config = Path(config_path) if Path(config_path).is_dir() else Path(destination_path)

                def _run_bsc(argv, cwd, limit):
                    # No prior retry's RTL may satisfy a later invocation.
                    source_arg = Path(argv[-1])
                    if source_arg.is_absolute() or ".." in source_arg.parts:
                        return SimpleNamespace(returncode=None, stdout="", stderr="unsafe BSC source path",
                                               outcome="blocked", evidence={"reason": "unsafe BSC source path"})
                    old_output = stage / source_arg.parent / (argv[argv.index("-g") + 1] + ".v")
                    if (not old_output.parent.is_dir()
                            or old_output.parent.resolve() != old_output.parent
                            or not old_output.parent.resolve().is_relative_to(stage.resolve())):
                        return SimpleNamespace(returncode=None, stdout="", stderr="unsafe BSC output directory",
                                               outcome="blocked", evidence={"reason": "unsafe BSC output directory"})
                    if old_output.is_file() or old_output.is_symlink():
                        old_output.unlink()
                    if not shutil.which(argv[0]):
                        return SimpleNamespace(returncode=None, stdout="", stderr="bsc unavailable",
                                               outcome="unavailable", evidence={"reason": "bsc unavailable"})
                    try:
                        result = run_preparation_command(
                            argv, repo_root=Path(destination_path), config_root=protected_config,
                            scratch_root=stage, timeout_seconds=limit, output_limit_bytes=1024 * 1024)
                    except ValueError as exc:
                        return SimpleNamespace(returncode=None, stdout="", stderr=str(exc),
                                               outcome="blocked", evidence={"reason": "sandbox root validation failed",
                                                                            "isolation_mode": "blocked"})
                    outcome = result.outcome if result.sandbox_started else "blocked"
                    evidence = {"elapsed_seconds": result.elapsed_seconds,
                                "output_bytes_seen": result.output_bytes_seen,
                                "output_limit_bytes": 1024 * 1024,
                                "output_truncated": outcome == "output_limit",
                                "isolation_mode": "bubblewrap" if result.sandbox_started else "blocked"}
                    launched_recipes.append((list(argv), result.sandbox_started))
                    if outcome == "blocked":
                        evidence["reason"] = "sandbox start blocked or unconfirmed"
                    elif outcome == "resource_limit":
                        evidence["reason"] = "BSC execution stopped by resource bound"
                    if outcome != "success" and result.sandbox_started:
                        _capture_staged_artifacts(stage, Path(destination_path), evidence, (".v", ".sv"))
                    return SimpleNamespace(
                        returncode=result.exit_code if outcome in {"success", "failure"} else None,
                        stdout=result.output.decode("utf-8", "replace"), stderr="",
                        outcome=outcome, evidence=evidence)

                if bsc_selection is not None and bsc_selection["source_parameters"]:
                    from processor_discover.generation.bluespec_selection import (apply_reviewed_source_parameters,
                                                     cache_generation_inputs)
                    changed = apply_reviewed_source_parameters(stage, bsc_selection)
                    if changed:
                        invocation_evidence.append({"command": "source-edit", "argv": list(changed),
                            "input_files": list(changed), "exit_code": 0, "outcome": "success",
                            "reason": "reviewed selected BSV typedefs applied in disposable stage",
                            "raw_log": "", "cwd": str(stage), "isolation_mode": "not_started"})
                    for yaml_name, script_digest, yaml_digest in cache_generation_inputs(bsc_selection):
                        cache_dir = stage / "src_Core/Cache_Config"
                        runner = Path(__file__).resolve().parents[1] / "runners" / "bluespec_cache_runner.py"
                        command = [sys.executable, str(runner),
                                   script_digest, yaml_digest, yaml_name,
                                   f'{bsc_selection["source_parameters"]["KB_per_Cache"]}:'
                                   f'{bsc_selection["source_parameters"]["Ways_per_CSet"]}']
                        result = run_preparation_command(
                            command, repo_root=Path(destination_path), config_root=protected_config,
                            scratch_root=stage, work_dir=cache_dir, timeout_seconds=30,
                            output_limit_bytes=1024 * 1024)
                        invocation_evidence.append({"command": "python", "argv": command,
                            "input_files": [f"src_Core/Cache_Config/{yaml_name}",
                                            "src_Core/Cache_Config/Gen_BSV_Cache_Decls.py"],
                            "exit_code": result.exit_code, "outcome": result.outcome,
                            "reason": "source-owned cache generator" if result.outcome == "success"
                                      else "source-owned cache generator failed",
                            "raw_log": result.output.decode("utf-8", "replace"), "cwd": str(cache_dir),
                            "isolation_mode": "bubblewrap" if result.sandbox_started else "blocked"})
                        if result.outcome != "success" or result.exit_code != 0:
                            raise ArtifactRejected("selected cache generator failed")
                config = process_bluespec_project(str(stage), repo_name,
                    invocation_evidence=invocation_evidence, execution_runner=_run_bsc,
                    bsc_selection=bsc_selection,
                    **({"context": run_context} if run_context.deadline is not None else {}))
                if config and "error" not in config and bsc_selection is not None:
                    config["parameters"] = dict(bsc_selection["source_parameters"])
                if (invocation_evidence and invocation_evidence[-1].get("outcome") == "failure"
                        and not invocation_evidence[-1].get("artifact_digests")):
                    _capture_staged_artifacts(stage, Path(destination_path), invocation_evidence[-1], (".v", ".sv"))
                if config and "error" not in config and invocation_evidence and invocation_evidence[-1].get("outcome") == "success":
                    top = config.get("top_module", "")
                    artifact = top + ".v"
                    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", top):
                        raise ArtifactRejected("unsafe generated module name")
                    expected = Path(config["files"][0])
                    if expected.is_absolute() or ".." in expected.parts or expected.name != artifact:
                        raise ArtifactRejected("unsafe generated output path")
                    closure, emitted = _bluespec_rtl_closure(stage, Path(destination_path), top)
                    if expected.as_posix() not in closure:
                        raise ArtifactRejected("BSC top absent from selected RTL closure")
                    artifacts = {rel: digest_preparation_artifact(stage, rel, max_bytes=16 * 1024 * 1024)
                                 for rel in emitted}
                    invocation_evidence[-1]["artifact_digests"] = artifacts
                    bsv_sources = config.get("source_files") or [
                        Path(name).relative_to(destination_path).as_posix()
                        for name in find_bsv_files(destination_path)
                    ]
                    lineage = _verify_generated_lineage(
                        destination_path, stage, bsv_sources,
                        emitted, invocation_evidence,
                        recipe_id)
                    if not lineage.publishable:
                        raise ArtifactRejected("; ".join(lineage.errors))
                    for rel in emitted:
                        target = Path(destination_path) / rel
                        parent = target.parent
                        if (not parent.is_dir() or parent.is_symlink()
                                or not parent.resolve().is_relative_to(Path(destination_path).resolve())):
                            raise ArtifactRejected("generated output directory escapes checkout")
                        data = (stage / rel).read_bytes()
                        if hashlib.sha256(data).hexdigest() != artifacts[rel]:
                            raise ArtifactRejected("generated RTL changed after lineage verification")
                        with tempfile.NamedTemporaryFile(dir=parent, prefix=".bsc-", delete=False) as output:
                            temporary = Path(output.name)
                            output.write(data)
                            output.flush()
                            os.fsync(output.fileno())
                        try:
                            os.replace(temporary, target)
                        finally:
                            temporary.unlink(missing_ok=True)
                    config["files"] = [config["files"][0] if rel == expected.as_posix() else rel
                                       for rel in closure]
            except (ArtifactRejected, OSError, ValueError) as exc:
                preparation_blocked = True
                if invocation_evidence:
                    invocation_evidence[-1].update(
                        outcome="failure", reason=f"generated RTL rejected: {exc}")
                else:
                    invocation_evidence.append({"command": "bsc", "argv": [], "input_files": [],
                                                "exit_code": None, "outcome": "unavailable",
                                                "reason": f"Bluespec staging blocked: {exc}", "raw_log": ""})
                config = {}
            if lineage is None and invocation_evidence:
                try:
                    authored = [Path(name).relative_to(destination_path).as_posix()
                                for name in find_bsv_files(destination_path)]
                    expected = list(config.get("files") or []) if config else []
                    lineage = _verify_generated_lineage(destination_path, stage, authored,
                                                        expected, invocation_evidence,
                                                        recipe_id)
                except (ValueError, OSError):
                    pass

        authored_sources = [Path(name).relative_to(destination_path).as_posix()
                            for name in find_bsv_files(destination_path)]
        _record_recipe_proposals(run_context, selection_family or repo_name, "bluespec",
                                 authored_sources, invocation_evidence, launched_recipes,
                                 recipe_id)
        preparation_blocked = preparation_blocked or any(
            evid.get("isolation_mode") == "blocked" for evid in invocation_evidence)

        if not config or "error" in config:
            print_yellow(
                "[WARNING] Failed to process Bluespec project or compilation failed"
            )
            if not config or preparation_blocked:
                if not preparation_blocked:
                    _remove_stale_core_output(config_path, repo_name)

                # Build a failed CandidateResult from the no-config result
                candidate_result = CandidateResult(
                    top_module=None,
                    top_file=None,
                    roles=[],
                    heuristic_rank=0,
                    status="inconclusive" if run_context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"} or
                           (invocation_evidence and invocation_evidence[-1].get("outcome") in {"unavailable", "timeout", "output_limit"}) else "failure",
                    files=[],
                    include_dirs=[],
                    extra_flags=[],
                    parameters={},
                    compile_command=[],
                    exit_code=None,
                    errors=["Bluespec generation produced no RTL configuration"],
                    log_path=None,
                    invocations=_build_bluespec_candidate_result(
                        invocation_evidence, "", [], None, [], "failure", "", []).invocations,
                    repo_root=destination_path,
                )

                report = build_discovery_report(
                    repo_name=repo_name,
                    repository_url=url,
                    candidates=[candidate_result],
                    successful_candidate=None,
                    output_json=None,
                    repo_root=destination_path,
                    preparation_invocations=preparation_invocations, core_input_path=core_input_path,
                )
                report.generated_lineage = lineage.to_dict() if lineage else None
                report.stop_reason = run_context.stop_reason
                try:
                    _save_report_with_context(
                        report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context
                    )
                except Exception as exc:
                    print(f"[ERROR] Failed to save discovery report: {exc}", file=sys.stderr)

                if not local_repo:
                    remove_repo(repo_name)
                return {}
            print_yellow(f'[WARNING] Error: {config["error"]}')
            # Still continue with the config, just mark as non-simulable
            config.pop("error", None)

        # Add repository URL
        config["repository"] = url
        normalize_generated_config(config, destination_path, invocation_sink=invocation_evidence,
                                   context=run_context, phase7_cache=phase7_cache)
        _recheck_generated_cache_before_publication(config, run_context, phase7_cache)

        # Save configuration
        print_green("[LOG] Salvando configuração\n")
        if not os.path.exists(config_path):
            os.makedirs(config_path)

        # Build discovery block for Bluespec
        config["discovery"]["max_candidates"] = run_context.max_candidates

        # Save configuration (only if usable)
        print_green("[LOG] Salvando configuração\n")
        if not os.path.exists(config_path):
            os.makedirs(config_path)

        # Coordinator claim (b) fix: standalone config for the successful
        # Bluespec candidate before the main save.
        if config["discovery"]["has_successful_candidate"]:
            save_successful_candidate_config(
                str(config_path), config, repo_name,
                top_module=config.get("top_module"), roles=["first_heuristic"],
            )

        bsc_source_values = bsc_selection["source_parameters"] if bsc_selection else {}
        config_file = save_usable_config(
            config_path, config, repo_name,
            family=selection_family or ("Flute" if bsc_source_values else None),
            selected_values=selected_values if selected_values is not None else (bsc_source_values or None),
            tool_options=_validated_tool_options(select_validated_candidate(run_context.candidates)),
        )
        if config_file is not None and add_to_config and is_usable_config(config):
            central_config_path = os.path.join(config_path, "config.json")
            save_config(central_config_path, json.loads(Path(config_file).read_text()), repo_name)

        if config_file is None:
            _remove_stale_core_output(config_path, repo_name)

        # Log for Bluespec
        discovery_dir = os.path.join(config_path, "discovery", repo_name, "logs")
        os.makedirs(discovery_dir, exist_ok=True)
        log_path = os.path.join(discovery_dir, "bluespec.log")
        try:
            with open(log_path, "w", encoding="utf-8") as log_file:
                log_file.write("Bluespec project processed")
        except Exception:
            pass

        # Discovery report
        try:
            last_invocation = invocation_evidence[-1] if invocation_evidence else None
            # A successful BSC exit is not the final validation result when no
            # generated RTL lint ran (for example, when output files are absent).
            exit_code = last_invocation.get("exit_code") if last_invocation else None
            if last_invocation and last_invocation.get("command", "bsc") == "bsc" and last_invocation.get("outcome") == "success":
                exit_code = None
            discovery = config["discovery"]
            status = discovery["candidate_status"]
            if run_context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"} or (last_invocation and last_invocation.get("outcome") in {"timeout", "unavailable", "resource_limit"}):
                status = "inconclusive"
            errors: List[str] = []
            if not discovery["has_successful_candidate"]:
                errors = [e["reason"] for e in invocation_evidence if e.get("reason") and e.get("outcome") != "success"]
                gate_reason = discovery["validation_gate"].get("evidence")
                if gate_reason and gate_reason not in errors:
                    errors.append(gate_reason)

            candidate_result = _build_bluespec_candidate_result(
                invocation_evidence=invocation_evidence,
                top_module=config.get("top_module", ""),
                files=config.get("sim_files", []),
                exit_code=exit_code,
                errors=errors,
                status=status,
                log_path=log_path,
                extra_flags=config.get("extra_flags", []),
                parameters=config.get("parameters", {}),
            )
            report = build_discovery_report(
                repo_name=repo_name,
                repository_url=url,
                candidates=[candidate_result],
                successful_candidate=candidate_result if config["discovery"]["has_successful_candidate"] else None,
                output_json=config,
                repo_root=destination_path,
                preparation_invocations=preparation_invocations, core_input_path=core_input_path,
            )
            report.generated_lineage = lineage.to_dict() if lineage else None
            report.stop_reason = run_context.stop_reason
            _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context, canonical_config_path=config_file)
        except Exception as exc:
            print(f"[ERROR] Failed to save discovery report: {exc}", file=sys.stderr)

        if not local_repo:
            remove_repo(repo_name)

        print_green("[SUCCESS] Bluespec project configuration generated successfully\n")
        return config

    # Check if this is a Chisel project
    elif extension == ".scala":
        print_green("[LOG] Processando projeto Chisel\n")
        invocation_evidence: List[Dict[str, Any]] = []
        launched_recipes = []
        artifact_error = None
        rejected_config = None
        lineage = None
        stage_candidate_plans: list[tuple[str, list[str]]] = []
        rejected_generated_apps: list[CandidateResult] = []
        last_generator_rejection_end = 0
        with tempfile.TemporaryDirectory(prefix="discover-chisel-") as temporary:
            stage = Path(temporary) / "source"
            shutil.copytree(destination_path, stage, symlinks=True,
                            ignore=shutil.ignore_patterns(".git"))
            protected_config = Path(config_path) if Path(config_path).is_dir() else Path(destination_path)

            def execute_chisel(argv, cwd, timeout):
                selected = generator_tools["executables"] if generator_tools else {}
                if argv[0] in selected:
                    actual_argv = [selected[argv[0]], *argv[1:]]
                    if argv[0] == "sbt":
                        repositories = generator_tools["sbt_repositories"]
                        if repositories is None:
                            raise ValueError("pinned SBT requires offline repository config")
                        actual_argv[1:1] = [f"-Dsbt.repository.config={repositories}",
                                           "-Dsbt.override.build.repos=true"]
                else:
                    actual_argv = list(argv)
                    if generator_tools:
                        return SimpleNamespace(
                            outcome="unavailable", exit_code=None, output=b"",
                            output_bytes_seen=0, elapsed_seconds=0.0,
                            sandbox_started=False, effective_argv=actual_argv,
                        )
                if not shutil.which(actual_argv[0], path="/usr/bin:/bin"):
                    return SimpleNamespace(
                        outcome="unavailable", exit_code=None, output=b"",
                        output_bytes_seen=0, elapsed_seconds=0.0,
                        sandbox_started=False, effective_argv=actual_argv,
                    )
                if generator_tools:
                    (stage / "machine-sbtopts").write_text("")
                def _rtl_snapshot():
                    return {path.relative_to(stage).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns)
                            for suffix in ("*.v", "*.sv") for path in stage.rglob(suffix)
                            if path.is_file() and not path.is_symlink()}
                for location in (Path(cwd), *(Path(cwd) / name for name in
                                                ("rtl", "generated", "build", "verilog", "target"))):
                    if location.is_dir() and not location.is_symlink():
                        for stale in (*location.glob("*.v"), *location.glob("*.sv")):
                            if not stale.is_symlink() and stale.is_file():
                                stale.unlink()
                before_rtl = _rtl_snapshot()
                result = run_preparation_command(
                    actual_argv, repo_root=Path(destination_path), config_root=protected_config,
                    scratch_root=stage, work_dir=Path(cwd),
                    timeout_seconds=max(float(timeout), 0.001), output_limit_bytes=1024 * 1024,
                    bwrap_path="/usr/bin/bwrap" if generator_tools else None,
                    generator_tools=generator_tools)
                launched_recipes.append((list(actual_argv), result.sandbox_started))
                after_rtl = _rtl_snapshot()
                produced = sorted(str(stage / name) for name, stat_pair in after_rtl.items()
                                  if before_rtl.get(name) != stat_pair)
                partial: Dict[str, Any] = {}
                if result.outcome != "success" and result.sandbox_started:
                    _capture_staged_artifacts(stage, Path(destination_path), partial, (".v", ".sv"))
                return SimpleNamespace(
                    outcome=result.outcome, exit_code=result.exit_code, output=result.output,
                    output_bytes_seen=result.output_bytes_seen, elapsed_seconds=result.elapsed_seconds,
                    sandbox_started=result.sandbox_started,
                    effective_argv=actual_argv,
                    generated_paths=produced,
                    artifact_digests=partial.get("artifact_digests", {}),
                )

            makefile = Path(stage) / "Makefile"
            is_make_generator = (any((Path(stage) / name).is_file() for name in ("build.mill", "build.sc"))
                                 and makefile.is_file()
                                 and not (generator_tools and "sbt" in generator_tools["executables"]
                                          and "mill" not in generator_tools["executables"]
                                          and (Path(stage) / "build.sbt").is_file())
                                 and bool(re.search(r"(?m)^verilog\s*:", makefile.read_text(errors="replace"))))
            selected_make_vars = dict(generator_make_vars or {})
            if (is_make_generator and generator_tools and "mill" in generator_tools["executables"]
                    and re.search(r"(?m)^\s*MILL\s*(?:[?:+]?=)", makefile.read_text(errors="replace"))):
                selected_make_vars["MILL"] = generator_tools["executables"]["mill"]
            if (is_make_generator and generator_tools and "firtool" in generator_tools["executables"]
                    and re.search(r"\bFIRTOOL\b", makefile.read_text(errors="replace"))):
                selected_make_vars["FIRTOOL"] = generator_tools["executables"]["firtool"]

            def validate_generated_app(main_class: str, top: str, generated_files: list[str]) -> bool | None:
                """Try an App's emitted tops before accepting its generator output."""
                nonlocal artifact_error, last_generator_rejection_end
                if not generated_files:
                    return False
                try:
                    for name in generated_files:
                        digest_preparation_artifact(stage, name, max_bytes=16 * 1024 * 1024)
                except (ArtifactRejected, OSError, ValueError) as exc:
                    artifact_error = f"unsafe generated input before lint: {exc}"
                    return None
                generator_index = len(invocation_evidence) - 1
                absolute = [str(stage / name) for name in generated_files]
                direct = generated_rtl_closure(absolute, top)
                primary_files = ([Path(name).relative_to(stage).as_posix() for name in direct]
                                 if direct else list(generated_files))
                plans = [(top, primary_files)]
                plans.extend(_source_linked_generated_plans(
                    str(stage), generated_files, top, repo_name,
                    max(0, run_context.max_candidates - 1)))
                first_trial = None
                for candidate_top, selected_files in plans:
                    trial = {"name": repo_name, "folder": Path(destination_path).name,
                             "top_module": candidate_top, "files": list(selected_files),
                             "source_files": [], "is_simulable": True}
                    normalize_generated_config(
                        trial, str(stage), invocation_sink=invocation_evidence,
                        context=run_context,
                        comparison_profile=reviewed_chisel_sbt.get("profile") if reviewed_chisel_sbt else None,
                    )
                    if first_trial is None:
                        first_trial = trial
                    status = trial["discovery"]["candidate_status"]
                    if status == "compilation_success":
                        return True
                    if status != "failure":
                        return None
                if first_trial is not None:
                    gate = first_trial["discovery"]["validation_gate"]
                    records = [CandidateInvocationRecord(
                        command=item.get("command", "sbt"), argv=list(item.get("argv", [])),
                        input_files=list(item.get("input_files", [])),
                        source_files=list(item.get("input_files", [])),
                        include_dirs=list(item.get("include_dirs", [])),
                        raw_log=item.get("raw_log", ""), exit_code=item.get("exit_code"),
                        outcome=item.get("outcome", "failure"), reason=item.get("reason", ""),
                        cwd=item.get("cwd"), artifact_digests=dict(item.get("artifact_digests", {})),
                        isolation_mode=item.get("isolation_mode"),
                    ) for item in invocation_evidence[generator_index:generator_index + 2]]
                    rejected_generated_apps.append(CandidateResult(
                        top_module=top, top_file="", roles=["first_heuristic" if not rejected_generated_apps else "fallback"],
                        heuristic_rank=len(rejected_generated_apps) + 1, status="failure",
                        files=list(first_trial["sim_files"]), include_dirs=[], extra_flags=[], parameters={},
                        build_context={"generator_app": main_class},
                        compile_command=list(gate["command"]),
                        exit_code=records[-1].exit_code if records else None,
                        errors=[gate["evidence"]], log_path=None, invocations=records,
                        repo_root=str(stage),
                    ))
                    save_failed_candidate_config(
                        str(config_path), first_trial, repo_name, top_module=top,
                        attempt_index=len(rejected_generated_apps))
                    last_generator_rejection_end = len(invocation_evidence)
                return False

            config = process_chisel_project(
                str(stage), repo_name, invocation_evidence=invocation_evidence,
                execution_runner=execute_chisel,
                **({"pinned_tools": True} if generator_tools else {}),
                **({"available_build_tools": set(generator_tools["executables"]) & {"sbt", "mill"}}
                   if generator_tools else {}),
                **({"top_module_override": top_module_override} if top_module_override else {}),
                **({"make_vars": selected_make_vars} if selected_make_vars else {}),
                **({"reviewed_sbt_recipe": {key: reviewed_chisel_sbt[key] for key in
                    ("build_sbt_sha256", "build_properties_sha256", "main_class", "provenance")}}
                    if reviewed_chisel_sbt is not None else {}),
                **({"context": run_context} if run_context.deadline is not None else {}),
                **({"generated_validator": validate_generated_app}
                   if generator_tools and top_module_override is None and reviewed_chisel_sbt is None else {}),
            )
            if reviewed_chisel_sbt is not None:
                for entry in invocation_evidence:
                    entry["reason"] += ("; reviewed SBT override: " + reviewed_chisel_sbt["provenance"]
                        + "; source=" + reviewed_chisel_sbt["source_revision"]
                        + "; config_sha256=" + reviewed_chisel_sbt["config_sha256"]
                        + "; recipe_sha256=" + reviewed_chisel_sbt["recipe_sha256"])
            if (invocation_evidence and invocation_evidence[-1].get("outcome") == "failure"
                    and not invocation_evidence[-1].get("artifact_digests")):
                _capture_staged_artifacts(stage, Path(destination_path), invocation_evidence[-1], (".v", ".sv"))
            lineage = None
            if config:
                try:
                    files = list(config.get("files", []))
                    if not files:
                        raise ArtifactRejected("Chisel emitted no RTL")
                    producer = next((item for item in reversed(invocation_evidence)
                                     if item.get("outcome") == "success"
                                     and item.get("command") != "verilator"), None)
                    if producer is None:
                        raise ArtifactRejected("missing successful generator invocation")
                    if top_module_override is None and run_context.remaining() != 0:
                        stage_candidate_plans = _source_linked_generated_plans(
                            str(stage), list(producer.get("all_generated_files") or files),
                            config.get("top_module", ""), repo_name,
                            max(0, run_context.max_candidates - 1))
                    retained_files = list(dict.fromkeys(
                        [*files, *(path for _, closure in stage_candidate_plans for path in closure)]))
                    # The reviewed built-in sbt/mill path supplies the ordered recipe.
                    # Read actual bytes before the disposable stage is removed.
                    checked = []
                    for name in retained_files:
                        relative = Path(name)
                        digest = digest_preparation_artifact(stage, name, max_bytes=16 * 1024 * 1024)
                        checked.append((relative, digest))
                    producer["artifact_digests"] = {p.as_posix(): d for p, d in checked}
                    sources = list(dict.fromkeys(config.get("source_files") or [
                        Path(name).relative_to(destination_path).as_posix()
                        for name in find_scala_files(destination_path)
                    ]))
                    lineage = _verify_generated_lineage(destination_path, stage, sources, retained_files,
                                                        invocation_evidence, "chisel-reviewed-sbt-mill-v1")
                    if not lineage.publishable:
                        raise ArtifactRejected("; ".join(lineage.errors))
                    payloads = []
                    for relative, digest in checked:
                        directory_fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                        try:
                            for component in relative.parts[:-1]:
                                next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                                  dir_fd=directory_fd)
                                os.close(directory_fd)
                                directory_fd = next_fd
                            artifact_fd = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                                  dir_fd=directory_fd)
                            try:
                                if not stat.S_ISREG(os.fstat(artifact_fd).st_mode):
                                    raise ArtifactRejected("generated RTL is not regular")
                                data = bytearray()
                                while len(data) <= 16 * 1024 * 1024:
                                    chunk = os.read(artifact_fd, min(65536, 16 * 1024 * 1024 + 1 - len(data)))
                                    if not chunk:
                                        break
                                    data.extend(chunk)
                                if len(data) > 16 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest:
                                    raise ArtifactRejected("generated RTL changed or exceeded byte cap")
                            finally:
                                os.close(artifact_fd)
                        finally:
                            os.close(directory_fd)
                        target = Path(destination_path) / relative
                        parent = target.parent
                        if not parent.resolve().is_relative_to(Path(destination_path).resolve()):
                            raise ArtifactRejected("RTL destination escapes checkout")
                        if any(part.is_symlink() for part in (parent, *parent.parents)):
                            raise ArtifactRejected("RTL destination parent is a symlink")
                        payloads.append((target, bytes(data), digest))
                    # Every artifact is verified before any checkout write.
                    for target, data, digest in payloads:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
                            staged_output = Path(output.name)
                            output.write(data)
                        try:
                            if hashlib.sha256(staged_output.read_bytes()).hexdigest() != digest:
                                raise ArtifactRejected("RTL changed after validation")
                            os.replace(staged_output, target)
                        finally:
                            staged_output.unlink(missing_ok=True)
                except (ArtifactRejected, OSError, ValueError) as exc:
                    artifact_error = (f"missing generated source: {files[0]}"
                                      if files and not (stage / files[0]).exists()
                                      else str(exc))
                    rejected_config = config
                    rejected_config["is_simulable"] = False
                    config = None
            if lineage is None and invocation_evidence:
                try:
                    authored = [Path(name).relative_to(destination_path).as_posix()
                                for name in find_scala_files(destination_path)]
                    expected = list(rejected_config.get("files", [])) if rejected_config else []
                    lineage = _verify_generated_lineage(destination_path, stage, authored,
                                                        expected, invocation_evidence,
                                                        "chisel-reviewed-sbt-mill-v1")
                except (ValueError, OSError):
                    pass

        authored_sources = [Path(name).relative_to(destination_path).as_posix()
                            for name in find_scala_files(destination_path)]
        if (projection is not None and projection["generator_inputs"]
                and lineage is not None and not lineage.errors):
            # The selected recipe claims only the authored sources that the
            # verified producer lineage actually bound to its RTL output.
            authored_sources = [source.path for source in lineage.authored_sources]
        _record_recipe_proposals(run_context, selection_family or repo_name, "chisel",
                                 authored_sources, invocation_evidence, launched_recipes,
                                 "chisel-reviewed-sbt-mill-v1")
        if not config:
            print_red("[ERROR] Failed to process Chisel project")
            # Isolation or artifact validation failure cannot revoke a prior
            # published config; ordinary generator failures retain the
            # established same-core stale-output invalidation behavior.
            incomplete = {"blocked", "unavailable", "timeout", "output_limit", "resource_limit", "interrupted", "skipped"}
            if (not artifact_error and run_context.stop_reason == "none"
                    and not any(e.get("outcome") in incomplete for e in invocation_evidence)):
                _remove_stale_core_output(config_path, repo_name)

            # Build a failed CandidateResult from invocation evidence
            invocations: List[CandidateInvocationRecord] = []
            for evid in invocation_evidence:
                invocations.append(
                    CandidateInvocationRecord(
                        command=evid.get("command", "sbt"),
                        argv=evid.get("argv", []),
                        input_files=evid.get("input_files", []),
                        source_files=list(evid.get("input_files", [])),
                        include_dirs=list(evid.get("include_dirs", [])),
                        raw_log=evid.get("raw_log", ""),
                        exit_code=evid.get("exit_code"),
                        outcome=evid.get("outcome", "failure"),
                        reason=evid.get("reason", ""),
                        cwd=evid.get("cwd"),
                        artifact_digests=dict(evid.get("artifact_digests", {})),
                        artifact_inputs={path: list(evid.get("input_files", [])) for path in evid.get("artifact_digests", {})},
                        isolation_mode=evid.get("isolation_mode"),
                    )
                )

            # An incomplete attempt leaves the search inconclusive even if a
            # later generator command failed in the ordinary way.
            inconclusive_outcomes = {"timeout", "unavailable", "blocked", "interrupted", "output_limit", "resource_limit"}
            status = (
                "inconclusive"
                if run_context.stop_reason in {"run_timeout", "command_timeout", "output_limit", "interrupted", "resource_limit"} or any(e.get("outcome") in inconclusive_outcomes for e in invocation_evidence)
                else "failure"
            )

            errors: List[str] = [
                e["reason"] for e in invocation_evidence
                if e.get("reason") and e.get("outcome") != "success"
            ]
            if not errors:
                errors = ["Chisel generation produced no RTL configuration"]
            if artifact_error:
                errors = [error for error in errors if error != "Chisel generation produced no RTL configuration"]
                errors.append(artifact_error)

            # Save discovery report before cleanup
            candidate_result = CandidateResult(
                top_module=None,
                top_file=None,
                roles=[],
                heuristic_rank=0,
                status=status,
                files=[],
                include_dirs=[],
                extra_flags=[],
                parameters={},
                build_context={
                    "generator_commands": [list(e.get("argv", [])) for e in invocation_evidence],
                    "generator_inputs": [list(e.get("input_files", [])) for e in invocation_evidence],
                    **({"selected_binding": projection} if projection is not None else {}),
                },
                compile_command=[],
                exit_code=None,
                errors=errors,
                log_path=None,
                invocations=invocations,
                repo_root=destination_path,
            )
            report = build_discovery_report(
                repo_name=repo_name,
                repository_url=url,
                candidates=[candidate_result],
                successful_candidate=None,
                output_json=None,
                repo_root=destination_path,
                preparation_invocations=preparation_invocations, core_input_path=core_input_path,
            )
            try:
                report.generated_lineage = lineage.to_dict() if lineage else None
                report.stop_reason = run_context.stop_reason
                _reviewed_sbt_report_provenance(report, reviewed_chisel_sbt, invocation_evidence)
                if generator_tools:
                    report.provenance["generator_tool_pins"] = dict(generator_tools["pins"])
                    report.provenance["offline_maven_repository"] = generator_tools["maven_repository"]
                    if generator_tools["sbt_repositories"]:
                        report.provenance["sbt_repositories_sha256"] = hashlib.sha256(
                            Path(generator_tools["sbt_repositories"]).read_bytes()).hexdigest()
                _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context)
            except Exception as exc:
                print(f"[ERROR] Failed to save discovery report: {exc}", file=sys.stderr)

            if not local_repo:
                remove_repo(repo_name)
            return rejected_config or {}

        # Add repository URL
        config["repository"] = url
        normalize_generated_config(
            config, destination_path, invocation_sink=invocation_evidence, context=run_context,
            comparison_profile=reviewed_chisel_sbt.get("profile") if reviewed_chisel_sbt else None,
            phase7_cache=phase7_cache,
        )
        _recheck_generated_cache_before_publication(config, run_context, phase7_cache)
        alternative_results = (_generated_scala_alternatives(
            config, destination_path, run_context, plans=stage_candidate_plans)
                               if top_module_override is None else [])
        config["discovery"]["max_candidates"] = run_context.max_candidates

        # Save configuration
        print_green("[LOG] Salvando configuração\n")
        if not os.path.exists(config_path):
            os.makedirs(config_path)

        # Coordinator claim (b) fix: standalone config for the successful
        # Chisel candidate before the main save.
        if config["discovery"]["has_successful_candidate"]:
            save_successful_candidate_config(
                str(config_path), config, repo_name,
                top_module=config.get("top_module"),
                roles=["fallback" if rejected_generated_apps else "first_heuristic"],
            )
        else:
            save_failed_candidate_config(
                str(config_path), config, repo_name,
                top_module=config.get("top_module"), attempt_index=len(rejected_generated_apps) + 1,
            )
        for index, (alternative, candidate) in enumerate(alternative_results, len(rejected_generated_apps) + 2):
            if candidate.status == "compilation_success":
                save_successful_candidate_config(
                    str(config_path), alternative, repo_name,
                    top_module=candidate.top_module, roles=["fallback"],
                )
            else:
                save_failed_candidate_config(
                    str(config_path), alternative, repo_name,
                    top_module=candidate.top_module, attempt_index=index,
                )

        selected_alternative = next(
            ((alternative, candidate) for alternative, candidate in alternative_results
             if candidate.status == "compilation_success"), None,
        ) if not config["discovery"]["has_successful_candidate"] else None
        selected_config = selected_alternative[0] if selected_alternative else config
        config_file = save_usable_config(
            config_path, selected_config, repo_name,
            family=selection_family, selected_values=selected_values,
            tool_options=_validated_tool_options(select_validated_candidate(run_context.candidates)),
        )
        if config_file is not None and add_to_config and is_usable_config(selected_config):
            central_config_path = os.path.join(config_path, "config.json")
            save_config(central_config_path, json.loads(Path(config_file).read_text()), repo_name)

        if config_file is None:
            _remove_stale_core_output(config_path, repo_name)

        # Discovery block for Chisel

        # Log for Chisel
        discovery_dir = os.path.join(config_path, "discovery", repo_name, "logs")
        os.makedirs(discovery_dir, exist_ok=True)
        log_path = os.path.join(discovery_dir, "chisel.log")
        try:
            with open(log_path, "w", encoding="utf-8") as log_file:
                log_file.write("Chisel project processed")
        except Exception:
            pass

        # Discovery report
        try:
            selected_evidence = invocation_evidence[last_generator_rejection_end:]
            verilator_invocations = [
                e for e in selected_evidence if e.get("command") == "verilator"
            ]
            last_verilator = verilator_invocations[-1] if verilator_invocations else None
            exit_code = last_verilator.get("exit_code") if last_verilator else None
            status = config["discovery"]["candidate_status"]
            errors: List[str] = []
            if not config["discovery"]["has_successful_candidate"]:
                errors = [e["reason"] for e in selected_evidence if e.get("reason") and e.get("outcome") != "success"]
                gate_reason = config["discovery"]["validation_gate"].get("evidence")
                if gate_reason and gate_reason not in errors:
                    errors.append(gate_reason)

            invocations: List[CandidateInvocationRecord] = []
            for evid in selected_evidence:
                invocations.append(
                    CandidateInvocationRecord(
                        command=evid.get("command", "verilator"),
                        argv=evid.get("argv", []),
                        input_files=evid.get("input_files", []),
                        source_files=list(evid.get("input_files", [])),
                        include_dirs=list(evid.get("include_dirs", [])),
                        raw_log=evid.get("raw_log", ""),
                        exit_code=evid.get("exit_code"),
                        outcome=evid.get("outcome", "failure"),
                        reason=evid.get("reason", ""),
                        cwd=evid.get("cwd"),
                        artifact_digests=dict(evid.get("artifact_digests", {})),
                        artifact_inputs={path: list(evid.get("input_files", [])) for path in evid.get("artifact_digests", {})},
                        isolation_mode=evid.get("isolation_mode"),
                    )
                )

            candidate_result = CandidateResult(
                top_module=config.get("top_module", ""),
                top_file="",
                roles=["fallback" if rejected_generated_apps else "first_heuristic"],
                heuristic_rank=len(rejected_generated_apps) + 1,
                status=status,
                files=config.get("sim_files", []),
                include_dirs=list(config.get("include_dirs", [])),
                extra_flags=config.get("extra_flags", []),
                parameters={},
                build_context=({"selected_binding": projection} if projection is not None else {}),
                compile_command=list(config["discovery"]["validation_gate"]["command"]),
                exit_code=exit_code,
                errors=errors,
                log_path=log_path,
                invocations=invocations,
            )
            report = build_discovery_report(
                repo_name=repo_name,
                repository_url=url,
                candidates=[*rejected_generated_apps, candidate_result,
                            *(item[1] for item in alternative_results)],
                successful_candidate=(candidate_result if config["discovery"]["has_successful_candidate"]
                                      else selected_alternative[1] if selected_alternative else None),
                output_json=selected_config,
                repo_root=destination_path,
                preparation_invocations=preparation_invocations, core_input_path=core_input_path,
            )
            report.generated_lineage = lineage.to_dict() if lineage else None
            report.stop_reason = run_context.stop_reason
            _reviewed_sbt_report_provenance(report, reviewed_chisel_sbt, invocation_evidence)
            if generator_tools:
                report.provenance["generator_tool_pins"] = dict(generator_tools["pins"])
                report.provenance["offline_maven_repository"] = generator_tools["maven_repository"]
                if generator_tools["sbt_repositories"]:
                    report.provenance["sbt_repositories_sha256"] = hashlib.sha256(
                        Path(generator_tools["sbt_repositories"]).read_bytes()).hexdigest()
            _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context, canonical_config_path=config_file)
        except Exception:
            pass

        # Cleanup
        if not local_repo:
            print_green("[LOG] Removendo o repositório clonado\n")
            remove_repo(repo_name)
        else:
            print_green("[LOG] Mantendo repositório local (não foi clonado)\n")

        return selected_config

    # Plan source order before module extraction, graph building or lint. The
    # accepted manager file lists keep their Phase-2 preparation behavior.
    include_dirs = _find_and_log_include_dirs(destination_path)
    if manifest_plan is not None:
        source_plan = manifest_plan
        include_dirs = set(manifest_plan.ordered_include_dirs)
    elif run_context.cache.get("vhdl_source_contract") is not None:
        # A caller-reviewed VHDL closure is fixed before extraction and HDL
        # execution. The bound GHDL adapter resolves the same neutral input
        # again against the chosen top, including per-file libraries.
        try:
            from processor_ci_configuration_contracts import resolve_core_sources
            selected = resolve_core_sources(
                run_context.cache["vhdl_source_contract"], stage="normal",
                source_root=Path(destination_path),
            )
        except (ImportError, ValueError):
            # Preserve the existing bound adapter's unavailable/invalid
            # candidate evidence; it still cannot run or publish on failure.
            source_plan = None
        else:
            source_plan = order_sources(
                destination_path, selected["rtl_files"],
                trust_manifest_order=True, include_dirs=selected["include_dirs"],
            )
            include_dirs = set(selected["include_dirs"])
    elif files and not deps_fetched:
        relative_files = sorted({os.path.relpath(path, destination_path) if os.path.isabs(path)
                                 else path for path in files})
        source_plan = order_sources(destination_path, relative_files,
                                    include_dirs=sorted(include_dirs))
    else:
        source_plan = None
    if source_plan is not None:
        run_context.cache["source_plan"] = _source_plan_record(source_plan)
        include_dirs = set(source_plan.ordered_include_dirs)
        if run_context.cache.get("vhdl_source_contract") is not None and manifest_plan is None:
            run_context.cache["source_plan"]["source_origin"] = "caller_vhdl_source_contract"
            requested_revision = run_context.cache["vhdl_source_contract"].get("source_revision")
            if requested_revision is not None:
                run_context.cache["source_plan"]["requested_source_revision"] = requested_revision
        if manifest_plan is not None:
            target_language = classify_target_closure(
                destination_path, run_context.dependency_target or "manifest",
                source_plan.effective_files,
            )
            if target_language.status == "unsupported_mixed_language":
                evidence = target_language.unsupported_mixed
                assert evidence is not None
                message = ("unsupported_mixed_language: required closure needs "
                           + evidence.missing_capability)
                run_context.candidates.append(CandidateResult(
                    top_module=run_context.top_module_override,
                    roles=["requested"], status="failure",
                    files=list(evidence.required_files), repo_root=destination_path,
                    build_context={
                        "dependency_target": run_context.dependency_target,
                        "target_language_status": "unsupported_mixed_language",
                        "required_sv_files": list(evidence.required_sv_files),
                        "required_vhd_files": list(evidence.required_vhd_files),
                        "missing_capability": evidence.missing_capability,
                    }, errors=[message],
                ))
                _remove_stale_core_output(config_path, repo_name)
                report = build_discovery_report(
                    repo_name=repo_name, repository_url=url,
                    candidates=run_context.candidates, output_json=None,
                    repo_root=destination_path,
                    preparation_invocations=preparation_invocations,
                    core_input_path=core_input_path,
                )
                _save_report_with_context(
                    report, os.path.join(config_path, "discovery", repo_name),
                    repo_name, run_context,
                )
                if not local_repo:
                    remove_repo(repo_name)
                return {}
        fatal_codes = {"duplicate_path", "path_escape", "missing_source_file", "missing_include",
                       "missing_include_dir", "unreadable_source", "cycle_detected",
                       "ambiguous_package"}
        fatal = [item for item in source_plan.diagnostics if item.code in fatal_codes]
        # Heuristic scanning sees alternatives and unrelated testbench sources
        # before a top has been selected. Their package ambiguity or missing
        # include belongs to the candidate closure, which the HDL runner checks.
        # An authored selection and every other fatal planning error still stop.
        candidate_local_diagnostics = (
            manifest_plan is None
            and run_context.cache.get("vhdl_source_contract") is None
            and len(source_plan.effective_files) > 1
            and fatal
            and all(item.code in {"missing_include", "ambiguous_package"} for item in fatal)
        )
        if fatal and not candidate_local_diagnostics:
            _remove_stale_core_output(config_path, repo_name)
            report = build_discovery_report(
                repo_name=repo_name, repository_url=url, candidates=[], output_json=None,
                repo_root=destination_path, preparation_invocations=preparation_invocations,
                core_input_path=core_input_path,
            )
            report.stop_reason = run_context.stop_reason
            _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context)
            if not local_repo:
                remove_repo(repo_name)
            return {}
        files = [str(Path(destination_path) / path) for path in source_plan.effective_files]

    # Continue with HDL processing (existing code)
    modulename_list, modules = _extract_and_log_modules(files, destination_path)
    if run_context.top_module_override:
        requested = run_context.top_module_override
        root = Path(destination_path).resolve()
        declarations = sorted({
            Path(path).resolve().relative_to(root).as_posix()
            for name, path in modules if name == requested
            and Path(path).resolve().is_relative_to(root)
        })
        selected = (run_context.top_file_override.as_posix()
                    if run_context.top_file_override is not None else None)
        selection_error = None
        if selected is not None and selected not in declarations:
            selection_error = f"--top-file does not declare requested top {requested!r}"
        elif selected is not None and len(declarations) > 1 and manifest_plan is not None:
            selection_error = (
                f"ambiguous top {requested!r}: authored target closure declares "
                "the top in multiple files"
            )
        elif selected is None and len(declarations) > 1:
            selection_error = f"ambiguous top {requested!r}: declared in {', '.join(declarations)}"
        if selection_error:
            _reject_top_selection(
                context=run_context, config_path=config_path, repo_name=repo_name,
                url=url, repo_root=destination_path, message=selection_error,
                declarations=declarations if selected is None else [selected],
                preparation_invocations=preparation_invocations,
                core_input_path=core_input_path,
            )
            if not local_repo:
                remove_repo(repo_name)
            return {}
        if selected is not None and len(declarations) > 1:
            # The exact file selector chooses one declaration from this
            # closure.  Never pass another definition of the same top to HDL.
            excluded = set(declarations) - {selected}
            files = [file for file in files
                     if Path(file).resolve().relative_to(root).as_posix() not in excluded]
            modules = [(name, path) for name, path in modules
                       if not (name == requested and
                               Path(path).resolve().relative_to(root).as_posix() in excluded)]
            if run_context.cache.get("source_plan"):
                run_context.cache["source_plan"]["effective_files"] = [
                    file for file in run_context.cache["source_plan"]["effective_files"]
                    if file not in excluded
                ]
    else:
        # A name-only heuristic may see the same name in multiple files.
        # Phase 3C: keep both visible as distinct (name, file) pairs and
        # attempt each one independently rather than recording early failure.
        by_name: dict[str, set[str]] = {}
        root = Path(destination_path).resolve()
        for name, path in modules:
            source = Path(path).resolve().relative_to(root).as_posix()
            by_name.setdefault(name, set()).add(source)
        duplicate_names = {name for name, paths in by_name.items() if len(paths) > 1}
        if duplicate_names:
            run_context.cache["ambiguous_names"] = duplicate_names
    run_context.module_files = [
        Path(
            os.path.relpath(file_path, destination_path)
            if os.path.isabs(file_path)
            else file_path
        )
        for _, file_path in modules
    ]

    tb_files, non_tb_files = _categorize_files(files, repo_name, destination_path)
    # Exclude FPGA board wrapper trees from consideration to avoid picking board 'top' modules
    orig_tb, orig_non_tb = len(tb_files), len(non_tb_files)
    non_fpga_hdl = [
        f for f in (tb_files + non_tb_files) if not _is_fpga_path(f)
    ]
    if non_fpga_hdl:
        tb_files = [f for f in tb_files if not _is_fpga_path(f)]
        non_tb_files = [f for f in non_tb_files if not _is_fpga_path(f)]
    elif tb_files or non_tb_files:
        # FPGA path classification can also make synthesizable files look like
        # testbench files. Move them back into the candidate RTL set.
        non_tb_files = tb_files + non_tb_files
        tb_files = []
    removed_tb = max(0, orig_tb - len(tb_files))
    removed_non_tb = max(0, orig_non_tb - len(non_tb_files))
    if removed_tb or removed_non_tb:
        print_yellow(
            f"[FILTER] Excluded FPGA paths -> tb:{removed_tb} non-tb:{removed_non_tb}"
        )

    # Also filter modules originating from FPGA folders
    try:
        filtered_modules = []
        for mname, mfile in modules:
            rel = (
                os.path.relpath(mfile, destination_path)
                if os.path.isabs(mfile)
                else mfile
            )
            if not _is_fpga_path(rel):
                filtered_modules.append((mname, mfile))
        if filtered_modules and len(filtered_modules) != len(modules):
            print_yellow(
                f"[FILTER] Excluded {len(modules) - len(filtered_modules)} module entries from FPGA paths"
            )
        if filtered_modules:
            modules = filtered_modules
        # Keep modulename_list consistent for any downstream consumers
        if filtered_modules:
            modulename_list = [
                d for d in modulename_list if not _is_fpga_path(d.get("file", ""))
            ]
    except Exception:
        pass
    fusesoc_files = _read_fusesoc_flist(destination_path, fusesoc_digest)
    if fusesoc_files:
        manifest_include_dirs = {os.path.dirname(path) for path in fusesoc_files}
        include_dirs = sorted(set(include_dirs) | manifest_include_dirs)
        print_yellow(
            f"[DEPS] Added {len(manifest_include_dirs)} FuseSoC source/include directories"
        )
    run_context.include_dirs = [Path(include_dir) for include_dir in include_dirs]

    # If Bender was used, also scan .bender directory for includes and parse flist
    if deps_fetched:
        # Scan .bender/git/checkouts for include directories
        # With --dir option, .bender is created relative to the Bender.yml location
        # So we need to check both root and subdirectories
        bender_checkout_dir = os.path.join(
            destination_path, ".bender", "git", "checkouts"
        )
        if not os.path.exists(bender_checkout_dir):
            # Search for .bender in subdirectories
            for root, dirs, files in os.walk(destination_path):
                if ".bender" in dirs:
                    candidate = os.path.join(root, ".bender", "git", "checkouts")
                    if os.path.exists(candidate):
                        bender_checkout_dir = candidate
                        print_yellow(
                            f"[DEPS] Found Bender checkouts at: {os.path.relpath(bender_checkout_dir, destination_path)}"
                        )
                        break

        if os.path.exists(bender_checkout_dir):
            print_yellow(f"[DEPS] Scanning Bender checkouts for include directories...")
            bender_includes_found = find_include_dirs(bender_checkout_dir)
            if bender_includes_found:
                # Convert to paths relative to repo root
                bender_base = os.path.dirname(
                    os.path.dirname(os.path.dirname(bender_checkout_dir))
                )  # Go up to .bender parent
                for inc_dir in bender_includes_found:
                    # Construct path relative to repo root
                    rel_to_root = os.path.relpath(
                        os.path.join(bender_checkout_dir, inc_dir), destination_path
                    )
                    include_dirs.add(rel_to_root)
                print_green(
                    f"[DEPS] Added {len(bender_includes_found)} include directories from Bender checkouts"
                )

        # Also parse the flist for any additional includes
        bender_files, bender_includes = _parse_bender_flist(destination_path)
        if bender_files:
            run_context.cache["bender_files"] = bender_files
            defines = []
            flist_path = os.path.join(destination_path, ".bender_flist")
            try:
                with open(flist_path, encoding="utf-8") as manifest:
                    defines = list(
                        dict.fromkeys(
                            line.strip()
                            for line in manifest
                            if line.strip().startswith("+define+")
                        )
                    )
            except OSError:
                pass
            run_context.cache["bender_defines"] = defines
        if bender_includes:
            print_yellow(
                f"[DEPS] Adding {len(bender_includes)} include directories from Bender flist"
            )
            include_dirs.update(bender_includes)
        run_context.cache["bender_includes"] = list(bender_includes)
        run_context.include_dirs = [Path(include_dir) for include_dir in include_dirs]

    module_graph, module_graph_inverse = _build_and_log_graphs(
        non_tb_files, modules, destination_path
    )
    # Determine language version from all non-TB files (LLM removed in Phase 1)
    language_version = determine_language_version(
        extension, non_tb_files, destination_path
    )
    run_context.language_version = language_version

    # Processor-specific Verilator flags
    verilator_flags = [
        "-Wno-lint",
        "-Wno-fatal",
        "-Wno-style",
        "-Wno-UNOPTFLAT",
        "-Wno-UNDRIVEN",
        "-Wno-UNUSED",
        "-Wno-TIMESCALEMOD",
        "-Wno-PROTECTED",
        "-Wno-MODDUP",
        "-Wno-REDEFMACRO",
        "-Wno-BLKANDNBLK",
        "-Wno-SYMRSVDWORD",
        "-Wno-STMTDLY",
        "-Wno-SELRANGE",
    ]

    define_evidence = ([define_record(flag, "provisional_legacy_global")
                        for flag in LEGACY_GLOBAL_DEFINES] if define_mode == "legacy" else [])
    if define_mode == "legacy":
        # Preserve the exact historical argv, including flist order and the
        # core-name injection; its source is recorded as provisional.
        if "orv64" in repo_name.lower():
            verilator_flags.append("-DFPGA")
            define_evidence.append(define_record("-DFPGA", "provisional_core_name"))
        if manifest_plan is not None:
            manifest_flags = list(run_context.cache.get("bender_defines", []))
            verilator_flags.extend(manifest_flags)
            verified = {"+define+" + name for name in manifest_plan.ordered_defines}
            define_evidence.extend(define_record(flag, "verified_manifest" if flag in verified
                                                 else "legacy_flist") for flag in manifest_flags)
    else:
        verilator_flags.extend(explicit_define_flags)
        define_evidence.extend(define_record(flag, "explicit") for flag in explicit_define_flags)
        if manifest_plan is not None:
            manifest_flags = ["+define+" + parse_define(name)[2:]
                              for name in manifest_plan.ordered_defines]
            verilator_flags.extend(manifest_flags)
            define_evidence.extend(define_record(flag, "verified_manifest")
                                   for flag in manifest_flags)
    run_context.cache["define_mode"] = define_mode
    # The default legacy context remains byte-for-byte identity compatible.
    run_context.cache["define_evidence"] = (
        define_evidence if define_mode == "strict" or len(define_evidence) > len(LEGACY_GLOBAL_DEFINES)
        else []
    )

    final_files, final_include_dirs, last_log, top_module, is_simulable = (
        interactive_simulate_and_minimize(
            repo_root=destination_path,
            repo_name=repo_name,
            url=url,
            tb_files=tb_files,
            candidate_files=non_tb_files,
            include_dirs=set(include_dirs),
            modules=modules,
            module_graph=module_graph,
            module_graph_inverse=module_graph_inverse,
            language_version=language_version,
            maximize_attempts=6,
            verilator_extra_flags=verilator_flags,
            ghdl_extra_flags=["--std=08", "-frelaxed", "-fsynopsys"],
            context=run_context,
        )
    )

    # Convert absolute include directories to relative paths
    relative_include_dirs = []
    for include_dir in final_include_dirs:
        if os.path.isabs(include_dir):
            try:
                relative_path = os.path.relpath(include_dir, destination_path)
                relative_include_dirs.append(relative_path)
            except ValueError:
                # If we can't make it relative, use the original
                relative_include_dirs.append(include_dir)
        else:
            relative_include_dirs.append(include_dir)
    if manifest_plan is not None:
        declared = [name for name in manifest_plan.ordered_include_dirs
                    if name in relative_include_dirs]
        relative_include_dirs = declared + sorted(
            name for name in relative_include_dirs if name not in declared
        )

    # Choose sim_files that match the selected simulator language
    verilog_exts = {".v", ".sv", ".vh", ".svh"}
    vhdl_exts = {".vhd", ".vhdl"}
    has_verilog = any(
        os.path.splitext(f)[1].lower() in verilog_exts for f in final_files
    )
    has_vhdl = any(os.path.splitext(f)[1].lower() in vhdl_exts for f in final_files)

    if has_verilog and not has_vhdl:
        sim_tb_files = [
            f for f in tb_files if os.path.splitext(f)[1].lower() in verilog_exts
        ]
    elif has_vhdl and not has_verilog:
        sim_tb_files = [
            f for f in tb_files if os.path.splitext(f)[1].lower() in vhdl_exts
        ]
    else:
        # Fallback: keep original testbenches if we can't infer a single language
        sim_tb_files = tb_files

    # Normalize recorded language_version to reflect final selected files and simulator behavior
    # Prefer the runner-emitted effective language if available
    language_version_out = language_version
    try:
        if last_log:
            m = re.search(
                r"\[LANG-EFFECTIVE\]\s+([0-9\-]+)\s+mode=(sv|verilog)", last_log
            )
            if m:
                language_version_out = m.group(1)
                print_green(
                    f"[CONFIG] Using effective language from verilator: {language_version_out}"
                )
            else:
                # Fallback to file-extension based inference only if no effective language found
                if any(
                    os.path.splitext(f)[1].lower() in {".sv", ".svh"}
                    for f in final_files
                ):
                    language_version_out = "1800-2023"
                elif any(os.path.splitext(f)[1].lower() == ".v" for f in final_files):
                    # Don't blindly assume .v = Verilog 2005, check if we detected SV earlier
                    if language_version.startswith("1800"):
                        language_version_out = language_version
                    else:
                        language_version_out = "1364-2005"
                else:
                    language_version_out = language_version  # VHDL or unknown
        else:
            # No log? Infer from selected files
            if any(
                os.path.splitext(f)[1].lower() in {".sv", ".svh"} for f in final_files
            ):
                language_version_out = "1800-2023"
            elif any(os.path.splitext(f)[1].lower() == ".v" for f in final_files):
                language_version_out = "1364-2005"
            else:
                language_version_out = language_version
    except Exception:
        # On any parsing/inference issue, keep previously detected version
        language_version_out = language_version

    output_json = create_output_json(
        repo_name,
        url,
        final_files,
        relative_include_dirs,
        top_module,
        language_version_out,
        is_simulable,
    )

    # Validate all successful attempts before applying requested/heuristic precedence.
    _validation_passed = False
    _validation_level: str | None = None
    _validation_evidence: str | None = None
    _best: CandidateResult | None = None
    if run_context.candidates:
        for _c in run_context.candidates:
            if _c.status == "compilation_success":
                missing_inputs = missing_config_inputs(destination_path, _c.files, _c.include_dirs)
                if missing_inputs:
                    _c.status = "failure"
                    _c.errors.extend(missing_inputs)
        if manifest_plan is not None:
            for candidate in run_context.candidates:
                if candidate.status == "compilation_success":
                    job_files, _ = _selected_hdl_job(candidate)
                    if (job_files != list(manifest_plan.effective_files)
                            or candidate.files != job_files):
                        candidate.status = "failure"
                        candidate.errors.append(
                            "selected target closure differs from successful HDL job")
        _best = select_validated_candidate(run_context.candidates)
        if _best is not None:
            _validation_passed = True
            output_json["top_module"] = _best.top_module
            output_json["sim_files"] = list(_best.files)
            if manifest_plan is not None:
                output_json["source_files"] = list(manifest_record["source_files"])
                actual_includes = next((inv.include_dirs for inv in reversed(_best.invocations)
                                        if inv.include_dirs), None)
                if actual_includes is not None:
                    _best.include_dirs = list(actual_includes)
            output_json["include_dirs"] = list(_best.include_dirs)
            output_json["extra_flags"] = list(_best.extra_flags)
            _validation_level = "compilation_success"
            _validation_evidence = (
                f"lint/compile succeeded for {_best.top_module}"
                + (f" ({len(_best.errors)} error lines in log)" if _best.log_path else "")
            )

    discovery_block = {
        "schema_version": "2.0",
        "has_successful_candidate": _validation_passed,
        "candidate_count": len(run_context.candidates),
        "candidate_status": "compilation_success" if _validation_passed else "failure",
        "max_candidates": run_context.max_candidates,
        "defaults": {"march": "default", "two_memory": "default"},
        "validation_gate": {
            "passed": _validation_passed,
            "level": _validation_level or "none",
            "evidence": _validation_evidence or "no candidates tried",
        },
    }
    if run_context.cache.get("bender_defines"):
        output_json["extra_flags"] = run_context.cache["bender_defines"]
        output_json["pre_script"] = "bender checkout"

    # Build discovery block and candidate result.
    # The incremental functions (try_incremental_approach / ghdl_incremental)
    # already recorded every candidate they tried, so we only create a
    # final CandidateResult here when no candidates were recorded yet
    # (i.e. the old path where interactive_simulate_and_minimize returned
    # without a context or when the caller never passed one).
    if not run_context.candidates and run_context.stop_reason == "none":
        role_labels = ["requested"] if run_context.top_module_override else ["first_heuristic"]
        top_module = top_module or run_context.top_module_override or ""
        output_json["top_module"] = top_module
        # In the fallback path the runner already succeeded/failed — use the
        # runner's is_simulable flag since no candidates exist to re-evaluate.
        missing_inputs = missing_config_inputs(destination_path, final_files, relative_include_dirs)
        fallback_succeeded = bool(is_simulable and not missing_inputs)
        candidate_result = CandidateResult(
            top_module=top_module,
            top_file=str(run_context.top_file_override) if run_context.top_file_override else "",
            roles=role_labels,
            heuristic_rank=1,
            status="compilation_success" if fallback_succeeded else "failure",
            files=list(final_files),
            include_dirs=list(relative_include_dirs),
            extra_flags=list(output_json.get("extra_flags", [])),
            parameters={},
            build_context={
                **({"selected_binding": run_context.selected_projection}
                   if run_context.selected_projection is not None else {}),
                **({"define_mode": run_context.cache["define_mode"],
                    "define_evidence": run_context.cache["define_evidence"]}
                   if define_mode == "strict" or run_context.cache.get("define_evidence") else {}),
            },
            compile_command="verilator --top-module " + top_module if top_module else "",
            exit_code=0 if fallback_succeeded else 1,
            errors=missing_inputs,
            log_path=None,
            repo_root=destination_path,
        )
        run_context.candidates.append(candidate_result)
        # Re-evaluate _validation_passed now that a candidate exists
        if candidate_result.status == "compilation_success":
            _validation_passed = True
            _best = candidate_result
            _validation_level = "compilation_success"
            _validation_evidence = (
                f"lint/compile succeeded for {candidate_result.top_module}"
            )

    # A failed manifest setup cannot certify an otherwise passing HDL candidate.
    if (any(e.get("command") == "fusesoc" for e in preparation_evidence)
            and not deps_fetched and not static_fusesoc_default):
        _validation_passed = False
        _best = None
        _validation_level = "none"
        _validation_evidence = "FuseSoC preparation failed"
    embedded_patch_config = run_context.cache.get("embedded_patch_config")
    if embedded_patch_config is not None:
        expected_top = embedded_patch_config["elaboration"]["top"]
        expected_files = embedded_patch_config["source_sets"]["files"]
        if (_best is None or _best.top_module != expected_top
                or list(_best.files) != expected_files):
            _validation_passed = False
            _best = None
            _validation_level = "none"
            _validation_evidence = "validated candidate differs from embedded patch config top or ordered RTL inputs"
        else:
            # Carry the preparation proof into the canonical neutral document
            # before the report computes its canonical artifact digest.
            output_json["source_revision"] = embedded_patch_config["source_revision"]
            output_json["preparation"] = embedded_patch_config["preparation"]

    discovery_block["has_successful_candidate"] = _validation_passed
    discovery_block["candidate_count"] = len(run_context.candidates)
    discovery_block["candidate_status"] = "compilation_success" if _validation_passed else "failure"
    discovery_block["validation_gate"] = {
        "passed": _validation_passed,
        "level": _validation_level or "none",
        "evidence": _validation_evidence or "no candidate passed validation",
    }

    output_json["discovery"] = discovery_block

    # Blocker 6 residual: the top-level is_simulable must reflect the
    # validation gate (_validation_passed), not the runner's lint-only flag.
    output_json["is_simulable"] = _validation_passed

    # Save configuration (only if usable)
    # When no candidate succeeded, the discovery block marks the config
    # as non-usable.  We also remove any stale output from a previous
    # successful run so that downstream consumers don't read a stale file.
    print_green("[LOG] Salvando configuração\n")
    if not os.path.exists(config_path):
        os.makedirs(config_path)

    config_file = save_usable_config(
        config_path, output_json, repo_name,
        family=selection_family, selected_values=selected_values,
        vhdl=_validated_vhdl_libraries(_best, destination_path),
        tool_options=_validated_tool_options(
            _best, include_invoked_defines=static_fusesoc_default),
    )

    # Coordinator claim (b) fix: save standalone config for successful
    # candidates in the main flow so downstream consumers can inspect
    # role-selected artifacts.
    if _best is not None and _best.status == "compilation_success":
        save_successful_candidate_config(
            str(config_path),
            output_json,
            repo_name,
            top_module=_best.top_module,
            roles=_best.roles,
        )
    if config_file is None:
        print_yellow("[WARN] Config rejected (not usable); skipping main output")
        _remove_stale_core_output(config_path, repo_name)

    if add_to_config and is_usable_config(output_json):
        central_config_path = os.path.join(config_path, "config.json")
        if config_file is not None:
            save_config(central_config_path, json.loads(Path(config_file).read_text()), repo_name)
    # Blocker 7: Do NOT delete the shared central config.json when one core fails.
    # Other cores may be writing to the same central index concurrently.

    # Save runner output log to discovery/ tree
    discovery_dir = os.path.join(config_path, "discovery", repo_name, "logs")
    os.makedirs(discovery_dir, exist_ok=True)
    log_path = os.path.join(discovery_dir, "requesting.log")
    try:
        with open(log_path, "w", encoding="utf-8") as log_file:
            log_file.write(last_log or "")
        print_green(f"[LOG] Log saved to {log_path}")
    except Exception as e:
        print_yellow(f"[WARN] Falha ao salvar o log: {e}")

    # Attach the main log path to the best (first successful) candidate.
    if _best is not None and _best.log_path is None:
        _best.log_path = log_path
    elif run_context.candidates and run_context.candidates[-1].log_path is None:
        run_context.candidates[-1].log_path = log_path

    # Save full discovery report
    try:
        for candidate in run_context.candidates:
            if any(inv.command == "verilator" and inv.argv for inv in candidate.invocations):
                candidate.define_evidence = list(define_evidence)
        export_candidates(config_path, repo_name, url, language_version_out, run_context.candidates)
        report = build_discovery_report(
            repo_name=repo_name,
            repository_url=url,
            candidates=run_context.candidates,
            successful_candidate=_best if _best and _best.status == "compilation_success" else None,
            output_json=output_json,
            repo_root=destination_path,
            preparation_invocations=preparation_invocations, core_input_path=core_input_path,
        )
        report.stop_reason = run_context.stop_reason
        report.untried_candidates = run_context.untried_candidates
        saved_path = _save_report_with_context(report, os.path.join(config_path, "discovery", repo_name), repo_name, run_context, canonical_config_path=config_file)
        print_green(f"[LOG] Discovery report saved to {saved_path}")
    except Exception as e:
        print_yellow(f"[WARN] Could not save discovery report: {e}")

    # Cleanup - only remove if we cloned it (not using local repo)
    if not local_repo:
        print_green("[LOG] Removendo o repositório clonado\n")
        remove_repo(repo_name)
        print_green("[LOG] Repositório removido com sucesso\n")
    else:
        print_green("[LOG] Mantendo repositório local (não foi clonado)\n")

    # Plot graph if requested
    if plot_graph:
        print_green("[LOG] Plotando os grafos\n")
        try:
            import matplotlib

            matplotlib.use("Agg")
            plot_processor_graph(module_graph, module_graph_inverse)
            print_green("[LOG] Grafos plotados com sucesso\n")
        except ImportError as e:
            print_yellow(f"[WARN] Could not plot graphs: {e}\n")
        except Exception as e:
            print_yellow(f"[WARN] Error plotting graphs: {e}\n")

    return output_json


# ---------------------------------------------------------------------------
# Pipeline helpers — migrated from core/pipeline.py (Phase 1)
# ---------------------------------------------------------------------------


def _extract_repo_name(url: str) -> str:
    """Extracts the repository name from the given URL."""
    return url.split("/")[-1].replace(".git", "")


def _extract_repo_owner(url: str) -> str:
    """Extract the repository owner from a conventional Git URL."""
    normalized = url.rstrip("/")
    if normalized.endswith(".git"):
        normalized = normalized[:-4]
    parts = normalized.replace(":", "/").split("/")
    return parts[-2] if len(parts) >= 2 else ""


def _detect_and_run_config_script(repo_path: str, repo_name: str) -> bool:
    """
    Detect repository configuration scripts.  An unreviewed script cannot run
    during clone preparation: it may write outside the checkout or fetch inputs.
    """
    # Pattern 1: configs directory with scripts
    config_dir = os.path.join(repo_path, "configs")
    if os.path.isdir(config_dir):
        config_files = []
        for f in os.listdir(config_dir):
            full_path = os.path.join(config_dir, f)
            if f.endswith((".config", ".py")) or (
                os.access(full_path, os.X_OK) and not f.startswith(".")
            ):
                config_files.append(f)

        if config_files:
            print_yellow("[CONFIG] Repository configuration script blocked during clone preparation")
            return False

    return False


def _clone_and_validate_repo(url: str, repo_name: str, blocked_hook: Dict[str, str] | None = None) -> str:
    """Clones the repository and validates the operation."""
    from processor_discover.sources.file_manager import clone_repo

    destination_path = clone_repo(url, repo_name)
    if not destination_path:
        print_red("[ERROR] Não foi possível clonar o repositório.")
    else:
        print_green("[LOG] Repositório clonado com sucesso\n")
        abs_path = os.path.abspath(destination_path)
        # A checkout requiring a configuration script cannot be scanned as if
        # preparation succeeded.  In particular, do not run it on the host.
        config_dir = os.path.join(abs_path, "configs")
        hooks = sorted(
            f for f in os.listdir(config_dir)
            if f.endswith((".config", ".py")) or
            (os.access(os.path.join(config_dir, f), os.X_OK) and not f.startswith("."))
        ) if os.path.isdir(config_dir) else []
        if hooks:
            if blocked_hook is not None:
                blocked_hook.update(repo_root=abs_path, script=f"configs/{hooks[0]}")
            _detect_and_run_config_script(abs_path, repo_name)
            return ""

    return destination_path


def _read_fusesoc_flist(destination_path: str, expected_digest: str | None) -> list[str]:
    """Read only the bounded, regular manifest published by this preparation."""
    if not expected_digest:
        return []
    try:
        root_fd = os.open(destination_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(".fusesoc_flist", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                    return []
                data = os.read(fd, 1024 * 1024 + 1)
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)
        if hashlib.sha256(data).hexdigest() != expected_digest:
            return []
        return [line for line in data.decode("utf-8").splitlines() if line]
    except (OSError, UnicodeError):
        return []


def _prepare_fusesoc_target(destination_path: str) -> bool:
    """Discard an old regular manifest without following an existing target."""
    root_fd = os.open(destination_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            info = os.stat(".fusesoc_flist", dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        if not stat.S_ISREG(info.st_mode):
            return False
        os.unlink(".fusesoc_flist", dir_fd=root_fd)
        return True
    finally:
        os.close(root_fd)


def _publish_fusesoc_flist(destination_path: str, content: bytes) -> None:
    """Publish through a private inode and a directory anchored replacement."""
    root_fd = os.open(destination_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp_name = None
    try:
        for _ in range(8):
            temp_name = f".fusesoc_flist.{os.urandom(12).hex()}.tmp"
            try:
                fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=root_fd)
                break
            except FileExistsError:
                continue
        else:
            raise OSError("could not allocate FuseSoC manifest temporary file")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, ".fusesoc_flist", src_dir_fd=root_fd, dst_dir_fd=root_fd)
            temp_name = None
        finally:
            if temp_name is not None:
                os.unlink(temp_name, dir_fd=root_fd)
    finally:
        os.close(root_fd)


def _find_and_log_files(destination_path: str, fusesoc_digest: str | None = None) -> tuple:
    """Finds files with specific extensions in the repository and logs the result."""
    print_green(
        "[LOG] Procurando arquivos com extensão .v, .sv, .vhdl, .vhd, .scala ou .bsv\n"
    )

    files = _read_fusesoc_flist(destination_path, fusesoc_digest)
    if files:
        extension = ".sv" if any(path.endswith((".sv", ".svh")) for path in files) else ".v"
        print_green(f"[DEPS] Using {len(files)} files from FuseSoC manifest")
        return files, extension

    bsv_files = find_bsv_files(destination_path)
    if bsv_files:
        print_green(
            f"[LOG] Encontrados {len(bsv_files)} arquivos Bluespec - projeto BSV detectado\n"
        )
        return bsv_files, ".bsv"

    scala_files = find_scala_files(destination_path)
    if scala_files:
        print_green(
            f"[LOG] Encontrados {len(scala_files)} arquivos Scala - projeto Chisel detectado\n"
        )
        return scala_files, ".scala"

    from processor_discover.sources.file_manager import find_files_with_extension, should_exclude_file

    files, extension = find_files_with_extension(
        destination_path, ["v", "sv", "vhdl", "vhd"]
    )
    if not files:
        unfiltered_files, extension = find_files_with_extension(
            destination_path, ["v", "sv", "vhdl", "vhd"], exclude_filtered=False
        )
        # Some projects keep their only synthesizable RTL at src/fpga rather
        # than fpga/src. Recover either layout only when the ordinary scan is
        # empty, while retaining all other verification/filelist exclusions.
        files = [
            path for path in unfiltered_files
            if "fpga" in Path(path).relative_to(destination_path).parts[:-1]
            and not should_exclude_file(path, destination_path, exclude_fpga=False)
        ]
        if files:
            print_yellow(
                f"[FILTER] Found {len(files)} synthesizable files under FPGA paths"
            )
    return files, extension


def _extract_and_log_modules(files: list, destination_path: str) -> tuple[list, list]:
    """Extracts module information from files and logs the result."""
    print_green("[LOG] Extraindo módulos dos arquivos\n")
    from processor_discover.sources.file_manager import extract_modules

    modules = extract_modules(files)
    print_green("[LOG] Módulos extraídos com sucesso\n")
    return [
        {
            "module": module_name,
            "file": os.path.relpath(file_path, destination_path),
        }
        for module_name, file_path in modules
    ], modules


def _categorize_files(files: list, repo_name: str, destination_path: str) -> tuple:
    """Categorizes files into testbench and non-testbench files."""
    from processor_discover.sources.file_manager import is_testbench_file

    tb_files, non_tb_files = [], []
    for f in files:
        if is_testbench_file(f, repo_name):
            tb_files.append(f)
        else:
            non_tb_files.append(f)
    return (
        [os.path.relpath(tb_f, destination_path) for tb_f in tb_files],
        [os.path.relpath(non_tb_f, destination_path) for non_tb_f in non_tb_files],
    )


def _publish_bender_flist(destination_path: str, content: bytes) -> None:
    """Replace a validated file list without writing through an existing link."""
    root_fd = os.open(destination_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temp_name = None
    try:
        try:
            info = os.stat(".bender_flist", dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(info.st_mode):
                raise ArtifactRejected("Bender output path is not a regular file")
        for _ in range(8):
            temp_name = f".bender_flist.{os.urandom(12).hex()}.tmp"
            try:
                fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=root_fd)
                break
            except FileExistsError:
                continue
        else:
            raise OSError("could not allocate Bender manifest temporary file")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, ".bender_flist", src_dir_fd=root_fd, dst_dir_fd=root_fd)
            temp_name = None
        finally:
            if temp_name is not None:
                os.unlink(temp_name, dir_fd=root_fd)
    finally:
        os.close(root_fd)


def _handle_dependency_manager(
    destination_path: str,
    repo_name: str,
    top_module_override: str | None = None,
    dependency_target: str | None = None,
    invocation_evidence: List[Dict[str, Any]] | None = None,
    config_root: str | None = None,
    context: RunContext | None = None,
) -> bool:
    """Detect and run dependency managers (Bender, FuseSoC) to fetch external dependencies."""
    import tempfile

    budget_limited = False

    def _budgeted_timeout(limit: float, argv: list[str], cwd: str | None, record) -> float:
        nonlocal budget_limited
        remaining = context.remaining() if context else None
        if remaining is not None and remaining <= 0:
            context.stop_reason = "run_timeout"
            record(argv, cwd, "", None, "skipped", "run deadline exhausted before launch")
            raise _PreparationDeadlineExhausted()
        budget_limited = remaining is not None and remaining <= limit
        return limit if remaining is None else min(limit, remaining)

    class _PreparationDeadlineExhausted(Exception):
        pass

    bender_yml = os.path.join(destination_path, "Bender.yml")
    bender_found = os.path.exists(bender_yml)

    if not bender_found:
        candidate_benders = []
        for root, dirs, files in os.walk(destination_path):
            if "Bender.yml" in files:
                candidate_benders.append(os.path.join(root, "Bender.yml"))

        if candidate_benders:
            selected_bender = None
            for candidate in candidate_benders:
                try:
                    with open(candidate, "r") as f:
                        content = f.read()
                        match = re.search(
                            r'^\s*name:\s*["\']?(\w+)["\']?\s*$', content, re.MULTILINE
                        )
                        if match:
                            pkg_name = match.group(1)
                            if pkg_name.lower() == repo_name.lower():
                                selected_bender = candidate
                                print_yellow(
                                    f"[DEPS] Found matching Bender.yml: {os.path.relpath(candidate, destination_path)} (package: {pkg_name})"
                                )
                                break
                except Exception:
                    continue

            if not selected_bender:
                selected_bender = candidate_benders[0]
                print_yellow(
                    f"[DEPS] Using first Bender.yml found: {os.path.relpath(selected_bender, destination_path)}"
                )

            bender_yml = selected_bender
            bender_found = True

    if bender_found:
        print_yellow(f"[DEPS] Detected Bender.yml - fetching dependencies...")

        bender_dir = os.path.dirname(bender_yml)
        bender_rel_dir = os.path.relpath(bender_dir, destination_path)
        bender_rel = os.path.relpath(bender_yml, destination_path)

        def _append_evidence(
            argv: List[str],
            cwd: str | None,
            raw_log: str,
            exit_code: int | None,
            outcome: str,
            reason: str,
        ) -> None:
            if outcome == "timeout" and context is not None:
                if reason != "run deadline exhausted before launch":
                    context.stop_reason = "run_timeout" if budget_limited else "command_timeout"
            elif outcome == "output_limit" and context is not None:
                context.stop_reason = "output_limit"
            if invocation_evidence is not None:
                invocation_evidence.append(
                    {
                        "command": "bender",
                        "argv": list(argv),
                        "cwd": cwd,
                        "input_files": [bender_rel],
                        "raw_log": raw_log,
                        "exit_code": exit_code,
                        "outcome": outcome,
                        "reason": reason,
                    }
                )

        def _decode(val) -> str:
            if isinstance(val, bytes):
                return val.decode("utf-8", errors="replace")
            return val if val else ""

        # --- version probe ---
        try:
            result = subprocess.run(
                ["bender", "--version"], capture_output=True, text=True, timeout=_budgeted_timeout(5, ["bender", "--version"], None, _append_evidence)
            )
            if result.returncode != 0:
                log_out = _decode(result.stdout) + _decode(result.stderr)
                _append_evidence(
                    ["bender", "--version"],
                    None,
                    log_out,
                    result.returncode,
                    "failure",
                    "bender returned non-zero exit code",
                )
                print_yellow(
                    f"[DEPS] Bender not installed. Install with: cargo install bender"
                )
                return False
            else:
                log_out = _decode(result.stdout) + _decode(result.stderr)
                _append_evidence(
                    ["bender", "--version"],
                    None,
                    log_out,
                    0,
                    "success",
                    "",
                )
        except _PreparationDeadlineExhausted:
            return False
        except FileNotFoundError:
            _append_evidence(
                ["bender", "--version"],
                None,
                "",
                None,
                "unavailable",
                "bender executable not found",
            )
            print_yellow(f"[DEPS] Bender not found. Install with: cargo install bender")
            print_yellow(
                f"[DEPS] Skipping dependency fetch - some modules may be missing"
            )
            return False
        except subprocess.TimeoutExpired as exc:
            raw_out = _decode(exc.output) + _decode(exc.stderr)
            _append_evidence(
                ["bender", "--version"],
                None,
                raw_out,
                None,
                "timeout",
                "bender --version timed out",
            )
            print_yellow(f"[DEPS] Bender not found. Install with: cargo install bender")
            print_yellow(
                f"[DEPS] Skipping dependency fetch - some modules may be missing"
            )
            return False

        # --- checkout ---
        # Bender executes recipes from the selected manifest.  Give it a
        # disposable copy and only the adapter's writable scratch mount.
        # External dependency fetches cannot complete under the existing
        # no-network policy; their checkout failure is reported and never
        # retried on the host or promoted as a usable configuration.
        from hashlib import sha256

        checkout_argv = ["bender", "checkout", "--dir", bender_rel_dir]
        flist_argv = ["bender", "script", "verilator" if dependency_target else "flist",
                      "--dir", bender_rel_dir]
        if dependency_target:
            flist_argv.extend(["--target", dependency_target])
        else:
            flist_argv.append("--relative-path")

        def _safe_flist(data: bytes, scratch: Path) -> str:
            if len(data) > 1024 * 1024:
                raise ArtifactRejected("Bender file list exceeds byte cap")
            content = data.decode("utf-8", errors="strict")
            source_root = Path(destination_path).resolve()
            for line in content.splitlines():
                entry = line.strip()
                if not entry or entry.startswith(("#", "//", "+define+")):
                    continue
                if entry.startswith("+incdir+"):
                    references = entry[len("+incdir+"):].split("+")
                    include_reference = True
                elif entry.startswith("-I"):
                    references = [entry[2:].strip()]
                    include_reference = True
                elif entry.endswith((".sv", ".v", ".svh", ".vh", ".vhdl", ".vhd")):
                    references = [entry]
                    include_reference = False
                else:
                    # Flags are not source references.  Reject path-bearing
                    # syntax that this bounded reader does not understand.
                    if "/" in entry or ".." in entry:
                        raise ArtifactRejected("unsupported Bender file-list path")
                    continue
                for reference in references:
                    path = Path(reference)
                    if (not reference or path.is_absolute() or ".." in path.parts
                            or "$" in reference or "\\x00" in reference):
                        raise ArtifactRejected("unsafe Bender source reference")
                    staged = scratch / path
                    original = source_root / path
                    for candidate in (staged, original):
                        if any(part.is_symlink() for part in (candidate, *candidate.parents)
                               if part == scratch or part == source_root
                               or scratch in part.parents or source_root in part.parents):
                            raise ArtifactRejected("symlink Bender source reference")
                    if not staged.exists() or not original.exists():
                        raise ArtifactRejected("Bender source unavailable outside scratch")
                    if not staged.resolve().is_relative_to(scratch.resolve()) or not original.resolve().is_relative_to(source_root):
                        raise ArtifactRejected("Bender source escapes root")
                    if include_reference:
                        if not staged.is_dir() or not original.is_dir():
                            raise ArtifactRejected("Bender include reference is not a directory")
                    elif (not staged.is_file() or not original.is_file()
                          or sha256(staged.read_bytes()).digest() != sha256(original.read_bytes()).digest()):
                        raise ArtifactRejected("Bender source differs from pinned checkout")
            return content

        try:
            with tempfile.TemporaryDirectory(prefix="processor-ci-bender-") as work:
                scratch = Path(work)
                shutil.copytree(destination_path, scratch, dirs_exist_ok=True,
                                symlinks=True, ignore=shutil.ignore_patterns(".git"))
                config_path = Path(config_root) if config_root and Path(config_root).exists() else Path(destination_path)

                def _run_bender(argv: list[str], limit: float):
                    timeout = _budgeted_timeout(limit, argv, destination_path, _append_evidence)
                    try:
                        result = run_preparation_command(
                            argv, repo_root=Path(destination_path), config_root=config_path,
                            scratch_root=scratch, timeout_seconds=timeout,
                            output_limit_bytes=1024 * 1024,
                        )
                    except ValueError:
                        _append_evidence(argv, destination_path, "", None, "blocked",
                                         "preparation sandbox blocked: root validation failed")
                        if invocation_evidence is not None:
                            invocation_evidence[-1]["isolation_mode"] = "blocked"
                        return None
                    effective = result.outcome if result.sandbox_started else "blocked"
                    outcome = effective
                    reason = {"success": "", "failure": "bender returned non-zero exit code",
                              "timeout": "bender command timed out",
                              "output_limit": "bender command exceeded output limit",
                              "blocked": "preparation sandbox blocked or unconfirmed"}[effective]
                    record_before = len(invocation_evidence) if invocation_evidence is not None else 0
                    _append_evidence(argv, destination_path, result.output.decode("utf-8", "replace"),
                                     result.exit_code if effective in ("success", "failure") else None,
                                     outcome, reason)
                    if invocation_evidence is not None:
                        record = invocation_evidence[record_before]
                        record.update(elapsed_seconds=result.elapsed_seconds if result.sandbox_started else None,
                                      output_truncated=effective == "output_limit",
                                      output_bytes_seen=result.output_bytes_seen,
                                      output_limit_bytes=1024 * 1024,
                                      isolation_mode="bubblewrap" if result.sandbox_started else "blocked")
                    if effective != "success" and invocation_evidence is not None:
                        _capture_staged_artifacts(scratch, Path(destination_path), record, (".v", ".sv", ".vhd", ".vhdl"))
                    return result if effective == "success" else None

                if _run_bender(checkout_argv, 300) is None:
                    return False
                flist_result = _run_bender(flist_argv, 30)
                if flist_result is None:
                    return False
                try:
                    content = _safe_flist(flist_result.output, scratch)
                    if not content.strip():
                        raise ArtifactRejected("bender script produced an empty file list")
                except (ArtifactRejected, UnicodeError) as exc:
                    if invocation_evidence is not None:
                        invocation_evidence[-1].update(outcome="failure", reason=str(exc))
                    return False
                # The file list is the only artifact promoted.  All referenced
                # sources already exist in the unchanged original checkout.
                try:
                    _publish_bender_flist(destination_path, content.encode("utf-8"))
                except (OSError, ArtifactRejected) as exc:
                    if invocation_evidence is not None:
                        invocation_evidence[-1].update(
                            outcome="failure", reason=f"Bender file-list publication rejected: {exc}")
                    return False
                if invocation_evidence is not None:
                    invocation_evidence[-1]["artifact_digests"] = {
                        ".bender_flist": sha256(content.encode()).hexdigest()}
                return True
        except _PreparationDeadlineExhausted:
            return False
        except (OSError, shutil.Error, ArtifactRejected) as exc:
            _append_evidence(checkout_argv, destination_path, "", None, "unavailable",
                             f"Bender scratch staging failed: {exc}")
            return False

    # A stopped Bender branch cannot launch a second preparation tool.
    if context is not None and context.stop_reason in {"run_timeout", "command_timeout"}:
        return False

    # Check for FuseSoC
    fusesoc_cores = [
        file for file in os.listdir(destination_path) if file.endswith(".core")
    ]
    fusesoc_core = fusesoc_cores[0] if fusesoc_cores else None
    if top_module_override:
        for candidate in fusesoc_cores:
            try:
                candidate_text = open(
                    os.path.join(destination_path, candidate), encoding="utf-8"
                ).read()
            except OSError:
                continue
            if re.search(
                rf"\btoplevel\s*:\s*(?:\[[^\]]*\b)?{re.escape(top_module_override)}\b",
                candidate_text,
            ):
                fusesoc_core = candidate
                break

    if fusesoc_core:
        print_yellow(f"[DEPS] Detected FuseSoC core file: {fusesoc_core}")
        import yaml

        core_path = os.path.join(destination_path, fusesoc_core)

        def _append_evidence(
            argv: List[str],
            raw_log: str,
            exit_code: int | None,
            outcome: str,
            reason: str,
            elapsed_seconds: float | None = None,
        ) -> Dict[str, Any]:
            entry: Dict[str, Any] = {
                "command": "fusesoc",
                "argv": list(argv),
                "cwd": None,
                "input_files": [fusesoc_core],
                "raw_log": raw_log,
                "exit_code": exit_code,
                "outcome": outcome,
                "reason": reason,
            }
            if elapsed_seconds is not None:
                entry["elapsed_seconds"] = elapsed_seconds
            if invocation_evidence is not None:
                invocation_evidence.append(entry)
            return entry

        try:
            core_text = open(core_path, encoding="utf-8").read()
            if core_text.startswith("CAPI=2:"):
                core_text = core_text.split("\n", 1)[1]
            core_data = yaml.safe_load(core_text) or {}
            vlnv = str(core_data.get("name", "")).strip()
            targets = core_data.get("targets", {}) or {}
            target = "default"
            if top_module_override:
                matching_targets = []
                for target_name, target_data in targets.items():
                    toplevel = (target_data or {}).get("toplevel", [])
                    if isinstance(toplevel, str):
                        toplevel = [toplevel]
                    if top_module_override in toplevel:
                        matching_targets.append((target_name, target_data or {}))
                if matching_targets:
                    target = next(
                        (
                            name
                            for name, data in matching_targets
                            if data.get("default_tool") or data.get("tools") or data.get("flow")
                        ),
                        matching_targets[0][0],
                    )

            fusesoc = shutil.which("fusesoc")
            sibling_fusesoc = os.path.join(os.path.dirname(sys.executable), "fusesoc")
            if not fusesoc and os.path.exists(sibling_fusesoc):
                fusesoc = sibling_fusesoc
            if not fusesoc or not vlnv:
                missing = "fusesoc executable" if not fusesoc else "core VLNV name"
                print_yellow(f"[DEPS] FuseSoC {missing} unavailable")
                _append_evidence(
                    [], "", None, "unavailable",
                    f"FuseSoC {missing} unavailable",
                )
                return False

            try:
                target_ready = _prepare_fusesoc_target(destination_path)
            except OSError:
                target_ready = False
            if not target_ready:
                _append_evidence([], "", None, "failure", "fusesoc file-list target rejected")
                return False

            with tempfile.TemporaryDirectory(prefix="processor-ci-fusesoc-") as work:
                fusesoc_inner_argv = [
                    fusesoc,
                    "--cores-root",
                    os.path.abspath(destination_path),
                    "run",
                    "--setup",
                    "--no-export",
                    "--work-root",
                    work,
                    "--target",
                    target,
                    vlnv,
                ]

                work_path = Path(work)
                # A not-yet-created output directory has no files to protect;
                # the read-only host mount still covers it.  Existing roots
                # are validated by the builder against the writable scratch.
                config_root_path = (
                    Path(config_root)
                    if config_root and Path(config_root).exists()
                    else Path(destination_path)
                )
                if context is not None and context.remaining() == 0:
                    _append_evidence(fusesoc_inner_argv, "", None, "skipped", "run deadline exhausted before launch")
                    return False
                setup_remaining = context.remaining() if context else None
                setup_run_limited = setup_remaining is not None and setup_remaining <= 120.0
                try:
                    result = run_preparation_command(
                        fusesoc_inner_argv,
                        repo_root=Path(destination_path),
                        config_root=config_root_path,
                        scratch_root=work_path,
                        timeout_seconds=(context.command_timeout(120.0) if context else 120.0),
                        output_limit_bytes=1024 * 1024,  # 1 MB
                    )
                except ValueError:
                    # Root validation failure → blocked setup, never retry on host
                    _append_evidence(
                        fusesoc_inner_argv, "", None, "blocked",
                        "preparation sandbox blocked: root validation failed",
                    )
                    if invocation_evidence is not None:
                        invocation_evidence[-1]["isolation_mode"] = "blocked"
                    print_yellow("[DEPS] FuseSoC sandbox unavailable (root validation)")
                    return False

                elapsed = result.elapsed_seconds
                raw_out = result.output.decode("utf-8", errors="replace")
                effective_outcome = result.outcome if result.sandbox_started else "blocked"

                report_outcome = {
                    "success": "success", "failure": "failure",
                    "timeout": "timeout", "output_limit": "output_limit",
                }.get(effective_outcome, "blocked")
                reason = {
                    "success": "",
                    "failure": "fusesoc setup returned non-zero exit code",
                    "timeout": "fusesoc setup timed out",
                    "output_limit": "fusesoc setup exceeded output limit",
                }.get(effective_outcome, "preparation sandbox blocked or unconfirmed")
                setup_record = _append_evidence(
                    fusesoc_inner_argv, raw_out,
                    result.exit_code if effective_outcome in ("success", "failure") else None,
                    report_outcome, reason,
                    elapsed_seconds=elapsed if result.sandbox_started else None,
                )
                setup_record.update({
                    "output_truncated": effective_outcome == "output_limit",
                    "output_bytes_seen": result.output_bytes_seen,
                    "output_limit_bytes": 1024 * 1024,
                    "isolation_mode": "bubblewrap" if result.sandbox_started else "blocked",
                })
                if effective_outcome == "timeout" and context is not None:
                    context.stop_reason = "run_timeout" if setup_run_limited else "command_timeout"
                if effective_outcome != "success":
                    _capture_staged_artifacts(work_path, Path(destination_path), setup_record, (".eda.yml", ".v", ".sv", ".vhd", ".vhdl"))
                    print_yellow(f"[DEPS] FuseSoC setup {reason}: {raw_out[-500:]}")
                    return False

                # Digest after child exit, then parse only the same bounded bytes
                # reopened through a no-symlink descriptor path.
                edam_cap = 4 * 1024 * 1024
                try:
                    edam_names = []
                    with os.scandir(work) as entries:
                        for index, entry in enumerate(entries):
                            if index >= 4096:
                                raise ArtifactRejected("too many scratch entries")
                            if entry.name.endswith(".eda.yml"):
                                edam_names.append(entry.name)
                    if len(edam_names) != 1:
                        raise ArtifactRejected("expected one EDAM")
                    edam_name = edam_names[0]
                    expected_digest = digest_preparation_artifact(
                        work_path, edam_name, max_bytes=edam_cap,
                    )

                    dir_fd = os.open(
                        work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    )
                    try:
                        file_fd = os.open(
                            edam_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                            dir_fd=dir_fd,
                        )
                        try:
                            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                                raise ArtifactRejected("EDAM is not a regular file")
                            edam_bytes = bytearray()
                            while True:
                                chunk = os.read(file_fd, min(65536, edam_cap - len(edam_bytes) + 1))
                                if not chunk:
                                    break
                                edam_bytes.extend(chunk)
                                if len(edam_bytes) > edam_cap:
                                    raise ArtifactRejected("EDAM exceeds byte cap")
                        finally:
                            os.close(file_fd)
                    finally:
                        os.close(dir_fd)

                    if hashlib.sha256(edam_bytes).hexdigest() != expected_digest:
                        raise ArtifactRejected("EDAM changed between reads")
                    setup_record.setdefault("artifact_digests", {})[edam_name] = expected_digest
                    edam = yaml.safe_load(bytes(edam_bytes)) or {}
                    if not isinstance(edam, dict) or not isinstance(edam.get("files", []), list):
                        raise ArtifactRejected("EDAM has invalid structure")
                    if any(not isinstance(entry, dict) for entry in edam.get("files", [])):
                        raise ArtifactRejected("EDAM has invalid file entry")
                    for entry in edam.get("files", []):
                        if entry.get("file_type") in (
                            "verilogSource", "systemVerilogSource", "vhdlSource",
                        ) and (
                            not isinstance(entry.get("name"), str)
                            or not entry["name"]
                        ):
                            raise ArtifactRejected("EDAM has invalid source name")
                except (ArtifactRejected, OSError, yaml.YAMLError, ValueError, TypeError):
                    setup_record.update({
                        "outcome": "failure", "reason": "fusesoc EDAM artifact rejected",
                    })
                    return False
                # The EDAM bytes are validated above; each referenced HDL
                # source still needs its own path and regular-file boundary.
                source_files = []
                repo_display = Path(os.path.abspath(destination_path))
                try:
                    repo_canonical = repo_display.resolve(strict=True)
                    for entry in edam.get("files", []):
                        if entry.get("file_type") not in (
                            "verilogSource", "systemVerilogSource", "vhdlSource",
                        ):
                            continue
                        if len(source_files) >= 4096:
                            raise ArtifactRejected("too many FuseSoC HDL sources")
                        name = entry["name"]
                        if any(char in name for char in ("\x00", "\n", "\r")):
                            raise ArtifactRejected("unsafe FuseSoC source name")
                        source_ref = Path(name)
                        if not source_ref.is_absolute():
                            source_ref = work_path / source_ref
                        source_abs = Path(os.path.abspath(source_ref))
                        try:
                            relative = source_abs.relative_to(repo_display)
                        except ValueError:
                            relative = source_abs.relative_to(repo_canonical)
                        if not relative.parts or source_ref.resolve(strict=True) != (
                            repo_canonical / relative
                        ).resolve(strict=True):
                            raise ArtifactRejected("FuseSoC source escapes repository")
                        # The descriptor-anchored helper rejects symlink
                        # components, nonregular files and oversized sources.
                        digest_preparation_artifact(
                            repo_canonical, relative, max_bytes=16 * 1024 * 1024,
                        )
                        source_files.append(str(repo_display / relative))
                except (ArtifactRejected, OSError, ValueError, TypeError):
                    setup_record.update({
                        "outcome": "failure", "reason": "fusesoc source artifact rejected",
                    })
                    return False
                if source_files:
                    flist_text = "\n".join(source_files) + "\n"
                    try:
                        _publish_fusesoc_flist(destination_path, flist_text.encode("utf-8"))
                    except OSError:
                        setup_record.update({
                            "outcome": "failure", "reason": "fusesoc file-list publication rejected",
                        })
                        return False
                    setup_record["artifact_digests"] = {
                        ".fusesoc_flist": hashlib.sha256(
                            flist_text.encode("utf-8")
                        ).hexdigest()
                    }
                    print_green(
                        f"[DEPS] FuseSoC resolved {len(source_files)} HDL files (target={target})"
                    )
                    return True
                setup_record.update({
                    "outcome": "failure", "reason": "fusesoc EDAM has no HDL sources",
                })
        except (OSError, yaml.YAMLError) as exc:
            print_yellow(f"[DEPS] FuseSoC setup error: {exc}")
        return False

    return False


def _parse_bender_flist(destination_path: str) -> tuple[list, set]:
    """Parse Bender-generated flist to extract files and include directories."""
    flist_path = os.path.join(destination_path, ".bender_flist")
    if not os.path.exists(flist_path):
        return [], set()

    additional_files = []
    additional_includes = set()

    try:
        with open(flist_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("//") or line.startswith("#"):
                    continue

                if line.startswith("+incdir+"):
                    additional_includes.add(line.replace("+incdir+", "").strip())
                elif line.startswith("-I"):
                    additional_includes.add(line.replace("-I", "").strip())
                elif line.endswith((".sv", ".v", ".svh", ".vh", ".vhdl", ".vhd")):
                    additional_files.append(line)

        print_green(
            f"[DEPS] Parsed Bender flist: {len(additional_files)} files, {len(additional_includes)} includes"
        )
        return additional_files, additional_includes

    except Exception as e:
        print_yellow(f"[DEPS] Error parsing Bender flist: {e}")
        return [], set()


def _find_and_log_include_dirs(destination_path: str) -> list:
    """Finds include directories in the repository and logs the result."""
    print_green("[LOG] Procurando diretórios de inclusão\n")
    include_dirs = find_include_dirs(destination_path)
    print_green("[LOG] Diretórios de inclusão encontrados com sucesso\n")
    return include_dirs


def _build_and_log_graphs(
    files: list, modules: list, destination_path: str = None
) -> tuple:
    """Builds the direct and inverse module dependency graphs."""
    print_green("[LOG] Construindo os grafos direto e inverso\n")

    if destination_path:
        absolute_files = [
            os.path.join(destination_path, f) if not os.path.isabs(f) else f
            for f in files
        ]
    else:
        absolute_files = files
    module_graph, module_graph_inverse = build_module_graph(absolute_files, modules)
    print_green("[LOG] Grafos construídos com sucesso\n")
    return module_graph, module_graph_inverse


def main(argv: list[str] | None = None) -> int | None:
    """Compatibility entry point; CLI parsing lives in processor_discover.cli."""
    from processor_discover.cli import main as cli_main

    return cli_main(argv)
