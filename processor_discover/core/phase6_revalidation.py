"""One-proposal, one-gate replay of a pinned failed Verilator candidate.

This deliberately supports only a parent candidate with one recorded lint
invocation. Incremental searches and generated inputs need a richer replay
interface; guessing their final command would change the validation gate.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

from processor_ci_configuration_contracts import load_repair_proposal, make_repair_result

from ..repair_cli import MAX_REPORT, MAX_PROPOSAL, RepairInputError, _bounded_json, _candidate, _pin
from ..runners.verilator_runner import _run as run_verilator
from .patch_workspace import apply_pinned_patch, source_tree_digest


class RevalidationBlocked(ValueError):
    """The parent report cannot establish the exact replay gate."""


def _gate(report: dict, candidate: dict, proposal) -> list[str]:
    if proposal.gate.get("stage") not in ("lint", "verilator_lint"):
        raise RevalidationBlocked("unsupported proposal gate stage")
    invocations = candidate.get("invocations")
    if not isinstance(invocations, list) or len(invocations) != 1:
        raise RevalidationBlocked("parent needs exactly one recorded RTL validation invocation")
    invocation = invocations[0]
    if not isinstance(invocation, dict) or invocation.get("command") != "verilator" or invocation.get("outcome") != "failure":
        raise RevalidationBlocked("parent invocation is not a failed Verilator gate")
    argv = invocation.get("argv")
    if (not isinstance(argv, list) or not argv or argv[0] != "verilator"
            or "--lint-only" not in argv or any(not isinstance(a, str) or not a or "\x00" in a for a in argv)):
        raise RevalidationBlocked("parent Verilator argv unavailable or incompatible")
    if invocation.get("cwd") not in (None, "", str(report.get("repo_root", ""))):
        raise RevalidationBlocked("parent gate requires an unrecorded working-directory mapping")
    # Only relative source and include paths can be moved into the disposable copy.
    source_files = invocation.get("source_files") or invocation.get("input_files")
    if not isinstance(source_files, list) or not source_files:
        raise RevalidationBlocked("parent gate lacks source file evidence")
    for path in source_files:
        if (not isinstance(path, str) or not path or path.startswith("/")
                or "\\" in path or "\x00" in path
                or any(part in ("", ".", "..") for part in path.split("/"))):
            raise RevalidationBlocked("parent gate has nonportable source paths")
    recorded_sources = []
    index = 1
    while index < len(argv):
        token = argv[index]
        if token in ("--lint-only", "--no-timing", "-Wno-fatal", "--sv"):
            index += 1
            continue
        if token == "--top-module":
            if index + 1 >= len(argv) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", argv[index + 1]):
                raise RevalidationBlocked("parent gate has invalid top-module operand")
            index += 2
            continue
        if token.startswith("-I") and len(token) > 2:
            include = token[2:]
            if (include.startswith("/") or "\\" in include or "\x00" in include
                    or any(part in ("", ".", "..") for part in include.split("/"))):
                raise RevalidationBlocked("parent gate has nonportable include path")
            index += 1
            continue
        if token.startswith("-D") and re.fullmatch(r"-D[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_]+)?", token):
            index += 1
            continue
        if token in source_files:
            recorded_sources.append(token)
            index += 1
            continue
        raise RevalidationBlocked("parent gate has unreviewed or non-lint arguments")
    if recorded_sources != source_files:
        raise RevalidationBlocked("parent source snapshot differs from argv")
    return argv


def revalidate_patch(*, report_path: Path, proposal_path: Path, source_root: Path,
                     scratch_root: Path, output_path: Path, timeout: float = 30) -> dict:
    """Write a bounded revalidation report and return it; never publish config.

    The parent report must contain one failed, fully recorded Verilator lint
    invocation. ``raw_diagnostic``, ``invocation.raw_log``, and the runner's
    ``invocation_id``/``replay_fingerprint`` may contain disposable paths and
    are volatile. ``report_id`` and ``stable_invocation_id`` exclude them.
    """
    if not 0 < timeout <= 300:
        raise RevalidationBlocked("timeout must be within (0, 300] seconds")
    report = _bounded_json(Path(report_path), MAX_REPORT)
    proposal = load_repair_proposal(_bounded_json(Path(proposal_path), MAX_PROPOSAL))
    if proposal.action_type != "patch" or report.get("final_status") != "no_success":
        raise RevalidationBlocked("expected a patch against a failed parent report")
    if not isinstance(report.get("report_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", report["report_id"]):
        raise RevalidationBlocked("incompatible parent report ID")
    if not isinstance(report.get("report_schema_version"), str):
        raise RevalidationBlocked("parent report schema unavailable")
    if report.get("core_input_digest") and proposal.input_digests.get("config") != report["core_input_digest"]:
        raise RevalidationBlocked("config digest pin missing or changed")
    root = Path(source_root).resolve(strict=True)
    output_path = Path(output_path)
    if (output_path.is_symlink() or output_path.exists()
            or output_path.resolve().is_relative_to(root)):
        raise RevalidationBlocked("report output must be new and outside pinned source")
    _pin(report, root, proposal)
    candidate = _candidate(report, proposal.candidate_id)
    if candidate.get("status") != "failure":
        raise RevalidationBlocked("parent candidate is not failed")
    argv = _gate(report, candidate, proposal)
    if not shutil.which("verilator"):
        raise RevalidationBlocked("parent validation gate unavailable: verilator")
    expected_version = report.get("tool_versions", {}).get("verilator")
    if not isinstance(expected_version, str) or expected_version == "unavailable":
        raise RevalidationBlocked("parent Verilator version unavailable")
    actual_version = subprocess.run(["verilator", "--version"], capture_output=True,
                                    text=True, timeout=5, check=True).stdout.strip()
    if actual_version != expected_version:
        raise RevalidationBlocked("parent Verilator version changed")
    applied = apply_pinned_patch(
        root, "git:" + proposal.source_revision, proposal.action["diff"],
        set(proposal.action["allowed_paths"]), Path(scratch_root),
        max_patch_bytes=262144, max_source_bytes=64 * 1024 * 1024,
        max_source_files=10000, max_changed_files=32,
    )
    if applied.blocked_reason:
        raise RevalidationBlocked(applied.blocked_reason)
    try:
        assert applied.workspace is not None
        records = []
        rc, raw_log = run_verilator(argv, str(applied.workspace), timeout=timeout,
                                    invocations=records, source_files=list(candidate["invocations"][0].get("source_files") or candidate["invocations"][0]["input_files"]))
        if len(records) != 1:
            raise RevalidationBlocked("validation gate did not record exactly one invocation")
        invocation = records[0].to_dict()
        success = rc == 0 and invocation["outcome"] == "success"
        stable = {
            "parent_report_id": report["report_id"], "parent_candidate_id": proposal.candidate_id,
            "proposal_digest": proposal.proposal_digest, "source_revision": proposal.source_revision,
            "config_digest": proposal.input_digests.get("config"), "argv": argv,
            "before_tree_digest": source_tree_digest(applied.before_sha256),
            "after_tree_digest": source_tree_digest(applied.after_sha256),
            "outcome": invocation["outcome"], "exit_code": invocation["exit_code"],
        }
        identity = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        stable_invocation_id = hashlib.sha256((identity + ":verilator:1").encode()).hexdigest()
        result = make_repair_result(proposal, outcome="validated" if success else "rejected",
                                    risk_class="unknown", validation_level="deterministic" if success else "none",
                                    new_report_id=identity)
        new_report = {
            "kind": "phase6-patch-revalidation", "schema_version": "1.0.0", "report_id": identity,
            "stable_identity": stable, "repair_result": result.raw, "usable_config": None,
            "touched_paths": list(applied.touched_paths), "before_sha256": applied.before_sha256,
            "after_sha256": applied.after_sha256, "parent_invocation_id": candidate["invocations"][0].get("invocation_id"),
            "stable_invocation_id": stable_invocation_id,
            "invocation": invocation, "raw_diagnostic": raw_log,
        }
        Path(output_path).write_text(json.dumps(new_report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return new_report
    finally:
        if applied.workspace is not None:
            shutil.rmtree(applied.workspace)
