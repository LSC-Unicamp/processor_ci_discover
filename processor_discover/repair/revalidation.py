"""One-proposal, one-gate replay of a pinned failed Verilator candidate.

This deliberately supports only a parent candidate with one recorded lint
invocation. A filelist gate accepts one final ``-f`` operand and repairs one
literal include directory while keeping the ordered HDL inputs pinned.
Incremental searches and generated inputs need a richer replay interface.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from processor_ci_configuration_contracts import load_repair_proposal, make_repair_result

from ..repair_cli import MAX_PROPOSAL, MAX_REPORT, _bounded_json, _candidate, _pin, _source_bytes
from ..runners.verilator_runner import _run as run_verilator
from processor_discover.repair.patch_workspace import PatchResult, apply_pinned_patch, source_tree_digest
from processor_discover.generation.preparation_isolation import IsolationUnavailable, build_preparation_sandbox_argv


class RevalidationBlocked(ValueError):
    """The parent report cannot establish the exact replay gate."""


@dataclass(frozen=True)
class _LintGate:
    argv: list[str]
    source_files: list[str]
    include_dirs: list[str]
    filelist: str | None


_FILELIST_BYTES = 64 * 1024
_FILELIST_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*")


def _filelist_path(path: str) -> bool:
    return len(path) <= 256 and _FILELIST_PATH.fullmatch(path) is not None


def _gate(report: dict, candidate: dict, proposal) -> _LintGate:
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
        if (not isinstance(path, str) or not path or path.startswith(("/", "-", "+"))
                or "\\" in path or "\x00" in path
                or any(part in ("", ".", "..") for part in path.split("/"))):
            raise RevalidationBlocked("parent gate has nonportable source paths")
    recorded_sources = []
    include_dirs = []
    filelist = None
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
            include_dirs.append(include)
            index += 1
            continue
        if token.startswith("-D") and re.fullmatch(r"-D[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_]+)?", token):
            index += 1
            continue
        if token == "-f" and index + 2 == len(argv):
            path = argv[index + 1]
            if not _filelist_path(path) or not path.endswith(".f"):
                raise RevalidationBlocked("parent gate has an unreviewed filelist path")
            filelist = path
            break
        if token in source_files:
            recorded_sources.append(token)
            index += 1
            continue
        raise RevalidationBlocked("parent gate has unreviewed or non-lint arguments")
    if filelist is not None:
        provenance = report.get("provenance")
        manifest = provenance.get("source_digests") if isinstance(provenance, dict) else None
        if (not isinstance(manifest, dict) or filelist not in manifest
                or report.get("source_dirty") is not False or report.get("source_pin_reusable") is not True
                or report.get("preparation_invocations") or report.get("generated_lineage")
                or invocation.get("isolation_mode") != "bubblewrap"
                or type(invocation.get("exit_code")) is not int or invocation["exit_code"] == 0
                or recorded_sources or not invocation.get("source_files")
                or not isinstance(invocation.get("include_dirs"), list)
                or any(not _filelist_path(path) for path in include_dirs)):
            raise RevalidationBlocked("parent gate has unreviewed filelist inputs or lacks isolated lint evidence")
    elif recorded_sources != source_files:
        raise RevalidationBlocked("parent source snapshot differs from argv")
    return _LintGate(argv, source_files, include_dirs, filelist)


def _read_filelist(root: Path, gate: _LintGate, manifest: dict[str, str]) -> tuple[list[str], list[str]]:
    assert gate.filelist is not None
    try:
        payload = _source_bytes(root, gate.filelist, _FILELIST_BYTES)
    except (OSError, ValueError) as exc:
        raise RevalidationBlocked("cannot read bounded, pinned filelist") from exc
    if hashlib.sha256(payload).hexdigest() != manifest.get(gate.filelist):
        raise RevalidationBlocked("filelist bytes differ from the source snapshot")

    sources = []
    includes = list(gate.include_dirs)
    # Accept plain ASCII paths and one literal +incdir+ operand per line.
    # Verilator also accepts option streams, quoting and env substitution.
    lines = payload.split(b"\n")
    if len(lines) > 1024:
        raise RevalidationBlocked("filelist line limit exceeded")
    for line in lines:
        try:
            token = line.decode("ascii").strip(" \t\r")
        except UnicodeDecodeError as exc:
            raise RevalidationBlocked("filelist contains non-ASCII input") from exc
        if not token:
            continue
        if token.startswith("+incdir+"):
            path = token[len("+incdir+"):]
            if _filelist_path(path):
                includes.append(path)
                continue
        elif _filelist_path(token) and token.endswith((".sv", ".v")) and token in manifest:
            sources.append(token)
            continue
        raise RevalidationBlocked("filelist has unreviewed options or unpinned source paths")
    if not sources or len(sources) != len(set(sources)) or len(includes) != len(set(includes)):
        raise RevalidationBlocked("filelist has missing sources or duplicate inputs")
    directories = {str(parent) for path in manifest for parent in Path(path).parents}
    if any(directory not in directories for directory in includes):
        raise RevalidationBlocked("filelist include directory is absent from the pinned tree")
    return sources, includes


def _filelist_evidence(
    report: dict, candidate: dict, gate: _LintGate, source_root: Path, applied: PatchResult,
) -> dict:
    assert applied.workspace is not None and gate.filelist is not None
    if applied.before_sha256 != report["provenance"]["source_digests"]:
        raise RevalidationBlocked("filelist replay requires the complete parent source manifest")
    if applied.touched_paths != (gate.filelist,):
        raise RevalidationBlocked("filelist replay requires a patch to the pinned filelist only")

    before_files, before_includes = _read_filelist(source_root, gate, applied.before_sha256)
    after_files, after_includes = _read_filelist(applied.workspace, gate, applied.after_sha256)
    if before_files != gate.source_files or before_includes != candidate["invocations"][0]["include_dirs"]:
        raise RevalidationBlocked("filelist inputs differ from the parent invocation evidence")
    if after_files != before_files:
        raise RevalidationBlocked("filelist patch changes the ordered HDL sources")
    if after_includes[:-1] != before_includes or not after_includes:
        raise RevalidationBlocked("filelist repair must append one include directory")
    return {
        "filelist": gate.filelist,
        "source_files": after_files,
        "parent_include_dirs": before_includes,
        "include_dirs": after_includes,
    }


def _verilator_version(argv: list[str]) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RevalidationBlocked("parent Verilator version probe failed") from exc


def _filelist_sandbox(argv: list[str], source_root: Path, workspace: Path) -> list[str]:
    try:
        # The original checkout is the sole protected input root for this gate.
        return build_preparation_sandbox_argv(argv, source_root, source_root, workspace)
    except (IsolationUnavailable, ValueError) as exc:
        raise RevalidationBlocked(f"filelist replay requires a no-network sandbox: {exc}") from exc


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
    gate = _gate(report, candidate, proposal)
    expected_version = report.get("tool_versions", {}).get("verilator")
    if not isinstance(expected_version, str) or expected_version == "unavailable":
        raise RevalidationBlocked("parent Verilator version unavailable")
    version_argv = ["verilator", "--version"]
    if gate.filelist is None:
        if not shutil.which("verilator"):
            raise RevalidationBlocked("parent validation gate unavailable: verilator")
        if _verilator_version(version_argv) != expected_version:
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
        argv = gate.argv
        effective_inputs = None
        # The pinned Git revision and patch workspace bind the complete tree.
        # Publication preflight consumes digests only for changed paths.
        before = {path: applied.before_sha256[path] for path in applied.touched_paths
                  if path in applied.before_sha256}
        after = {path: applied.after_sha256[path] for path in applied.touched_paths
                 if path in applied.after_sha256}
        if gate.filelist is not None:
            effective_inputs = _filelist_evidence(report, candidate, gate, root, applied)
            if _verilator_version(_filelist_sandbox(version_argv, root, applied.workspace)) != expected_version:
                raise RevalidationBlocked("parent Verilator version changed")
            argv = _filelist_sandbox(gate.argv, root, applied.workspace)

        records = []
        rc, raw_log = run_verilator(argv, str(applied.workspace), timeout=timeout,
                                    invocations=records, source_files=gate.source_files)
        if len(records) != 1:
            raise RevalidationBlocked("validation gate did not record exactly one invocation")
        if effective_inputs is not None:
            # Record the exact inner Verilator argv and its expanded inputs.
            records[0] = replace(
                records[0], command=gate.argv[0], argv=gate.argv, replay_argv=[],
                replay_fingerprint="", invocation_id="", input_files=[gate.filelist],
                include_dirs=effective_inputs["include_dirs"], isolation_mode="bubblewrap",
            )
        invocation = records[0].to_dict()
        success = rc == 0 and invocation["outcome"] == "success"
        stable = {
            "parent_report_id": report["report_id"], "parent_candidate_id": proposal.candidate_id,
            "proposal_digest": proposal.proposal_digest, "source_revision": proposal.source_revision,
            "config_digest": proposal.input_digests.get("config"), "argv": gate.argv,
            "before_tree_digest": source_tree_digest(before),
            "after_tree_digest": source_tree_digest(after),
            "outcome": invocation["outcome"], "exit_code": invocation["exit_code"],
        }
        if effective_inputs is not None:
            stable["effective_inputs"] = effective_inputs
        identity = hashlib.sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        stable_invocation_id = hashlib.sha256((identity + ":verilator:1").encode()).hexdigest()
        result = make_repair_result(proposal, outcome="validated" if success else "rejected",
                                    risk_class="unknown", validation_level="deterministic" if success else "none",
                                    new_report_id=identity)
        new_report = {
            "kind": "phase6-patch-revalidation", "schema_version": "1.0.0", "report_id": identity,
            "stable_identity": stable, "repair_result": result.raw, "usable_config": None,
            "touched_paths": list(applied.touched_paths), "before_sha256": before,
            "after_sha256": after, "parent_invocation_id": candidate["invocations"][0].get("invocation_id"),
            "stable_invocation_id": stable_invocation_id,
            "invocation": invocation, "raw_diagnostic": raw_log,
        }
        Path(output_path).write_text(json.dumps(new_report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return new_report
    finally:
        if applied.workspace is not None:
            shutil.rmtree(applied.workspace)
