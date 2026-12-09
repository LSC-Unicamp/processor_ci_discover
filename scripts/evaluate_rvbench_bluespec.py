#!/usr/bin/env python3
"""Evaluate the release Bluespec configurations without reference-guided discovery.

RV-Bench inputs select cases and support comparison after Discover exits. The
source checkout given to Discover contains no reference top, flags or recipe.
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
import subprocess

import evaluate_rvbench_hdl as base


SCHEMA = "rvbench-discover-bluespec-evaluation-v1"


def _paths(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item if isinstance(item, str) else item["file"]
            for item in value if isinstance(item, str)
            or isinstance(item, dict) and isinstance(item.get("file"), str)]


def cohort(bench: Path, requested: set[str] | None = None) -> list[dict]:
    keys = json.loads((bench / "config/release-selection-v1.3.json").read_text())["config_keys"]
    if len(keys) != 202 or len(set(keys)) != 202:
        raise ValueError("expected 202 distinct release configurations")
    if requested is not None and not requested <= set(keys):
        raise ValueError(f"unknown release keys: {sorted(requested - set(keys))}")
    rows = []
    for key in keys:
        config_path = bench / "config/cores" / f"{key}.json"
        native = json.loads(config_path.read_text())
        authored = _paths(native.get("source_files"))
        if not any(Path(path).suffix.lower() == ".bsv" for path in authored):
            continue
        if requested is not None and key not in requested:
            continue
        folder = native.get("folder", key)
        if not isinstance(folder, str) or folder in {"", ".", ".."} or Path(folder).name != folder:
            raise ValueError(f"{key}: unsafe source folder")
        source = bench / "cores" / folder
        if not source.is_dir():
            raise FileNotFoundError(f"{key}: missing source checkout")
        revision = base.git_revision(source)
        tree = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD^{tree}"],
                              text=True, capture_output=True, check=True).stdout.strip()
        committed = set(subprocess.run(
            ["git", "-C", str(source), "ls-tree", "-r", "-z", "--name-only", revision],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", errors="surrogateescape").split("\0"))
        origin = subprocess.run(["git", "-C", str(source), "remote", "get-url", "origin"],
                                text=True, capture_output=True)
        native_files = _paths(native.get("files"))
        rows.append({
            "key": key, "source": str(source), "revision": revision,
            "source_tree_digest": tree,
            "repository": origin.stdout.strip() if origin.returncode == 0 and origin.stdout.strip()
                          else source.as_uri(),
            "native_config_sha256": base.sha256(config_path),
            "native_top": native.get("top_module"),
            "native_files": native_files,
            "native_params": native.get("parameters"),
            "native_sim_files": native.get("sim_files"),
            "native_defines": native.get("defines"),
            "native_flags": native.get("extra_flags"),
            "native_simulation_flags": native.get("simulation_extra_flags"),
            "native_language_version": native.get("language_version"),
            "native_include_dirs": native.get("include_dirs"),
            "authored_bsv_files": [path for path in authored if Path(path).suffix.lower() == ".bsv"],
            "missing_authored_bsv_files": [path for path in authored
                                           if Path(path).suffix.lower() == ".bsv" and path not in committed],
            "generated_files": [path for path in native_files if path not in committed],
            "preparation_required": bool(native.get("pre_script") or native.get("patch")),
            "reference_recipe_sha256": (hashlib.sha256(native["pre_script"].encode()).hexdigest()
                                        if isinstance(native.get("pre_script"), str) else None),
        })
    if requested is not None and {row["key"] for row in rows} != requested:
        raise ValueError(f"requested keys are not Bluespec-source configurations: {sorted(requested - {r['key'] for r in rows})}")
    return rows


def run_one(row: dict, output: Path, snapshot: Path, timeout: float,
            max_candidates: int, guided: bool, selection: dict | None = None) -> dict:
    extra = None
    if selection is not None:
        input_path = output / "cases" / row["key"] / "bsc-selection.json"
        input_path.parent.mkdir(parents=True, exist_ok=True)
        base.write_json(input_path, selection)
        extra = ["--bsc-selection", str(input_path)]
    record = base.run_one(row, output, snapshot, timeout, max_candidates, guided,
                          extra_cli_args=extra)
    record["authored_bsv_files"] = row["authored_bsv_files"]
    record["missing_authored_bsv_files"] = row["missing_authored_bsv_files"]
    record["reference_recipe_sha256"] = row["reference_recipe_sha256"]
    record["source_preparation"] = "pristine_git_checkout"
    auto = record["runs"].get("autonomous", {})
    assessment = auto.get("assessment") or {}
    if auto.get("outcome") == "validated":
        alternatives = assessment.get("reference_candidate_artifacts") or []
        matching_alternative = any(item.get("status") == "compilation_success"
                                   and item.get("saved_config") for item in alternatives)
        record["evaluation_outcome"] = ("matching_top_validated" if assessment.get("top_match") is True
                                        else "matching_top_alternative_validated" if matching_alternative
                                        else "different_top_validated")
    elif auto.get("outcome") == "timeout":
        record["evaluation_outcome"] = "timeout"
    elif auto.get("outcome") == "runner_failure":
        record["evaluation_outcome"] = "runner_failure"
    else:
        record["evaluation_outcome"] = "requires_root_cause_audit"
    if selection is not None:
        record["variant_selection_mode"] = "explicit_guided_bsc_selection"
        record["evaluation_outcome"] = "guided_variant_" + record["evaluation_outcome"]
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--discover", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--keys", help="comma-separated Bluespec release keys; default: all")
    parser.add_argument("--bsc", type=Path, help="host-provisioned BSC executable")
    parser.add_argument("--selection-map", type=Path,
                        help="explicit per-key BSC selections; outcomes are guided variants")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--max-candidates", type=int, default=3)
    parser.add_argument("--guided", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.timeout <= 0 or args.jobs < 1 or args.max_candidates < 1:
        parser.error("timeout, jobs and max-candidates must be positive")
    bench, output, discover = args.bench.resolve(), args.output.resolve(), args.discover.resolve()
    if discover == output or discover in output.parents:
        parser.error("output must be outside Discover")
    bsc = (args.bsc or bench / "toolchain/bsc/bin/bsc").resolve(strict=True)
    if not bsc.is_file() or not os.access(bsc, os.X_OK):
        parser.error("BSC executable unavailable")
    version = subprocess.run([str(bsc), "-v"], capture_output=True, text=True, timeout=10)
    version_lines = (version.stdout + version.stderr).splitlines()
    if version.returncode != 0 or not version_lines:
        parser.error("selected BSC executable cannot report its version")
    frontend_versions = base.frontend_versions()
    frontend_versions["bsc"] = version_lines[0]
    requested = set(args.keys.split(",")) if args.keys else None
    rows = cohort(bench, requested)
    all_rows = cohort(bench)
    selections = None
    if args.selection_map:
        selections = json.loads(args.selection_map.read_text())
        if not isinstance(selections, dict) or not {row["key"] for row in rows} <= set(selections):
            parser.error("selection map must contain every selected Bluespec key")
        selections = {row["key"]: selections[row["key"]] for row in rows}
    identity = {
        "schema": SCHEMA,
        "bench_revision": base.git_revision(bench),
        "release_selection_sha256": base.sha256(bench / "config/release-selection-v1.3.json"),
        "discover_revision": base.git_revision(discover),
        "discover_tree_sha256": base.tree_digest(discover),
        "harness_sha256": base.sha256(Path(__file__)),
        "frontend_versions": frontend_versions,
        "bsc_executable": str(bsc), "bsc_sha256": base.sha256(bsc),
        "selected_pins": [{key: row[key] for key in
                           ("key", "revision", "source_tree_digest", "native_config_sha256",
                            "reference_recipe_sha256")} for row in rows],
        "timeout": args.timeout, "jobs": args.jobs,
        "max_candidates": args.max_candidates, "guided": args.guided,
        "mcp_assistance": "disabled", "agent_fallback": "disabled",
        "source_preparation": "pristine_git_checkout",
        "variant_selection_mode": "explicit_guided_bsc_selection" if selections is not None else "none",
        "selection_map_sha256": base.sha256(args.selection_map) if args.selection_map else None,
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
            parser.error("output exists; use --resume or choose a new directory")
        shutil.copytree(discover, snapshot, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
        if base.tree_digest(snapshot) != identity["discover_tree_sha256"]:
            parser.error("Discover changed during snapshot")
        manifest = {"identity": identity, "cases": {},
                    "equivalence_limit": "A matching BSC top and lint gate do not prove the benchmark's selected preprocessor variant or behavior."}
        base.write_json(manifest_path, manifest)
    os.environ["DISCOVER_BSC_EXECUTABLE"] = str(bsc)
    pending = [row for row in rows if row["key"] not in manifest["cases"]]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(run_one, row, output, snapshot, args.timeout,
                               args.max_candidates, args.guided,
                               selections[row["key"]] if selections is not None else None): row["key"]
                   for row in pending}
        for future in as_completed(futures):
            key = futures[future]
            try:
                manifest["cases"][key] = future.result()
            except Exception as exc:
                manifest["cases"][key] = {"key": key, "evaluation_outcome": "runner_failure",
                                           "runs": {"autonomous": {"outcome": "runner_failure", "error": str(exc)}}}
            base.write_json(manifest_path, manifest)
            print(key, manifest["cases"][key]["runs"]["autonomous"]["outcome"], flush=True)
    outcomes = Counter(case.get("evaluation_outcome", "runner_failure") for case in manifest["cases"].values())
    summary = {"schema": SCHEMA, "release_count": 202, "bluespec_source_count": len(all_rows),
               "selected_count": len(rows), "completed_count": len(manifest["cases"]),
               "outcomes": dict(outcomes), "mcp_assistance": "disabled"}
    base.write_json(output / "summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
