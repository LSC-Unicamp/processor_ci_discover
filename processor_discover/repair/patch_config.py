"""Create and rematerialize a validated patch candidate as neutral core config.

The embedded patch is source preparation data. Its lint result does not imply
behavioral qualification or approval for production publication.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import argparse
import subprocess
import sys
import re
from contextlib import redirect_stdout
from pathlib import Path

from processor_ci_configuration_contracts import load_core, resolve_core_sources, load_repair_proposal

from processor_discover.repair.patch_workspace import apply_pinned_patch, source_tree_digest
from processor_discover.repair.patch_publication_preflight import (
    PreflightBlocked, _parent_invocation, _validate_invocation_outcome,
    _validate_parent_report, _validate_repair_result,
    _validate_revalidation_report,
)
from processor_discover.repair.revalidation import _gate
from processor_discover.reporting.neutral_output import project_neutral_core


def _checked_evidence(parent: dict, proposal: dict, replay: dict):
    parsed = load_repair_proposal(proposal)
    _validate_parent_report(parent, parsed)
    invocation = _parent_invocation(parent, parsed)
    _validate_revalidation_report(replay, parsed, invocation)
    touched = replay.get("touched_paths")
    before, after = replay.get("before_sha256"), replay.get("after_sha256")
    if (not isinstance(touched, list) or not touched or len(touched) != len(set(touched))
            or not isinstance(before, dict) or not isinstance(after, dict)
            or not set(before).issubset(touched) or set(after) != set(touched)
            or any(not isinstance(v, str) or len(v) != 64 for v in [*before.values(), *after.values()])
            or source_tree_digest(before) != replay["stable_identity"].get("before_tree_digest")
            or source_tree_digest(after) != replay["stable_identity"].get("after_tree_digest")):
        raise PreflightBlocked("invalid patch replay digests")
    if not _validate_invocation_outcome(replay):
        raise PreflightBlocked("patch replay did not validate")
    _validate_repair_result(replay, parsed, True)
    return parsed


def _apply(root: Path, scratch: Path, revision: str, diff: str, paths: list[str]):
    applied = apply_pinned_patch(
        root, "git:" + revision, diff, set(paths), scratch,
        max_patch_bytes=262144, max_source_bytes=64 * 1024 * 1024,
        max_source_files=10000, max_changed_files=32,
    )
    if applied.blocked_reason or applied.workspace is None:
        raise ValueError(applied.blocked_reason or "patch workspace unavailable")
    return applied


def _materialize_reviewed_external(config: dict, record: dict,
                                   source_root: Path, scratch_root: Path) -> Path:
    """Apply an independently approved upstream patch with exact source pins."""
    if (set(record) != {"kind", "review_status", "base_revision", "diff",
                        "diff_sha256", "allowed_paths", "touched_paths",
                        "before_sha256", "after_sha256", "selected_source_sha256",
                        "consumed_headers", "source_budget"}
            or record["review_status"] != "approved"
            or record["base_revision"] != config.get("source_revision")
            or not isinstance(record["diff"], str)
            or hashlib.sha256(record["diff"].encode("utf-8")).hexdigest() != record["diff_sha256"]):
        raise ValueError("invalid reviewed external patch record")
    allowed, touched = record["allowed_paths"], record["touched_paths"]
    before, after = record["before_sha256"], record["after_sha256"]
    selected, headers = record["selected_source_sha256"], record["consumed_headers"]
    budget = record["source_budget"]
    if (not isinstance(allowed, list) or not allowed
            or any(not isinstance(p, str) for p in allowed)
            or len(allowed) != len(set(allowed))
            or not isinstance(touched, list) or not touched
            or any(not isinstance(p, str) for p in touched)
            or len(touched) != len(set(touched)) or set(allowed) != set(touched)
            or not isinstance(before, dict) or not isinstance(after, dict)
            or not set(before).issubset(touched) or set(after) != set(touched)
            or not isinstance(selected, dict) or not selected
            or not isinstance(headers, list)
            or any(not isinstance(p, str) for p in headers)
            or len(headers) != len(set(headers))
            or not isinstance(budget, dict) or set(budget) != {"max_bytes", "max_files"}
            or type(budget["max_bytes"]) is not int or not 0 < budget["max_bytes"] <= 256 * 1024 * 1024
            or type(budget["max_files"]) is not int or not 0 < budget["max_files"] <= 10000
            or any(not isinstance(path, str) or not isinstance(digest, str)
                   or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                   for pins in (before, after, selected) for path, digest in pins.items())):
        raise ValueError("invalid reviewed external patch pins")
    applied = apply_pinned_patch(
        Path(source_root), "git:" + record["base_revision"], record["diff"],
        set(allowed), Path(scratch_root), max_patch_bytes=262144,
        max_source_bytes=budget["max_bytes"], max_source_files=budget["max_files"],
        max_changed_files=32,
    )
    if applied.blocked_reason or applied.workspace is None:
        raise ValueError(applied.blocked_reason or "reviewed patch workspace unavailable")
    try:
        if (list(applied.touched_paths) != touched
                or {p: applied.before_sha256[p] for p in touched if p in applied.before_sha256} != before
                or {p: applied.after_sha256[p] for p in touched if p in applied.after_sha256} != after):
            raise ValueError("reviewed external patch bytes differ")
        expected = set(headers)
        for stage in ("simulation", "asic", "fpga_metrics", "fpga_hardware"):
            sources = resolve_core_sources(config, stage=stage,
                                           source_root=applied.workspace)
            expected.update(sources["rtl_files"])
            expected.update(sources.get("source_files") or [])
        if set(selected) != expected:
            raise ValueError("reviewed selected source closure differs")
        for path, digest in selected.items():
            candidate = applied.workspace / path
            if (not isinstance(path, str) or not path or Path(path).is_absolute()
                    or ".." in Path(path).parts or candidate.is_symlink()
                    or not candidate.resolve().is_relative_to(applied.workspace)
                    or not candidate.is_file()
                    or hashlib.sha256(candidate.read_bytes()).hexdigest() != digest):
                raise ValueError("reviewed selected source byte pin differs")
        return applied.workspace
    except Exception:
        shutil.rmtree(applied.workspace)
        raise


def build_patch_config(parent: dict, proposal_doc: dict, replay: dict,
                       source_root: Path, scratch_root: Path) -> dict:
    """Build a candidate config only after the exact saved lint replay passes."""
    proposal = _checked_evidence(parent, proposal_doc, replay)
    from ..repair_cli import _pin, _candidate
    root = Path(source_root).resolve(strict=True)
    _pin(parent, root, proposal)
    candidate = _candidate(parent, proposal.candidate_id)
    gate = _gate(parent, candidate, proposal)
    applied = _apply(root, Path(scratch_root), proposal.source_revision,
                     proposal.action["diff"], proposal.action["allowed_paths"])
    try:
        before, after = applied.before_sha256, applied.after_sha256
        if (set(applied.touched_paths) != set(replay["touched_paths"])
                or {p: before[p] for p in applied.touched_paths if p in before} != replay["before_sha256"]
                or {p: after[p] for p in applied.touched_paths} != replay["after_sha256"]):
            raise ValueError("patch replay differs from clean source")
        for path, digest in parent["provenance"]["source_digests"].items():
            if before.get(path) != digest:
                raise ValueError("parent source input differs from clean source")
        key = parent["repo_name"]
        flags = [arg for arg in gate.argv[1:] if arg in ("--no-timing", "-Wno-fatal", "--sv")]
        defines = []
        for arg in gate.argv[1:]:
            if arg.startswith("-D"):
                defines.append(arg[2:])
        options = {"simulation": {"flags": {"verilator": flags}}}
        if defines:
            options["simulation"]["defines"] = defines
        effective = replay["stable_identity"].get("effective_inputs") if gate.filelist else None
        if gate.filelist and (not isinstance(effective, dict)
                              or effective.get("filelist") != gate.filelist
                              or effective.get("source_files") != gate.source_files):
            raise ValueError("filelist patch lacks validated input projection")
        flat = {
            "name": key, "folder": key,
            "repository": parent.get("repository_url") or "local-git:" + proposal.source_revision,
            "top_module": candidate["top_module"],
            "sim_files": effective["source_files"] if effective else gate.source_files,
            "include_dirs": effective["include_dirs"] if effective else gate.include_dirs,
        }
        config = project_neutral_core(flat, config_key=key, tool_options=options)
        config["source_revision"] = proposal.source_revision
        config["preparation"] = {"reviewed_patches": [{
            "kind": "validated_patch_candidate", "review_status": "pending",
            "base_revision": proposal.source_revision,
            "diff": proposal.action["diff"],
            "diff_sha256": hashlib.sha256(proposal.action["diff"].encode()).hexdigest(),
            "allowed_paths": proposal.action["allowed_paths"],
            "touched_paths": list(applied.touched_paths),
            "before_sha256": replay["before_sha256"],
            "after_sha256": replay["after_sha256"],
            "before_tree_digest": source_tree_digest(before),
            "after_tree_digest": source_tree_digest(after),
            "proposal_digest": proposal.proposal_digest,
            "parent_report_id": parent["report_id"],
            "revalidation_report_id": replay["report_id"],
            "validation_scope": "verilator_lint",
        }]}
        load_core(config)
        resolve_core_sources(config, stage="validation", source_root=applied.workspace)
        return config
    finally:
        shutil.rmtree(applied.workspace)


def materialize_patch_config(config: dict, source_root: Path, scratch_root: Path):
    """Apply an embedded patch to a clean checkout; caller removes workspace."""
    load_core(config)
    records = config.get("preparation", {}).get("reviewed_patches")
    if not isinstance(records, list) or len(records) != 1:
        raise ValueError("expected one embedded patch")
    record = records[0]
    if isinstance(record, dict) and record.get("kind") == "reviewed_external_patch":
        return _materialize_reviewed_external(config, record, source_root, scratch_root)
    if (record.get("kind") != "validated_patch_candidate"
            or record.get("base_revision") != config.get("source_revision")
            or record.get("review_status") not in ("pending", "approved")
            or record.get("validation_scope") != "verilator_lint"):
        raise ValueError("invalid embedded patch record")
    diff = record.get("diff")
    if not isinstance(diff, str) or hashlib.sha256(diff.encode()).hexdigest() != record.get("diff_sha256"):
        raise ValueError("embedded patch digest mismatch")
    applied = _apply(Path(source_root), Path(scratch_root), record["base_revision"],
                     diff, record["allowed_paths"])
    try:
        if (list(applied.touched_paths) != record["touched_paths"]
                or {p: applied.before_sha256[p] for p in applied.touched_paths
                    if p in applied.before_sha256} != record["before_sha256"]
                or {p: applied.after_sha256[p] for p in applied.touched_paths} != record["after_sha256"]
                or source_tree_digest(applied.before_sha256) != record["before_tree_digest"]
                or source_tree_digest(applied.after_sha256) != record["after_tree_digest"]):
            raise ValueError("embedded patch source digest mismatch")
        resolve_core_sources(config, stage="validation", source_root=applied.workspace)
        return applied.workspace
    except Exception:
        shutil.rmtree(applied.workspace)
        raise


def save_patch_config(config: dict, target: Path) -> Path:
    """Persist one candidate atomically without replacing a different result."""
    payload = (json.dumps(config, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    target = Path(target)
    if target.exists():
        if target.is_symlink() or target.read_bytes() != payload:
            raise ValueError("candidate config already exists with different bytes")
        return target
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def run_patch_config(config: dict, source_root: Path, scratch_root: Path,
                     output_dir: Path, *, timeout: float = 90) -> dict:
    """Apply candidate from pristine source, validate it, and rerun Discover."""
    if not 0 < timeout <= 300:
        raise ValueError("validation timeout must be within (0, 300] seconds")
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import generate_processor_config
    from ..runners.verilator_runner import _run as run_verilator

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    workspace = materialize_patch_config(config, source_root, scratch_root)
    try:
        sources = resolve_core_sources(config, stage="validation", source_root=workspace)
        files = [item["file"] if isinstance(item, dict) else item
                 for item in config["source_sets"]["files"]]
        stage = config.get("tool_options", {}).get("simulation", {})
        flags = stage.get("flags", {}).get("verilator", [])
        defines = stage.get("defines", [])
        cmd = ["verilator", "--lint-only", *flags,
               "--top-module", config["elaboration"]["top"],
               *["-I" + path for path in config["source_sets"].get("include_dirs", [])],
               *["-D" + item for item in defines], *files]
        gate_code, gate_log = run_verilator(cmd, str(workspace), timeout=timeout,
                                            source_files=files)
        (output_dir / "config-lint.log").write_text(gate_log[:1048576])
        if gate_code != 0:
            result = {"status": "config_lint_failed", "exit_code": gate_code,
                      "argv": cmd, "source_revision": config["source_revision"]}
        else:
            with redirect_stdout(sys.stderr):
                discovered = generate_processor_config(
                    config["repository"], str(output_dir / "discovery"),
                    local_repo=str(workspace), core_name=config["config_key"],
                    context=RunContext(repo_root=output_dir, max_candidates=6,
                                       run_timeout=timeout),
                    max_candidates=6, run_timeout=timeout,
                )
            result = {
                "status": "validated" if discovered.get("is_simulable")
                          and discovered.get("top_module") == config["elaboration"]["top"]
                          else "discovery_mismatch",
                "source_revision": config["source_revision"],
                "top_module": discovered.get("top_module"),
                "expected_top": config["elaboration"]["top"],
                "config_lint_argv": cmd, "config_lint_exit_code": gate_code,
                "discovered_sources": discovered.get("sim_files"),
                "configured_sources": files,
                "resolved_source_count": len(sources.get("rtl_files", files)),
            }
        (output_dir / "result.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        return result
    finally:
        shutil.rmtree(workspace)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate an embedded patch config from a clean checkout")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args(argv)
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        result = run_patch_config(config, args.source_root, args.scratch_root,
                                  args.output_dir, timeout=args.timeout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result = {"status": "blocked", "reason": str(exc)[:512]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "validated" else 1


if __name__ == "__main__":
    raise SystemExit(main())
