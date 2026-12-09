#!/usr/bin/env python3
"""Evaluate deterministic Discover on RV-Bench's Scala-source configurations.

The benchmark's generator recipe, top, generated file list and selected
parameters are comparison inputs only. Discover receives a pristine source
checkout and no MCP or agent assistance.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import evaluate_rvbench_hdl as base


SCHEMA = "rvbench-discover-scala-evaluation-v1"


def _paths(entries: object) -> list[str]:
    if not isinstance(entries, list):
        return []
    return [item if isinstance(item, str) else item["file"]
            for item in entries if isinstance(item, str)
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
        if not any(Path(path).suffix.lower() == ".scala" for path in authored):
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
        committed_files = set(subprocess.run(
            ["git", "-C", str(source), "ls-tree", "-r", "-z", "--name-only", revision],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", errors="surrogateescape").split("\0"))
        origin = subprocess.run(["git", "-C", str(source), "remote", "get-url", "origin"],
                                text=True, capture_output=True)
        native_files = _paths(native.get("files"))
        patch_file = native.get("patch")
        patch_path = (bench / patch_file).resolve() if isinstance(patch_file, str) else None
        if patch_path is not None and (not patch_path.is_relative_to(bench) or not patch_path.is_file()):
            raise ValueError(f"{key}: invalid benchmark patch")
        recipe = native.get("pre_script")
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
            "authored_scala_files": [path for path in authored if Path(path).suffix.lower() == ".scala"],
            "missing_authored_scala_files": [path for path in authored
                                              if Path(path).suffix.lower() == ".scala"
                                              and path not in committed_files],
            "generated_files": [path for path in native_files if path not in committed_files],
            "preparation_required": bool(recipe or patch_file),
            "generator_recipe_sha256": hashlib.sha256(recipe.encode()).hexdigest()
                                       if isinstance(recipe, str) else None,
            "benchmark_patch_sha256": base.sha256(patch_path) if patch_path else None,
            "benchmark_patch_path": str(patch_path) if patch_path else None,
        })
    if requested is not None and {row["key"] for row in rows} != requested:
        raise ValueError(f"requested keys are not Scala-source configurations: {sorted(requested - {r['key'] for r in rows})}")
    return rows


def pinned_generator_tools(bench: Path, key: str) -> dict:
    """Select host tools and the existing offline mirror, without a generator recipe."""
    toolchain = bench / "toolchain"
    maps = {name: json.loads((bench / "config/generators" / f"{name}.json").read_text())["configurations"]
            for name in ("sbt", "mill", "firtool")}
    selected = [(name, maps[name][key]) for name in ("sbt", "mill") if key in maps[name]]
    if len(selected) != 1:
        raise ValueError(f"{key}: no unique pinned host generator tool")
    kind, entry = selected[0]
    artifact_key = Path(entry["artifact_lock"]).stem
    mirrors = list((bench / "work/_generator_artifacts" / artifact_key).glob("*/repo.maven.apache.org/maven2"))
    if len(mirrors) != 1:
        raise ValueError(f"{key}: no unique offline Maven mirror")
    mirror = mirrors[0]
    java_home = (toolchain / "jdk8" if key in {"mr1", "SiFive_Freedom_E310"}
                 else toolchain / "jdk-17.0.20.1+1")
    paths = {"java": java_home / "bin/java", "make": Path("/usr/bin/make")}
    paths[kind] = (toolchain / "sbt-launcher/bin/sbt" if kind == "sbt"
                   else toolchain / f"mill-{entry['version']}" / "mill")
    if key in maps["firtool"]:
        paths["firtool"] = toolchain / f"firtool-{maps['firtool'][key]['version']}" / "bin/firtool"
    for name, path in paths.items():
        if not path.is_file():
            raise FileNotFoundError(f"{key}: pinned {name} unavailable: {path}")
    repositories = mirror.parents[1] / "sbt.repositories"
    return {"executables": {name: {"path": str(path.resolve()), "sha256": base.sha256(path)}
                            for name, path in paths.items()},
            "java_home": str(java_home.resolve()), "maven_repository": mirror.resolve().as_uri(),
            "sbt_repositories": str(repositories.resolve()) if kind == "sbt" and repositories.is_file() else None,
            "sbt_version": entry["version"] if kind == "sbt" else None}


def run_one(row: dict, output: Path, discover: Path, timeout: float,
            max_candidates: int, guided: bool, prepared: bool = False) -> dict:
    extra = []
    patch = None
    if prepared:
        tools = row.get("pinned_generator_tools")
        if tools is None:
            return {"key": row["key"], "evaluation_outcome": "frontend_or_environment_limitation",
                    "runs": {"autonomous": {"outcome": "tool_preflight_unavailable",
                                            "error": row.get("tool_preflight_error")}}}
        tools = json.loads(json.dumps(tools))
        if tools["sbt_repositories"]:
            original = Path(tools["sbt_repositories"])
            repository_text = original.read_text()
            old_prefix = "file:///mnt/rvbench/"
            if old_prefix in repository_text:
                bench_root = Path(row["source"]).parents[1]
                repository_text = repository_text.replace(old_prefix, bench_root.as_uri() + "/")
                normalized = output / "cases" / row["key"] / "sbt.repositories"
                normalized.parent.mkdir(parents=True, exist_ok=True)
                normalized.write_text(repository_text)
                tools["sbt_repositories"] = str(normalized)
        tool_file = output / "cases" / row["key"] / "generator-tools.json"
        base.write_json(tool_file, tools)
        extra = ["--generator-tools", str(tool_file)]
        patch = Path(row["benchmark_patch_path"]) if row["benchmark_patch_path"] else None
    record = base.run_one(row, output, discover, timeout, max_candidates, guided,
                          extra_cli_args=extra, source_patch=patch,
                          stage_local_submodules=prepared,
                          recurse_submodules_if_suffix=".scala")
    record["authored_scala_files"] = row["authored_scala_files"]
    record["missing_authored_scala_files"] = row["missing_authored_scala_files"]
    record["generator_recipe_sha256"] = row["generator_recipe_sha256"]
    record["benchmark_patch_sha256"] = row["benchmark_patch_sha256"]
    record["source_preparation"] = "benchmark_patch_applied" if patch else "pristine_git_checkout"
    auto = record["runs"].get("autonomous", {})
    assessment = auto.get("assessment") or {}
    if auto.get("outcome") == "validated":
        reference = assessment.get("reference_candidate_artifacts") or []
        alternative = any(item.get("status") == "compilation_success" and item.get("saved_config")
                          for item in reference)
        record["evaluation_outcome"] = ("matching_top_validated" if assessment.get("top_match") is True
                                        else "matching_top_alternative_validated" if alternative
                                        else "different_top_validated")
    elif auto.get("outcome") == "timeout":
        record["evaluation_outcome"] = "timeout"
    elif auto.get("outcome") == "runner_failure":
        record["evaluation_outcome"] = "runner_failure"
    elif row["generated_files"] or row["preparation_required"]:
        record["evaluation_outcome"] = "preparation_dependent_pending_audit"
    else:
        record["evaluation_outcome"] = "partial"
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bench", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--discover", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--keys", help="comma-separated Scala-source release keys; default: all")
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--max-candidates", type=int, default=4)
    parser.add_argument("--guided", action="store_true")
    parser.add_argument("--pinned-generator-tools", action="store_true",
                        help="host-provision offline tools and apply declared benchmark patches")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.timeout <= 0 or args.jobs < 1 or args.max_candidates < 1:
        parser.error("timeout, jobs and max-candidates must be positive")
    bench, output, discover = args.bench.resolve(), args.output.resolve(), args.discover.resolve()
    if discover == output or discover in output.parents:
        parser.error("output must be outside Discover")
    requested = set(args.keys.split(",")) if args.keys else None
    rows = cohort(bench, requested)
    all_rows = cohort(bench)
    if args.pinned_generator_tools:
        for row in rows:
            try:
                row["pinned_generator_tools"] = pinned_generator_tools(bench, row["key"])
            except (OSError, ValueError, KeyError) as exc:
                row["tool_preflight_error"] = str(exc)
    identity = {
        "schema": SCHEMA,
        "bench_revision": base.git_revision(bench),
        "release_selection_sha256": base.sha256(bench / "config/release-selection-v1.3.json"),
        "discover_revision": base.git_revision(discover),
        "discover_tree_sha256": base.tree_digest(discover),
        "harness_sha256": base.sha256(Path(__file__)),
        "frontend_versions": base.frontend_versions(),
        "selected_pins": [{key: row[key] for key in
                           ("key", "revision", "source_tree_digest", "native_config_sha256",
                            "generator_recipe_sha256", "benchmark_patch_sha256")}
                          for row in rows],
        "timeout": args.timeout, "jobs": args.jobs,
        "max_candidates": args.max_candidates, "guided": args.guided,
        "mcp_assistance": "disabled", "agent_fallback": "disabled",
        "source_preparation": "declared_benchmark_patch_if_any" if args.pinned_generator_tools else "pristine_git_checkout",
        "pinned_generator_tools": args.pinned_generator_tools,
        "generator_tool_inputs": {row["key"]: row.get("pinned_generator_tools", row.get("tool_preflight_error"))
                                  for row in rows} if args.pinned_generator_tools else {},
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
        manifest = {"identity": identity, "cases": {},
                    "equivalence_limit": "A successful generated RTL job proves the recorded compilation gate, not processor behavior or arbitrary benchmark preset equivalence."}
        base.write_json(manifest_path, manifest)
    pending = [row for row in rows if row["key"] not in manifest["cases"]]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(run_one, row, output, snapshot, args.timeout,
                               args.max_candidates, args.guided, args.pinned_generator_tools): row["key"] for row in pending}
        for future in as_completed(futures):
            key = futures[future]
            try:
                manifest["cases"][key] = future.result()
            except Exception as exc:
                manifest["cases"][key] = {"key": key, "runs": {"autonomous": {"outcome": "runner_failure", "error": str(exc)}}}
            base.write_json(manifest_path, manifest)
            print(key, manifest["cases"][key]["runs"]["autonomous"]["outcome"], flush=True)
    outcomes = Counter(case.get("evaluation_outcome", "runner_failure") for case in manifest["cases"].values())
    summary = {"schema": SCHEMA, "release_count": 202, "scala_source_count": len(all_rows),
               "selected_count": len(rows), "completed_count": len(manifest["cases"]),
               "outcomes": dict(outcomes), "mcp_assistance": "disabled"}
    base.write_json(output / "summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
