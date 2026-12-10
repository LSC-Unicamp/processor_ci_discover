"""Publish a detached, source-bound candidate after patch preflight."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from processor_ci_configuration_contracts import (
    RepairProposal,
    load_core,
    load_repair_proposal,
    resolve_core_sources,
)

from processor_discover.reporting.neutral_output import project_neutral_core
from processor_discover.repair.patch_workspace import apply_pinned_patch, source_tree_digest
from processor_discover.repair.patch_publication_preflight import PreflightResult, run_preflight
from processor_discover.repair.revalidation import _filelist_evidence, _gate

_MAX_REPORT = 4 * 1024 * 1024
_MAX_PROPOSAL = 512 * 1024
_MAX_CANDIDATE = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PatchCandidatePublication:
    """Publication receipt, or a refusal with no candidate path or digest."""

    reason: str
    path: Path | None = None
    sha256: str | None = None
    preflight: PreflightResult | None = None

    @property
    def published(self) -> bool:
        return self.path is not None


def _saved_bytes(path: Path, limit: int) -> bytes:
    if not path.is_file():
        raise ValueError("saved evidence must be a regular file")
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("saved evidence exceeds the size limit")
    return data


def _candidate_document(
    parent: dict[str, Any], proposal: RepairProposal, replay: dict[str, Any],
    source_root: Path, scratch: Path, preflight: PreflightResult,
) -> dict[str, Any]:
    if proposal.input_digests.get("config") is not None:
        raise ValueError("the saved reports do not carry the exact pinned input config")
    if (parent.get("source_pin_reusable") is not True
            or parent.get("source_dirty") is not False):
        raise ValueError("the parent report lacks a reusable clean source pin")
    if parent.get("generated_lineage") or parent.get("preparation_invocations"):
        raise ValueError("prepared or generated source lineage is unsupported")
    versions = parent.get("tool_versions")
    tool_version = versions.get("verilator") if isinstance(versions, dict) else None
    if not isinstance(tool_version, str) or not tool_version or tool_version == "unavailable":
        raise ValueError("the replay lacks a pinned Verilator version")

    candidate = next(item for item in parent["candidates"]
                     if isinstance(item, dict) and item.get("candidate_id") == proposal.candidate_id)
    gate = _gate(parent, candidate, proposal)
    argv = gate.argv
    files = gate.source_files
    top_indices = [index for index, arg in enumerate(argv) if arg == "--top-module"]
    if (len(top_indices) != 1 or argv[top_indices[0] + 1] != candidate.get("top_module")
            or candidate.get("parameters") or any(path.startswith(("-", "+")) for path in files)):
        raise ValueError("the replay lacks a representable top, source list or parameter selection")
    includes = gate.include_dirs
    defines = [arg[2:] for arg in argv if arg.startswith("-D")]
    if len({define.split("=", 1)[0] for define in defines}) != len(defines):
        raise ValueError("the replay has repeated macro definitions")
    flags = [arg for arg in argv if arg in {"--no-timing", "-Wno-fatal", "--sv"}]

    applied = apply_pinned_patch(
        source_root, "git:" + proposal.source_revision, proposal.action["diff"],
        set(proposal.action["allowed_paths"]), scratch,
        max_patch_bytes=262144, max_source_bytes=64 * 1024 * 1024,
        max_source_files=10000, max_changed_files=32,
    )
    if applied.workspace is None:
        raise ValueError(f"cannot reconstruct pinned patch: {applied.blocked_reason}")

    # Preflight binds the touched-file digests. The complete parent manifest
    # must also match the checkout, including files outside the lint argv.
    before = parent["provenance"]["source_digests"]
    if before != applied.before_sha256:
        raise ValueError("the checkout does not match the complete parent source manifest")
    if any(before.get(path) != digest for path, digest in replay["before_sha256"].items()):
        raise ValueError("patch inputs differ from validated replay inputs")
    expected_after = {**before, **replay["after_sha256"]}
    if expected_after != applied.after_sha256:
        raise ValueError("patched source differs from the validated replay output")

    validation = {
        "stage": "verilator_lint",
        "argv": argv,
        "tool_version": tool_version,
        "parent_invocation_id": replay["parent_invocation_id"],
        "replay_invocation_id": replay["stable_invocation_id"],
    }
    if gate.filelist is not None:
        effective_inputs = _filelist_evidence(parent, candidate, gate, source_root, applied)
        includes = effective_inputs["include_dirs"]
        invocation = replay["invocation"]
        if (replay["stable_identity"].get("effective_inputs") != effective_inputs
                or invocation.get("input_files") != [gate.filelist]
                or invocation.get("source_files") != files
                or invocation.get("include_dirs") != includes
                or invocation.get("isolation_mode") != "bubblewrap"):
            raise ValueError("replay lacks matching effective filelist input evidence")
        validation["effective_inputs"] = effective_inputs

    # The neutral config is embedded in the candidate so the source
    # materialization requirement travels with it in the same atomic write.
    config = project_neutral_core(
        {
            "name": parent.get("repo_name"),
            "folder": parent.get("repo_name"),
            "repository": parent.get("repository_url"),
            "top_module": candidate["top_module"],
            "sim_files": files,
            "include_dirs": includes,
        },
        config_key=f"patch-{replay['report_id']}",
        tool_options={"simulation": {"defines": defines, "flags": {"verilator": flags}}},
    )
    core = load_core(config)
    resolved = resolve_core_sources(core.raw, stage="validation", source_root=applied.workspace)
    if gate.filelist is not None and (resolved["rtl_files"] != files or resolved["include_dirs"] != includes):
        raise ValueError("neutral config resolution differs from the validated filelist inputs")
    return {
        "kind": "phase6-patch-candidate",
        "schema_version": "1.0.0",
        "risk_class": preflight.risk_class,
        "validation_level": preflight.candidate_validation_level,
        "validation": validation,
        "source": {
            "base_revision": proposal.source_revision,
            "parent_input_digest": proposal.input_digests["source_input"],
            "before_tree_digest": source_tree_digest(before),
            "after_tree_digest": source_tree_digest(expected_after),
            "touched_paths": replay["touched_paths"],
            "before_sha256": replay["before_sha256"],
            "after_sha256": replay["after_sha256"],
            "diff": proposal.action["diff"],
            "allowed_paths": proposal.action["allowed_paths"],
        },
        "parent_config_digest": proposal.input_digests.get("config"),
        "config": config,
    }


def _write_new(directory_fd: int, filename: str, payload: bytes) -> None:
    if len(payload) > _MAX_CANDIDATE:
        raise ValueError("candidate exceeds the size limit")
    temporary = f".patch-candidate-{uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory_fd)
    installed = False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        # The link commits a complete inode and fails if any entry already
        # occupies the destination, including dangling symlinks.
        os.link(temporary, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        installed = True
        os.unlink(temporary, dir_fd=directory_fd)
        os.fsync(directory_fd)
    except BaseException:
        if installed:
            os.unlink(filename, dir_fd=directory_fd)
        raise
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def publish_patch_candidate(
    *, report_path: Path, proposal_path: Path, revalidation_path: Path,
    output_dir: Path, source_root: Path | None = None,
) -> PatchCandidatePublication:
    """Publish one candidate into an existing, host-selected output directory.

    The evidence files must be trusted host outputs. Preflight and publication
    use the same private copies of their exact bytes. A caller must supply the
    clean Git checkout to prove reproducibility; a missing checkout, a pinned
    config without its bytes, and incomplete replay evidence prevent publication.

    The embedded neutral config applies only to the materialized source state.
    Apply the recorded diff to the clean base revision in a disposable workspace
    and verify both full tree digests before using the config or recorded lint
    argv. The validation level covers that lint gate only.
    """
    preflight = None
    try:
        evidence = {
            "parent": _saved_bytes(Path(report_path), _MAX_REPORT),
            "proposal": _saved_bytes(Path(proposal_path), _MAX_PROPOSAL),
            "revalidation": _saved_bytes(Path(revalidation_path), _MAX_REPORT),
        }
        scratch_parent = Path(tempfile.gettempdir()).resolve()
        if source_root is not None:
            source_root = Path(source_root).resolve(strict=True)
            if scratch_parent.is_relative_to(source_root):
                raise ValueError("scratch directory must be outside the source checkout")

        with tempfile.TemporaryDirectory(prefix="discover-candidate-", dir=scratch_parent) as work:
            scratch = Path(work)
            snapshots = {label: scratch / f"{label}.json" for label in evidence}
            for label, payload in evidence.items():
                snapshots[label].write_bytes(payload)
            preflight = run_preflight(
                report_path=snapshots["parent"], proposal_path=snapshots["proposal"],
                revalidation_path=snapshots["revalidation"],
            )
            if (not preflight.automatic_publish or preflight.requires_review
                    or preflight.risk_class != "build-only"
                    or preflight.candidate_validation_level != "deterministic"):
                return PatchCandidatePublication(preflight.policy_reason, preflight=preflight)
            if source_root is None:
                raise ValueError("a clean source checkout is required to reconstruct the validated patch")
            output = Path(output_dir).absolute()
            if output.is_symlink():
                raise ValueError("the output directory must not be a symlink")
            output = output.resolve(strict=True)
            if output.is_relative_to(source_root):
                raise ValueError("the output directory must be outside the source checkout")

            parent = json.loads(evidence["parent"])
            proposal = load_repair_proposal(json.loads(evidence["proposal"]))
            replay = json.loads(evidence["revalidation"])
            document = _candidate_document(parent, proposal, replay, source_root, scratch, preflight)
            document["references"] = {
                "parent": {"report_id": parent["report_id"], "candidate_id": proposal.candidate_id},
                "proposal": {"proposal_digest": proposal.proposal_digest},
                "revalidation": {"report_id": replay["report_id"]},
            }
            for label, payload in evidence.items():
                document["references"][label]["sha256"] = sha256(payload).hexdigest()
            payload = (json.dumps(document, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
            filename = f"patch-candidate-{replay['report_id']}.json"

        directory_fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _write_new(directory_fd, filename, payload)
        finally:
            os.close(directory_fd)
        return PatchCandidatePublication(preflight.policy_reason, output / filename,
                                         sha256(payload).hexdigest(), preflight)
    except FileExistsError:
        return PatchCandidatePublication("the patch candidate already exists", preflight=preflight)
    except (OSError, ValueError, RecursionError) as exc:
        return PatchCandidatePublication(str(exc), preflight=preflight)
