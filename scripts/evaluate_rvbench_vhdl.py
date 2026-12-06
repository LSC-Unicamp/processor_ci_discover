#!/usr/bin/env python3
"""Run deterministic Discover on RV-Bench's authored VHDL configurations.

Reference JSON is loaded by this evaluator, never passed to autonomous
Discover.  Saved configs and reports are compared after each run.  Validation
means GHDL compilation/elaboration, not simulation or behavioral equivalence.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import shutil
import subprocess

import evaluate_rvbench_hdl as base


SCHEMA = "rvbench-discover-vhdl-evaluation-v1"
VHDL_SUFFIXES = {".vhd", ".vhdl"}


def source_entry(entry: object) -> tuple[str, str | None] | None:
    if isinstance(entry, str):
        # A flat reference path does not assert an effective GHDL library.
        return (entry, None)
    if (isinstance(entry, dict) and isinstance(entry.get("file"), str)
            and isinstance(entry.get("library"), str)):
        return (entry["file"], entry["library"])
    return None


def vhdl_reference(config: dict) -> bool:
    files = config.get("files")
    if not isinstance(files, list) or not files:
        return False
    entries = [source_entry(item) for item in files]
    return (all(item is not None for item in entries)
            and any(Path(path).suffix.lower() in VHDL_SUFFIXES for path, _ in entries)
            and all(Path(path).suffix.lower() in VHDL_SUFFIXES for path, _ in entries))


def cohort(bench: Path, requested: set[str] | None = None) -> list[dict]:
    selection = json.loads((bench / "config/release-selection-v1.3.json").read_text())
    keys = selection["config_keys"]
    if len(keys) != 202 or len(set(keys)) != 202:
        raise ValueError("release selection must contain 202 distinct keys")
    if requested is not None and not requested <= set(keys):
        raise ValueError(f"unknown release keys: {sorted(requested - set(keys))}")
    rows = []
    for key in keys:
        path = bench / "config/cores" / f"{key}.json"
        native = json.loads(path.read_text())
        if not vhdl_reference(native) or (requested is not None and key not in requested):
            continue
        folder = native.get("folder", key)
        if not isinstance(folder, str) or folder in {"", ".", ".."} or Path(folder).name != folder:
            raise ValueError(f"{key}: unsafe source folder")
        source = bench / "cores" / folder
        if not source.is_dir():
            raise FileNotFoundError(f"{key}: missing source checkout")
        tree = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD^{tree}"],
                              text=True, capture_output=True, check=True).stdout.strip()
        origin = subprocess.run(["git", "-C", str(source), "remote", "get-url", "origin"],
                                text=True, capture_output=True)
        files = native["files"]
        patch_file = native.get("patch")
        if patch_file is not None:
            patch_path = (bench / patch_file).resolve()
            if not patch_path.is_relative_to(bench) or not patch_path.is_file():
                raise ValueError(f"{key}: unavailable or escaping benchmark patch")
            patch_sha256 = base.sha256(patch_path)
        else:
            patch_sha256 = None
        rows.append({
            "key": key, "native_config_sha256": base.sha256(path),
            "source": str(source), "revision": base.git_revision(source),
            "source_tree_digest": tree,
            "repository": origin.stdout.strip() if origin.returncode == 0 and origin.stdout.strip()
                          else source.as_uri(),
            "native_top": native.get("top_module"), "native_files": files,
            "native_params": native.get("parameters"),
            "native_sim_files": native.get("sim_files"),
            "native_defines": native.get("defines"),
            "native_flags": native.get("extra_flags"),
            "native_simulation_flags": native.get("simulation_extra_flags"),
            "native_language_version": native.get("language_version"),
            "native_include_dirs": native.get("include_dirs"),
            "preparation_required": bool(native.get("pre_script") or patch_file),
            "benchmark_patch": patch_file,
            "benchmark_patch_sha256": patch_sha256,
            "generated_files": [file for file in files
                                if not (source / source_entry(file)[0]).is_file()],
        })
    if requested is not None and {row["key"] for row in rows} != requested:
        raise ValueError(f"requested keys are not authored VHDL: {sorted(requested - {r['key'] for r in rows})}")
    return rows


def comparison(row: dict, run: dict) -> dict:
    result = run.get("result") or {}
    config_path = result.get("canonical_config_path")
    config = json.loads(Path(config_path).read_text()) if config_path and Path(config_path).is_file() else {}
    found = [source_entry(item) for item in (config.get("source_sets") or {}).get("files") or []]
    if any(item is None for item in found):
        found = []
    reference = [source_entry(item) for item in row["native_files"]]
    ref_paths = [path for path, _ in reference]
    found_paths = [path for path, _ in found]
    ref_count, found_count = Counter(ref_paths), Counter(found_paths)
    missing = list((ref_count - found_count).elements())
    extra = list((found_count - ref_count).elements())
    explicit_reference_libraries = [(path, library) for path, library in reference
                                    if library is not None]
    found_libraries = Counter(found)
    missing_library_bindings = list((Counter(explicit_reference_libraries) - found_libraries).elements())
    reference_top = row["native_top"]
    selected_top = (config.get("elaboration") or {}).get("top")
    report_path = result.get("report_path")
    report = json.loads(Path(report_path).read_text()) if report_path and Path(report_path).is_file() else {}
    candidates = [{"top": c.get("top_module"), "status": c.get("status"),
                   "candidate_id": c.get("candidate_id")}
                  for c in report.get("candidates", []) if isinstance(c, dict)]
    selected = next((c for c in report.get("candidates", [])
                     if c.get("candidate_id") == result.get("selected_candidate_id")), {})
    final_argv = next((i.get("argv") for i in reversed(selected.get("invocations") or [])
                       if i.get("exit_code") == 0), None)
    required_flags = row.get("native_flags") or []
    return {
        "reference_top": reference_top, "selected_top": selected_top,
        "top_match": (selected_top.lower() == reference_top.lower()
                      if isinstance(selected_top, str) and isinstance(reference_top, str) else None),
        "reference_top_candidates": [c for c in candidates if isinstance(reference_top, str)
                                     and isinstance(c["top"], str)
                                     and c["top"].lower() == reference_top.lower()],
        "all_candidates": candidates,
        "reference_sources": reference, "selected_sources": found,
        "reference_source_count": len(reference), "selected_source_count": len(found),
        "ordered_source_paths_match": found_paths == ref_paths if found else None,
        "explicit_reference_libraries_match": not missing_library_bindings if found else None,
        "source_library_multiset_match": not missing and not extra and not missing_library_bindings if found else None,
        "missing_reference_sources": missing, "extra_selected_sources": extra,
        "missing_explicit_library_bindings": missing_library_bindings,
        "reference_selected_parameters": row.get("native_params") or {},
        "discovered_selected_parameters": (config.get("design") or {}).get("selected_values") or {},
        "missing_reference_flags_in_final_job": [flag for flag in required_flags
                                                  if flag not in final_argv] if final_argv else None,
        "selected_final_argv": final_argv,
        "validation_level": result.get("validation_level"),
        "report_final_status": report.get("final_status"),
    }


def run_one(row: dict, output: Path, discover: Path, timeout: float,
            max_candidates: int, guided: bool) -> dict:
    record = base.run_one(row, output, discover, timeout, max_candidates, guided)
    record["benchmark_patch"] = row["benchmark_patch"]
    record["benchmark_patch_sha256"] = row["benchmark_patch_sha256"]
    for mode, run in record["runs"].items():
        if run.get("outcome") not in {"source_unavailable", "runner_failure"}:
            run["vhdl_comparison"] = comparison(row, run)
        base.write_json(output / "cases" / row["key"] / mode / "evaluation.json", run)
    auto = record["runs"].get("autonomous", {})
    cmp = auto.get("vhdl_comparison") or {}
    if auto.get("outcome") == "validated" and cmp.get("top_match") is True:
        record["evaluation_outcome"] = "matching_top_validated"
    elif auto.get("outcome") == "validated" and any(
            c["status"] in {"success", "validated", "compilation_success"}
            for c in cmp.get("reference_top_candidates", [])):
        record["evaluation_outcome"] = "matching_top_alternative_validated"
    elif auto.get("outcome") == "timeout":
        record["evaluation_outcome"] = "timeout"
    elif row["generated_files"]:
        record["evaluation_outcome"] = "preparation_dependent"
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--discover", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--keys", help="comma-separated VHDL release keys; default: all")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--max-candidates", type=int, default=4)
    parser.add_argument("--guided", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.timeout <= 0 or args.jobs < 1 or args.max_candidates < 1:
        parser.error("timeout, jobs and max-candidates must be positive")
    bench, output, discover = args.bench.resolve(), args.output.resolve(), args.discover.resolve()
    if discover == output or discover in output.parents:
        parser.error("output must be outside Discover checkout")
    requested = set(args.keys.split(",")) if args.keys else None
    rows = cohort(bench, requested)
    all_rows = cohort(bench)
    identity = {
        "schema": SCHEMA, "bench_revision": base.git_revision(bench),
        "release_selection_sha256": base.sha256(bench / "config/release-selection-v1.3.json"),
        "discover_revision": base.git_revision(discover),
        "discover_tree_sha256": base.tree_digest(discover),
        "harness_sha256": base.sha256(Path(__file__)),
        "frontend_versions": base.frontend_versions(),
        "selected_pins": [{key: row[key] for key in ("key", "revision", "source_tree_digest", "native_config_sha256", "benchmark_patch_sha256")}
                          for row in rows],
        "timeout": args.timeout, "jobs": args.jobs,
        "max_candidates": args.max_candidates, "guided": args.guided,
        "mcp_assistance": "disabled", "agent_fallback": "disabled",
        "source_preparation": "pristine_git_checkout",
    }
    manifest_path, snapshot = output / "manifest.json", output / "discover_snapshot"
    if args.resume:
        if not manifest_path.is_file() or json.loads(manifest_path.read_text())["identity"] != identity:
            parser.error("resume identity differs")
        if not snapshot.is_dir() or base.tree_digest(snapshot) != identity["discover_tree_sha256"]:
            parser.error("Discover snapshot changed")
        manifest = json.loads(manifest_path.read_text())
    else:
        if manifest_path.exists():
            parser.error("output exists; use --resume or a new directory")
        shutil.copytree(discover, snapshot, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        if base.tree_digest(snapshot) != identity["discover_tree_sha256"]:
            parser.error("Discover changed during snapshot")
        manifest = {"identity": identity, "cases": {}}
        base.write_json(manifest_path, manifest)
    pending = [row for row in rows if row["key"] not in manifest["cases"]]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(run_one, row, output, snapshot, args.timeout,
                               args.max_candidates, args.guided): row["key"] for row in pending}
        for future in as_completed(futures):
            key = futures[future]
            try:
                manifest["cases"][key] = future.result()
            except Exception as exc:
                manifest["cases"][key] = {"key": key, "runs": {"autonomous": {"outcome": "runner_failure", "error": str(exc)}}}
            base.write_json(manifest_path, manifest)
            print(key, manifest["cases"][key]["runs"]["autonomous"]["outcome"], flush=True)
    counts = Counter(case.get("evaluation_outcome", "runner_failure") for case in manifest["cases"].values())
    summary = {"schema": SCHEMA, "release_count": 202, "vhdl_count": len(all_rows),
               "selected_count": len(rows), "completed_count": len(manifest["cases"]),
               "outcomes": dict(counts),
               "top_match_count": sum(case.get("runs", {}).get("autonomous", {}).get("vhdl_comparison", {}).get("top_match") is True
                                      for case in manifest["cases"].values()),
               "source_library_multiset_match_count": sum(case.get("runs", {}).get("autonomous", {}).get("vhdl_comparison", {}).get("source_library_multiset_match") is True
                                                        for case in manifest["cases"].values()),
               "mcp_assistance": "disabled"}
    base.write_json(output / "summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
