#!/usr/bin/env python3
"""Evaluate Discover against pinned RV-Bench Verilog/SystemVerilog source trees.

The native configurations are used for cohort selection and post-run comparison
only. The autonomous Discover process receives a Git-exported source tree and
repository URL; it receives no native file list, top, parameters, or MCP data.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


HDL_SUFFIXES = {".v", ".sv"}
GENERATED_SUFFIXES = {".scala", ".bsv", ".bs", ".py"}
SCHEMA = "rvbench-discover-hdl-evaluation-v1"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or any(part in {".git", "__pycache__", ".pytest_cache"} for part in path.relative_to(root).parts):
            continue
        digest.update(str(path.relative_to(root)).encode())
        digest.update(bytes.fromhex(sha256(path)))
    return digest.hexdigest()


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
        json.dump(value, file, indent=2, sort_keys=True)
        file.write("\n")
        name = file.name
    os.replace(name, path)


def git_revision(path: Path) -> str:
    result = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                            text=True, capture_output=True, check=True)
    return result.stdout.strip()


def frontend_versions() -> dict[str, str]:
    versions = {}
    for tool in ("verilator", "ghdl", "fusesoc", "bender", "yosys", "bsc"):
        executable = shutil.which(tool)
        if not executable:
            versions[tool] = "unavailable"
            continue
        try:
            result = subprocess.run([executable, "--version"], capture_output=True,
                                    text=True, timeout=5)
            versions[tool] = (result.stdout or result.stderr).splitlines()[0][:300]
        except (OSError, subprocess.TimeoutExpired, IndexError):
            versions[tool] = "version_unavailable"
    return versions


def native_hdl(native: dict) -> bool:
    """Select authored RTL, not generated Verilog listed as a benchmark output."""
    files = native.get("files") or []
    if not any(isinstance(f, str) and Path(f).suffix.lower() in HDL_SUFFIXES for f in files):
        return False
    authored = native.get("source_files") or []
    if any(isinstance(f, str) and Path(f).suffix.lower() in GENERATED_SUFFIXES for f in authored):
        return False
    recipe = str(native.get("pre_script") or "").lower()
    build_tool = str(native.get("build_tool") or "").lower()
    if any(term in f"{recipe} {build_tool}" for term in
           ("bsc ", "bluespec", "sbt", "mill", "scala", "chisel", "spinal", "amaranth", "nmigen")):
        return False
    return True


def cohort(bench: Path, requested: set[str] | None = None) -> list[dict]:
    selection = json.loads((bench / "config/release-selection-v1.3.json").read_text())
    keys = selection["config_keys"]
    if len(keys) != 202 or len(set(keys)) != 202:
        raise ValueError("release-selection-v1.3 must contain 202 distinct keys")
    unknown = (requested or set()) - set(keys)
    if unknown:
        raise ValueError(f"keys outside release selection: {sorted(unknown)}")
    rows = []
    for key in keys:
        path = bench / "config/cores" / f"{key}.json"
        native = json.loads(path.read_text())
        files = native.get("files")
        if not isinstance(files, list):
            raise ValueError(f"{key}: files is not a list")
        if not native_hdl(native):
            continue
        if requested is not None and key not in requested:
            continue
        folder = native.get("folder", key)
        if not isinstance(folder, str) or folder in {"", ".", ".."} or Path(folder).name != folder:
            raise ValueError(f"{key}: unsafe folder")
        source = bench / "cores" / folder
        if not source.is_dir():
            raise FileNotFoundError(f"{key}: missing source checkout: {source}")
        tree = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD^{tree}"],
                              capture_output=True, text=True, check=True).stdout.strip()
        origin = subprocess.run(["git", "-C", str(source), "remote", "get-url", "origin"],
                                capture_output=True, text=True)
        source_url = origin.stdout.strip() if origin.returncode == 0 and origin.stdout.strip() else source.as_uri()
        rows.append({"key": key, "native_config_sha256": sha256(path),
                     "source": str(source), "revision": git_revision(source),
                     "source_tree_digest": tree,
                     "repository": source_url,
                     "reference_repository": native.get("repository"),
                     "native_top": native.get("top_module"),
                     "native_files": files, "native_params": native.get("parameters"),
                     "native_sim_files": native.get("sim_files"),
                     "native_defines": native.get("defines"),
                     "native_flags": native.get("extra_flags"),
                     "native_simulation_flags": native.get("simulation_extra_flags"),
                     "native_language_version": native.get("language_version"),
                     "native_include_dirs": native.get("include_dirs"),
                     "preparation_required": bool(native.get("pre_script")),
                     "generated_files": [f for f in files if isinstance(f, str) and not (source / f).is_file()]})
    if requested is not None and len(rows) != len(requested):
        excluded = requested - {r["key"] for r in rows}
        raise ValueError(f"requested keys lack declared Verilog/SystemVerilog files: {sorted(excluded)}")
    return rows


def export_git(source: Path, revision: str, destination: Path) -> None:
    # A local clone gives Discover real Git provenance while excluding edits and
    # untracked files in RV-Bench's checkout. Objects are shared to bound disk use.
    subprocess.run(["git", "clone", "--shared", "--no-checkout", "--quiet", str(source), str(destination)],
                   capture_output=True, text=True, check=True)
    subprocess.run(["git", "-C", str(destination), "checkout", "--quiet", "--detach", revision],
                   capture_output=True, text=True, check=True)
    if git_revision(destination) != revision:
        raise RuntimeError("staged source revision changed")


def materialize_local_submodules(source: Path, destination: Path,
                                 recurse_if_suffix: str | None = None) -> None:
    """Stage only locally available submodule commits at their pinned Git IDs."""
    listing = subprocess.run(["git", "-C", str(destination), "ls-files", "--stage", "-z"],
                             capture_output=True, check=True).stdout
    for item in listing.split(b"\0"):
        if not item or not item.startswith(b"160000 "):
            continue
        metadata, name = item.split(b"\t", 1)
        revision = metadata.split()[1].decode("ascii")
        relative = Path(name.decode("utf-8", errors="surrogateescape"))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("unsafe pinned submodule path")
        original, staged = source / relative, destination / relative
        if not original.is_dir() or git_revision(original) != revision:
            raise FileNotFoundError(f"pinned submodule unavailable: {relative}")
        if staged.exists():
            if not staged.is_dir() or any(staged.iterdir()):
                raise ValueError(f"submodule destination is not empty: {relative}")
            staged.rmdir()
        subprocess.run(["git", "clone", "--shared", "--no-checkout", "--quiet",
                        str(original), str(staged)], capture_output=True, text=True, check=True)
        subprocess.run(["git", "-C", str(staged), "checkout", "--quiet", "--detach", revision],
                       capture_output=True, text=True, check=True)
        # Scala evaluation needs the immediate pinned gitlink, but firmware and
        # toolchain submodules without Scala sources need no recursive checkout.
        if recurse_if_suffix is None or any(
            path.endswith(recurse_if_suffix.encode())
            for path in subprocess.run(
                ["git", "-C", str(staged), "ls-files", "-z"],
                capture_output=True, check=True,
            ).stdout.split(b"\0")
        ):
            materialize_local_submodules(original, staged, recurse_if_suffix)


def invoke(command: list[str], cwd: Path, timeout: float, stdout: Path, stderr: Path,
           discover: Path) -> tuple[int | None, bool]:
    env = {key: value for key, value in os.environ.items()
           if not any(term in key.upper() for term in ("MCP", "CODEX", "OPENAI", "ANTHROPIC", "OPENCODE"))
           and not key.startswith("GIT_")}
    env["PYTHONPATH"] = str(discover)
    with stdout.open("w") as out, stderr.open("w") as err:
        proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=out, stderr=err,
                                start_new_session=True)
        try:
            return proc.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return None, True


def classify(returncode: int | None, timed_out: bool, result: dict | None) -> str:
    if timed_out:
        return "timeout"
    if not isinstance(result, dict):
        return "runner_failure"
    status = result.get("status")
    if status in {"validated", "no_success", "blocked", "tool_failure"}:
        return status
    return "runner_failure"


def language_standard(value: str | None) -> str | None:
    """Canonicalize spelling aliases, never different standard revisions."""
    aliases = {"1995": "1364-1995", "2001": "1364-2001",
               "2005": "1364-2005", "2009": "1800-2009",
               "2012": "1800-2012", "2017": "1800-2017",
               "2023": "1800-2023"}
    return aliases.get(value, value)


def argv_language(argv: list[str] | None) -> str | None:
    if not isinstance(argv, list):
        return None
    values = [argv[i + 1] for i, token in enumerate(argv[:-1]) if token == "--language"]
    values += [token.split("=", 1)[1] for token in argv if token.startswith("--language=")]
    return language_standard(values[-1]) if len(values) == 1 else None


def argv_defines(argv: list[str] | None) -> list[str] | None:
    if not isinstance(argv, list):
        return None
    result = []
    for index, token in enumerate(argv):
        if token == "-D" and index + 1 < len(argv):
            result.append(argv[index + 1])
        elif token.startswith("-D") and len(token) > 2:
            result.append(token[2:])
        elif token.startswith("+define+"):
            result.extend(part for part in token[len("+define+"):].split("+") if part)
    return result


def list_difference(left: list[str], right: list[str]) -> list[str]:
    remaining = Counter(right)
    difference = []
    for item in left:
        if remaining[item]:
            remaining[item] -= 1
        else:
            difference.append(item)
    return difference


def compare(row: dict, result: dict | None, config: dict | None, report: dict | None,
            outcome: str) -> dict:
    """Describe observable agreement without claiming RV-Bench equivalence."""
    config_available = isinstance(config, dict)
    config = config if isinstance(config, dict) else {}
    report = report if isinstance(report, dict) else {}
    result = result if isinstance(result, dict) else {}
    source_sets = config.get("source_sets") or {}
    elaboration = config.get("elaboration") or {}
    design = config.get("design") or {}
    simulation = (config.get("tool_options") or {}).get("simulation") or {}
    config_files = source_sets.get("files")
    native_base_files = row["native_files"]
    native_sim_files = row.get("native_sim_files")
    native_files = native_sim_files if isinstance(native_sim_files, list) else native_base_files
    discovered_top = elaboration.get("top")
    params = design.get("selected_values")
    flags = simulation.get("flags")
    defines = simulation.get("defines")
    prep = report.get("preparation_invocations") or []
    candidates = [{"candidate_id": c.get("candidate_id"), "top": c.get("top_module"),
                   "status": c.get("status"), "validation_level": c.get("validation_level"),
                   "top_file": c.get("top_file")}
                  for c in report.get("candidates", []) if isinstance(c, dict)]
    native_top_candidates = [c for c in candidates if c["top"] == row["native_top"]]
    selected_candidate = next((c for c in report.get("candidates", [])
                               if isinstance(c, dict) and c.get("candidate_id") == result.get("selected_candidate_id")), None)
    invocations = selected_candidate.get("invocations") if isinstance(selected_candidate, dict) else None
    selected_invocation = next((entry for entry in reversed(invocations or [])
                                if isinstance(entry, dict) and entry.get("outcome") == "success"), None)
    if selected_invocation is None:
        selected_invocation = next((entry for entry in reversed(invocations or [])
                                    if isinstance(entry, dict) and entry.get("exit_code") == 0), None)
    actual_argv = selected_invocation.get("argv") if isinstance(selected_invocation, dict) else None
    missing_tool = any(isinstance(p, dict) and p.get("outcome") == "unavailable"
                       and any(term in str(p.get("reason", "")).lower() for term in
                               ("executable unavailable", "not installed", "command not found")) for p in prep)
    if outcome == "validated":
        assessment = "partial"
    elif outcome == "timeout":
        assessment = "timeout"
    elif missing_tool:
        assessment = "environment_limitation"
    elif row.get("generated_files"):
        assessment = "preparation_dependent"
    else:
        assessment = outcome
    invocation_files = selected_invocation.get("source_files") if isinstance(selected_invocation, dict) else None
    discovered_files = invocation_files if isinstance(invocation_files, list) and invocation_files else config_files
    source_origin = ("selected_validation_invocation" if isinstance(invocation_files, list) and invocation_files
                     else "canonical_config" if isinstance(config_files, list) else None)
    source_match = discovered_files == native_files if isinstance(discovered_files, list) else None
    base_source_match = discovered_files == native_base_files if isinstance(discovered_files, list) else None
    # An absent selection and an empty selection both mean that no variant was
    # requested.  Named RV-Bench selections remain distinct from defaults.
    native_params = row.get("native_params")
    parameter_match = ((params if params is not None else {}) ==
                       (native_params if native_params is not None else {})
                       if config_available else None)
    native_include_dirs = row.get("native_include_dirs") or []
    invocation_includes = selected_invocation.get("include_dirs") if isinstance(selected_invocation, dict) else None
    discovered_include_dirs = (invocation_includes if isinstance(invocation_includes, list)
                               else source_sets.get("include_dirs"))
    include_match = (discovered_include_dirs == native_include_dirs
                     if isinstance(discovered_include_dirs, list) else None)
    missing_include_dirs = (list_difference(native_include_dirs, discovered_include_dirs)
                            if isinstance(discovered_include_dirs, list) else None)
    extra_include_dirs = (list_difference(discovered_include_dirs, native_include_dirs)
                          if isinstance(discovered_include_dirs, list) else None)
    include_required_order_match = (not missing_include_dirs and
                                    [x for x in discovered_include_dirs if x in native_include_dirs] == native_include_dirs
                                    if isinstance(discovered_include_dirs, list) else None)
    # The selected invocation is Discover's RTL validation job. RV-Bench's
    # RTL validator consumes extra_flags; simulation_extra_flags go to Wrapper
    # and the separate defines field goes to synthesis. Neither later stage
    # has a final job in this evaluation, so do not compare it to lint argv.
    native_flags = row.get("native_flags") or []
    missing_required_flags = ([flag for flag in native_flags if flag not in actual_argv]
                              if isinstance(actual_argv, list) else None)
    required_flags_present = missing_required_flags == [] if missing_required_flags is not None else None
    required_defines = list(dict.fromkeys(argv_defines(native_flags) or []))
    selected_defines = argv_defines(actual_argv)
    missing_required_defines = (list_difference(required_defines, selected_defines)
                                if selected_defines is not None else None)
    extra_defines = (list_difference(selected_defines, required_defines)
                     if selected_defines is not None else None)
    define_match = (not missing_required_defines and not extra_defines
                    if selected_defines is not None else None)
    required_defines_present = (missing_required_defines == []
                                if missing_required_defines is not None else None)
    native_language = row.get("native_language_version")
    selected_language = argv_language(actual_argv)
    if native_language is None:
        language_match = True
    else:
        language_match = (selected_language == language_standard(native_language)
                          if isinstance(actual_argv, list) else None)
    strict_match = bool(outcome == "validated" and discovered_top == row["native_top"]
                        and source_match is True and parameter_match and define_match
                        and include_match and required_flags_present and language_match
                        and result.get("selected_candidate_id")
                        and result.get("validation_level") not in (None, "none"))
    return {
        "assessment": assessment,
        "candidate_id": result.get("selected_candidate_id"),
        "all_candidates": candidates,
        "native_top_candidate_statuses": native_top_candidates,
        "validation_level": result.get("validation_level"),
        "native_top": row["native_top"], "discovered_top": discovered_top,
        "top_match": discovered_top == row["native_top"] if discovered_top else None,
        "reference_source_kind": "simulation" if isinstance(native_sim_files, list) else "base",
        "selected_validation_source_origin": source_origin,
        "native_file_count": len(native_files),
        "native_base_file_count": len(native_base_files),
        "native_sim_file_count": len(native_sim_files) if isinstance(native_sim_files, list) else None,
        "discovered_file_count": len(discovered_files) if isinstance(discovered_files, list) else None,
        "ordered_source_match": source_match,
        "ordered_base_source_match": base_source_match,
        "source_overlap_count": len(set(discovered_files) & set(native_files)) if isinstance(discovered_files, list) and all(isinstance(f, str) for f in discovered_files + native_files) else None,
        "base_source_overlap_count": len(set(discovered_files) & set(native_base_files)) if isinstance(discovered_files, list) and all(isinstance(f, str) for f in discovered_files + native_base_files) else None,
        "native_params": row.get("native_params"), "discovered_selected_values": params,
        "parameter_match": parameter_match,
        "native_sim_files": row.get("native_sim_files"),
        "native_defines": row.get("native_defines"),
        "comparison_stage": "rtl_validation",
        "uncompared_synthesis_defines": row.get("native_defines") or [],
        "uncompared_wrapper_flags": row.get("native_simulation_flags") or [],
        "discovered_simulation_defines": defines,
        "selected_validation_defines": selected_defines,
        "required_defines": required_defines,
        "missing_required_defines": missing_required_defines,
        "extra_defines": extra_defines,
        "required_defines_present": required_defines_present,
        "define_match": define_match,
        "include_match": include_match,
        "missing_include_dirs": missing_include_dirs,
        "extra_include_dirs": extra_include_dirs,
        "include_required_order_match": include_required_order_match,
        "required_flags_present": required_flags_present,
        "missing_required_flags": missing_required_flags,
        "native_language_version": native_language,
        "selected_validation_language_version": selected_language,
        "selected_validation_argv": actual_argv,
        "language_match": language_match,
        "strict_reference_match": strict_match,
        "native_extra_flags": row.get("native_flags"),
        "native_simulation_extra_flags": row.get("native_simulation_flags"),
        "discovered_simulation_flags": flags,
        "native_include_dirs": row.get("native_include_dirs"),
        "discovered_include_dirs": discovered_include_dirs,
        "missing_reference_files_at_pin": row.get("generated_files", []),
        "preparation_required": row.get("preparation_required", False),
        "preparation_invocations": [{"command": p.get("command"), "outcome": p.get("outcome"),
                                     "reason": p.get("reason")} for p in prep if isinstance(p, dict)],
        "equivalence_proven": False,
    }


def reference_candidate_artifacts(run_dir: Path, key: str, native_top: str | None,
                                  report: dict | None) -> list[dict]:
    """Match saved standalone configs to exact reference-top report attempts."""
    if not isinstance(native_top, str) or not native_top:
        return []
    report = report if isinstance(report, dict) else {}
    root = run_dir / "config" / "discovery" / key
    saved = {}
    saved_by_closure = {}
    for folder in (root / "candidates", root / "attempts"):
        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text())
                evidence = data["discovery"]
                identity = (evidence["candidate_id"], data["top_module"],
                            evidence["candidate_status"], evidence.get("top_file"))
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    data = json.loads(path.read_text())
                    evidence = data["discovery"]
                    closure = data.get("sim_files") or data.get("files") or []
                    command = evidence.get("validation_gate", {}).get("command")
                    if (isinstance(closure, list) and closure and all(isinstance(item, str) for item in closure)
                            and isinstance(command, list) and command and all(isinstance(item, str) for item in command)):
                        closure = tuple(closure)
                        saved_by_closure.setdefault((data["top_module"], evidence["candidate_status"],
                                                     closure, tuple(command)), []).append(str(path))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                continue
            saved.setdefault(identity, str(path))
    result = []
    for candidate in report.get("candidates", []):
        if not isinstance(candidate, dict) or candidate.get("top_module") != native_top:
            continue
        identity = (candidate.get("candidate_id"), candidate.get("top_module"),
                    candidate.get("status"), candidate.get("top_file"))
        files = candidate.get("files") or []
        closure = tuple(files) if isinstance(files, list) and all(isinstance(item, str) for item in files) else ()
        command = candidate.get("compile_command") or []
        command = tuple(command) if isinstance(command, list) and all(isinstance(item, str) for item in command) else ()
        closure_matches = saved_by_closure.get((native_top, candidate.get("status"), closure, command), [])
        result.append({"candidate_id": candidate.get("candidate_id"),
                       "top": native_top, "status": candidate.get("status"),
                       "top_file": candidate.get("top_file"),
                       "saved_config": saved.get(identity) or (closure_matches[0] if len(closure_matches) == 1 else None)})
    return result


def decide_evaluation(record: dict) -> tuple[str, str]:
    auto = record["runs"].get("autonomous", {})
    guided = record["runs"].get("guided", {})
    evidence = auto.get("assessment") or {}
    guided_evidence = guided.get("assessment") or {}
    reference = evidence.get("reference_candidate_artifacts") or []
    passed = [candidate for candidate in reference
              if candidate.get("status") in {"compilation_success", "validated", "success"}]
    failed = [candidate for candidate in reference if candidate not in passed]
    if auto.get("outcome") == "validated":
        if evidence.get("top_match") is True:
            if evidence.get("canonical_config_preserved"):
                return "matching_top_validated", "reference top validated; functional equivalence was not tested"
            return "matching_top_candidate_unpreserved", "reference top validated but its canonical config is missing"
        if passed:
            if any(candidate.get("saved_config") for candidate in passed):
                return "matching_top_alternative_validated", "validated reference-top candidate is preserved as an alternative"
            return "matching_top_candidate_unpreserved", "reference-top candidate validated but its standalone config is missing"
        if failed:
            if any(candidate.get("saved_config") for candidate in failed):
                return "matching_top_failure_preserved", "failed reference-top config and diagnostics are preserved while another top validates"
            return "matching_top_failure_unpreserved", "reference-top attempt failed but no standalone config was saved"
        return "matching_top_untried", "another top validated without attempting the reference top"
    if guided.get("outcome") == "validated" and guided_evidence.get("top_match") is True:
        return "guided_matching_top", "reference top validated only after explicit guidance"
    if evidence.get("assessment") == "timeout":
        return "timeout", "autonomous run exceeded its wall-clock limit"
    if evidence.get("assessment") == "environment_limitation":
        return "environment_limitation", "a required frontend or preparation tool was unavailable"
    if record.get("generated_files") and not any(
            c.get("status") in {"compilation_success", "validated", "success"}
            for c in evidence.get("native_top_candidate_statuses", [])):
        return "preparation_dependent", "reference RTL requires generated inputs absent from the pinned source tree"
    if not record.get("native_top"):
        return "reference_limitation", "reference top or authored source is unavailable at the pinned revision"
    if evidence.get("assessment") == "preparation_dependent":
        return "preparation_dependent", "reference RTL requires preparation absent from the pinned source tree"
    return "partial", f"autonomous discovery ended {auto.get('outcome', 'without a validated result')}"


def comparison_metrics(cases: dict[str, dict]) -> dict[str, dict[str, int]]:
    """Count observable comparisons, retaining missing evidence as unknown."""
    fields = ("top_match", "ordered_source_match", "ordered_base_source_match",
              "parameter_match", "define_match", "required_defines_present", "include_match",
              "include_required_order_match", "required_flags_present",
              "language_match", "strict_reference_match")
    metrics = {field: {"true": 0, "false": 0, "unknown": 0} for field in fields}
    for case in cases.values():
        evidence = case.get("runs", {}).get("autonomous", {}).get("assessment", {})
        for field in fields:
            value = evidence.get(field)
            metrics[field]["true" if value is True else "false" if value is False else "unknown"] += 1
    return metrics


def run_one(row: dict, output: Path, discover: Path, timeout: float,
            max_candidates: int, guided: bool, *, extra_cli_args: list[str] | None = None,
            source_patch: Path | None = None, stage_local_submodules: bool = False,
            recurse_submodules_if_suffix: str | None = None) -> dict:
    key = row["key"]
    root = output / "cases" / key
    root.mkdir(parents=True, exist_ok=True)
    record = {"key": key, "revision": row["revision"], "source_tree_digest": row["source_tree_digest"],
              "native_config_sha256": row["native_config_sha256"],
              "repository": row["repository"], "native_top": row["native_top"],
              "native_files": row["native_files"], "native_sim_files": row.get("native_sim_files"),
              "generated_files": row["generated_files"],
              "preparation_required": row["preparation_required"], "runs": {}}
    for mode in (["autonomous", "guided"] if guided else ["autonomous"]):
        run_dir = root / mode
        run_dir.mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(prefix=f"discover-eval-{key}-{mode}-", dir="/tmp")
        source = Path(scratch.name) / Path(row["source"]).name
        started = time.monotonic()
        staged = False
        try:
            export_git(Path(row["source"]), row["revision"], source)
            staged = True
            if stage_local_submodules:
                materialize_local_submodules(Path(row["source"]), source,
                                             recurse_submodules_if_suffix)
            if source_patch is not None:
                applied = subprocess.run(["git", "apply", str(source_patch)], cwd=source,
                                         capture_output=True, text=True)
                if applied.returncode:
                    raise RuntimeError(f"benchmark patch failed: {applied.stderr.strip()[:500]}")
            command = [sys.executable, "-m", "processor_discover.cli",
                       "--processor-url", row["repository"], "--local-repo", str(source),
                       "--core-name", key, "--config-path", str(run_dir / "config"),
                       "--max-candidates", str(max_candidates), "--run-timeout", str(timeout),
                       "--output-mode", "json", "--result-version", "1.0"]
            command += extra_cli_args or []
            if mode == "guided" and isinstance(row["native_top"], str) and row["native_top"]:
                command += ["--top-module", row["native_top"]]
            elif mode == "guided":
                record["runs"][mode] = {"outcome": "skipped_no_native_top"}
                continue
            (run_dir / "command.json").write_text(json.dumps(command, indent=2) + "\n")
            code, timed_out = invoke(command, run_dir, timeout + 30,
                                     run_dir / "stdout.log", run_dir / "stderr.log", discover)
            try:
                result = json.loads((run_dir / "stdout.log").read_text())
            except (OSError, ValueError):
                result = None
            outcome = classify(code, timed_out, result)
            report = result.get("report_path") if isinstance(result, dict) else None
            config = result.get("canonical_config_path") if isinstance(result, dict) else None
            if report and Path(report).is_file():
                shutil.copy2(report, run_dir / "discovery-report.json")
            if config and Path(config).is_file() and Path(config).resolve() != (run_dir / "config" / Path(config).name).resolve():
                shutil.copy2(config, run_dir / "config" / Path(config).name)
            config_data = None
            if config and Path(config).is_file():
                config_data = json.loads(Path(config).read_text())
            report_data = json.loads((run_dir / "discovery-report.json").read_text()) if (run_dir / "discovery-report.json").is_file() else None
            assessment = compare(row, result, config_data, report_data, outcome)
            assessment["canonical_config_preserved"] = bool(config and Path(config).is_file())
            assessment["reference_candidate_artifacts"] = reference_candidate_artifacts(
                run_dir, key, row["native_top"], report_data)
            record["runs"][mode] = {"outcome": outcome, "exit_code": code, "timed_out": timed_out,
                                    "result": result, "report_preserved": (run_dir / "discovery-report.json").is_file(),
                                    "assessment": assessment,
                                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        except Exception as exc:
            record["runs"][mode] = {"outcome": "runner_failure" if staged else "source_unavailable",
                                    "error": str(exc),
                                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        finally:
            scratch.cleanup()
        write_json(run_dir / "evaluation.json", record["runs"][mode])
    record["evaluation_outcome"], record["not_proven"] = decide_evaluation(record)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--keys", help="comma-separated release keys; omit for all Verilog/SystemVerilog cases")
    parser.add_argument("--discover", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--max-candidates", type=int, default=4)
    parser.add_argument("--guided", action="store_true", help="run a separate diagnostic with the native top")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.jobs < 1 or args.max_candidates < 1:
        parser.error("timeout, jobs and max-candidates must be positive")
    bench, output, discover = args.bench.resolve(), args.output.resolve(), args.discover.resolve()
    if output == discover or discover in output.parents:
        parser.error("output must be outside the Discover checkout")
    requested = set(args.keys.split(",")) if args.keys else None
    rows = cohort(bench, requested)
    release_keys = json.loads((bench / "config/release-selection-v1.3.json").read_text())["config_keys"]
    eligible_total = sum(native_hdl(json.loads((bench / "config/cores" / f"{key}.json").read_text()))
                         for key in release_keys)
    if eligible_total != 150:
        parser.error(f"release native Verilog/SystemVerilog cohort changed: {eligible_total} != 150")
    pins = [{k: r[k] for k in ("key", "revision", "source_tree_digest", "native_config_sha256")} for r in rows]
    identity = {"schema": SCHEMA, "selection_sha256": sha256(bench / "config/release-selection-v1.3.json"),
                "selection_schema_version": json.loads((bench / "config/release-selection-v1.3.json").read_text()).get("schema_version"),
                "bench_revision": git_revision(bench),
                "reference_schema_sha256": sha256(bench / "schema/core-config.schema.json"),
                "reference_project_sha256": sha256(bench / "pyproject.toml"),
                "frontend_versions": frontend_versions(),
                "discover_revision": git_revision(discover), "discover_tree_sha256": tree_digest(discover),
                "harness_sha256": sha256(Path(__file__)), "pins": pins,
                "timeout": args.timeout, "jobs": args.jobs,
                "max_candidates": args.max_candidates, "guided": args.guided,
                "mcp_assistance": "disabled", "agent_fallback": "disabled",
                "source_preparation": "pristine_git_checkout"}
    manifest_path = output / "manifest.json"
    snapshot = output / "discover_snapshot"
    if args.resume:
        if not manifest_path.is_file() or json.loads(manifest_path.read_text())["identity"] != identity:
            parser.error("resume requires the same selection, source revisions, Discover revision and options")
        if not snapshot.is_dir() or tree_digest(snapshot) != identity["discover_tree_sha256"]:
            parser.error("Discover code snapshot is missing or changed")
        manifest = json.loads(manifest_path.read_text())
    else:
        if manifest_path.exists():
            parser.error("output already has a manifest; use --resume or a new output directory")
        shutil.copytree(discover, snapshot,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        if tree_digest(snapshot) != identity["discover_tree_sha256"]:
            parser.error("Discover checkout changed while preparing the snapshot")
        manifest = {"identity": identity, "cases": {},
                    "equivalence_limit": "A validated Discover config passed Discover's gate. Top and file overlap are descriptive only; they do not establish RV-Bench simulation, synthesis, or configuration equivalence."}
        write_json(manifest_path, manifest)
    pending = [r for r in rows if r["key"] not in manifest["cases"]]
    for row in pending:
        old = output / "cases" / row["key"]
        if old.exists():
            archive = output / "incomplete" / f"{row['key']}-{time.time_ns()}"
            archive.parent.mkdir(parents=True, exist_ok=True)
            old.rename(archive)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(run_one, row, output, snapshot, args.timeout,
                               args.max_candidates, args.guided): row["key"] for row in pending}
        for future in as_completed(futures):
            key = futures[future]
            try:
                manifest["cases"][key] = future.result()
            except Exception as exc:
                manifest["cases"][key] = {"key": key, "runs": {"autonomous": {"outcome": "runner_failure", "error": str(exc)}}}
            write_json(manifest_path, manifest)
            print(f"{key}: {manifest['cases'][key]['runs']['autonomous']['outcome']}", flush=True)
    counts = Counter(case["runs"]["autonomous"]["outcome"] for case in manifest["cases"].values())
    assessments = Counter(case["runs"]["autonomous"].get("assessment", {}).get("assessment", "unassessed")
                          for case in manifest["cases"].values())
    evaluation_counts = Counter(case.get("evaluation_outcome", "runner_failure")
                                for case in manifest["cases"].values())
    strict_success_count = sum(
        case["runs"]["autonomous"].get("assessment", {}).get("strict_reference_match") is True
        for case in manifest["cases"].values())
    interim_accepted = sum(evaluation_counts.get(status, 0) for status in (
        "matching_top_validated", "matching_top_alternative_validated",
        "matching_top_failure_preserved"))
    reference_top_validated_count = sum(
        case["runs"]["autonomous"].get("outcome") == "validated"
        and case["runs"]["autonomous"].get("assessment", {}).get("top_match") is True
        for case in manifest["cases"].values())
    reference_top_candidate_validated_count = sum(
        case["runs"]["autonomous"].get("outcome") == "validated"
        and any(candidate.get("status") in {"compilation_success", "validated", "success"}
                for candidate in case["runs"]["autonomous"].get("assessment", {}).get(
                    "reference_candidate_artifacts", []))
        for case in manifest["cases"].values())
    summary = {"schema": SCHEMA, "release_count": 202, "eligible_count": eligible_total,
               "selected_count": len(rows),
               "completed_count": len(manifest["cases"]),
               "overall_denominator": 202, "eligible_denominator": eligible_total,
               "selected_denominator": len(rows),
               "overall_coverage": {"evaluated": len(manifest["cases"]), "denominator": 202},
               "eligible_coverage": {"evaluated": len(manifest["cases"]), "denominator": eligible_total},
               "strict_success_among_eligible": {"success": strict_success_count,
                                                 "denominator": eligible_total},
               "interim_acceptance": {"accepted": interim_accepted,
                                      "denominator": len(rows),
                                      "criterion": "validated reference top, or failed reference-top config preserved while another top validates"},
               "reference_top_validated_count": reference_top_validated_count,
               "reference_top_candidate_validated_count": reference_top_candidate_validated_count,
               "autonomous_outcomes": dict(sorted(counts.items())),
               "evaluation_outcomes": dict(sorted(evaluation_counts.items())),
               "comparison_metrics": comparison_metrics(manifest["cases"]),
               "assessments": dict(sorted(assessments.items())), "manifest": str(manifest_path),
               "equivalence_limit": manifest["equivalence_limit"]}
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0 if len(manifest["cases"]) == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
