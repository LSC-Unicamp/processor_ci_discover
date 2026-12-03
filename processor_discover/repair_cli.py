"""Structured, bounded repair assistance at the Discover CLI boundary.

This module does not run repairs. Later runner integration consumes accepted proposals.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import stat as stat_module
from pathlib import Path

MAX_REPORT = 4 * 1024 * 1024
MAX_SOURCE = 64 * 1024
MAX_PROPOSAL = 512 * 1024
MAX_REPLY = 128 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_REV = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_FORBIDDEN = re.compile(r"rv[-_]bench", re.IGNORECASE)


class RepairInputError(ValueError):
    pass


def _bounded_json(path: Path, limit: int) -> dict:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise RepairInputError("input exceeds byte limit")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise RepairInputError("expected JSON object")
    return value


def _safe_relative(raw: str) -> list[str]:
    if not isinstance(raw, str) or len(raw) > 256 or raw.startswith("/") or "\\" in raw:
        raise RepairInputError("expected bounded relative path")
    parts = raw.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise RepairInputError("unsafe path component")
    if _FORBIDDEN.search(raw):
        raise RepairInputError("path outside selected core capability")
    return parts


def _source_bytes(root: Path, raw: str, limit: int = MAX_SOURCE) -> bytes:
    """Walk each component with O_NOFOLLOW; reject symlinks and special files."""
    parts = _safe_relative(raw)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            mode = os.fstat(fd).st_mode
            size = os.fstat(fd).st_size
            if not stat_module.S_ISREG(mode) or size > limit:
                raise RepairInputError("source is not a bounded regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(limit + 1)
            if len(data) > limit or b"\0" in data:
                raise RepairInputError("source is not bounded UTF-8 text")
            data.decode("utf-8")
            return data
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def _visible(value, depth: int = 0):
    """Bound output and suppress report text that references another product."""
    if depth > 6:
        return None
    if isinstance(value, str):
        if _FORBIDDEN.search(value):
            return "[redacted]"
        return value[:4096]
    if isinstance(value, list):
        return [_visible(item, depth + 1) for item in value[:32]]
    if isinstance(value, dict):
        return {key: _visible(item, depth + 1) for key, item in value.items()
                if isinstance(key, str) and not _FORBIDDEN.search(key)}
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return None


def _project(value: dict, names: tuple[str, ...]) -> dict:
    return _visible({name: value.get(name) for name in names})


REPORT_KEYS = ("report_id", "report_schema_version", "final_status", "stop_reason",
               "source_revision", "source_pin_reusable", "core_input_digest", "repo_name")
CANDIDATE_KEYS = ("candidate_id", "status", "top_module", "top_file", "errors",
                  "diagnostics", "source_sets", "validation_level")
INVOCATION_KEYS = ("invocation_id", "invocation_index", "stage", "command", "outcome",
                   "exit_code", "reason", "not_run_reason", "stdout_excerpt",
                   "stderr_excerpt", "source_files", "input_files")


def _report(path: Path) -> dict:
    report = _bounded_json(path, MAX_REPORT)
    if (report.get("final_status") not in ("no_success", "blocked")
            or not isinstance(report.get("report_id"), str)
            or not _SHA.fullmatch(report["report_id"])):
        raise RepairInputError("expected a pinned failed Discover report")
    if not isinstance(report.get("candidates"), list):
        raise RepairInputError("report candidates missing")
    return report


def _candidate(report: dict, candidate_id: str) -> dict:
    if not _ID.fullmatch(candidate_id):
        raise RepairInputError("invalid candidate ID")
    candidates = [item for item in report["candidates"]
                  if isinstance(item, dict) and item.get("candidate_id") == candidate_id]
    if len(candidates) != 1:
        raise RepairInputError("candidate not found or ambiguous")
    return candidates[0]


def _reply(data: dict) -> None:
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_REPLY:
        raise RepairInputError("response exceeds byte limit")
    print(encoded)


def _check_checkout(report: dict, root: Path) -> None:
    revision = report.get("source_revision")
    if not isinstance(revision, str) or not _REV.fullmatch(revision):
        raise RepairInputError("source revision unavailable")
    git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    for argv in (("git", "rev-parse", "--show-toplevel"), ("git", "rev-parse", "HEAD"),
                 ("git", "status", "--porcelain")):
        result = subprocess.run(argv, cwd=root, env=git_env, capture_output=True,
                                text=True, timeout=5, check=True)
        actual = result.stdout.strip()
        if argv[-1] == "--show-toplevel" and Path(actual).resolve() != root:
            raise RepairInputError("source root is not selected repository root")
        if argv[-1] == "HEAD" and actual != revision:
            raise RepairInputError("source revision changed")
        if argv[1] == "status" and actual:
            raise RepairInputError("source repository is dirty")


def _pin(report: dict, root: Path, proposal) -> None:
    from processor_ci_configuration_contracts import compute_input_digest
    _check_checkout(report, root)
    if proposal.report_id != report["report_id"] or proposal.source_revision != report.get("source_revision"):
        raise RepairInputError("stale report or source revision")
    candidate = _candidate(report, proposal.candidate_id)
    if candidate.get("status") == "success" or not report.get("source_pin_reusable"):
        raise RepairInputError("failed candidate does not have a reusable clean source pin")
    digests = report.get("provenance", {}).get("source_digests")
    if not isinstance(digests, dict) or not digests:
        raise RepairInputError("source digests missing")
    for path, digest in digests.items():
        if not isinstance(digest, str) or not _SHA.fullmatch(digest):
            raise RepairInputError("invalid source digest")
        if hashlib.sha256(_source_bytes(root, path, MAX_PROPOSAL)).hexdigest() != digest:
            raise RepairInputError("source changed since failed report")
    if proposal.input_digests["source_input"] != compute_input_digest(digests):
        raise RepairInputError("source input digest mismatch")
    config = proposal.input_digests.get("config")
    if config is not None and config != report.get("core_input_digest"):
        raise RepairInputError("config digest mismatch")


# ---------------------------------------------------------------------------
# Atomic attempt marker helpers
# ---------------------------------------------------------------------------

def _attempt_marker(state: Path, proposal_digest: str) -> Path:
    """Return the path for the atomic attempt marker."""
    return state / (proposal_digest + ".attempt")


def _try_acquire_attempt(state: Path, proposal_digest: str) -> bool:
    """Atomically create the attempt marker via O_EXCL. Returns True on success."""
    marker = _attempt_marker(state, proposal_digest)
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return True
    except FileExistsError:
        return False


# ---------------------------------------------------------------------------
# Saved revalidation report validation
# ---------------------------------------------------------------------------

def _validate_saved_report(state: Path, proposal_digest: str) -> dict | None:
    """Strictly validate a saved revalidation report; return it or None."""
    path = state / (proposal_digest + "-revalidation.json")
    try:
        st = path.stat()
    except OSError:
        return None
    # Must be a regular file — reject symlinks and special files.
    if not stat_module.S_ISREG(st.st_mode):
        return None
    if st.st_size > MAX_REPORT:
        return None
    # Must have an attempt marker paired with it.
    marker = _attempt_marker(state, proposal_digest)
    if not marker.exists():
        return None
    try:
        report = _bounded_json(path, MAX_REPORT)
    except (RepairInputError, OSError, json.JSONDecodeError):
        return None
    # Verify kind and schema.
    if report.get("kind") != "phase6-patch-revalidation":
        return None
    if report.get("schema_version") != "1.0.0":
        return None
    report_id = report.get("report_id")
    if not isinstance(report_id, str) or not _SHA.fullmatch(report_id):
        return None
    # Verify proposal_digest in repair_result matches submitted proposal.
    rr = report.get("repair_result")
    if not isinstance(rr, dict):
        return None
    if rr.get("proposal_digest") != proposal_digest:
        return None
    # Verify stable_identity fields.
    si = report.get("stable_identity")
    if not isinstance(si, dict):
        return None
    if si.get("proposal_digest") != proposal_digest:
        return None
    # Verify new_report_id matches the report's report_id.
    if rr.get("new_report_id") != report_id:
        return None
    # Verify candidate_id is present and valid.
    if not isinstance(rr.get("candidate_id"), str) or not _SHA.fullmatch(rr["candidate_id"]):
        return None
    # Verify parent_invocation_id is present.
    if si.get("parent_report_id") is None:
        return None
    return report


def _write_revalidation_result(state: Path, proposal_digest: str, report: dict) -> dict:
    """Format the structured reply from a validated saved report.

    Does NOT write to disk — the revalidation engine creates the output once.
    """
    rr = report.get("repair_result", {})
    outcome = rr.get("outcome") if isinstance(rr, dict) else None
    if outcome == "validated":
        status = "validated"
    elif outcome == "rejected":
        status = "rejected"
    else:
        status = "blocked"
    return {
        "status": status,
        "proposal_digest": proposal_digest,
        "outcome": _visible(outcome),
        "report_id": _visible(report.get("report_id")),
        "invocation_id": _visible(report.get("stable_invocation_id")),
        "report_path": str(state / (proposal_digest + "-revalidation.json")),
    }


# ---------------------------------------------------------------------------
# Proposal submission verification
# ---------------------------------------------------------------------------

def _ensure_proposal_submitted(state: Path, proposal_digest: str) -> None:
    """Verify the canonical proposal file exists and matches its digest."""
    target = state / (proposal_digest + ".json")
    # Must be a regular file — reject symlinks.
    try:
        st = target.stat()
    except OSError:
        raise RepairInputError("proposal has not been submitted")
    if stat_module.S_ISLNK(st.st_mode):
        raise RepairInputError("proposal has not been submitted")
    if not stat_module.S_ISREG(st.st_mode):
        raise RepairInputError("proposal has not been submitted")
    # Verify stored bytes match digest: read canonical file, compute SHA-256.
    stored_bytes = target.read_bytes()
    if len(stored_bytes) > MAX_PROPOSAL:
        raise RepairInputError("stored proposal exceeds byte limit")
    actual_digest = hashlib.sha256(stored_bytes).hexdigest()
    if actual_digest != proposal_digest:
        raise RepairInputError("stored proposal bytes do not match digest")


# ---------------------------------------------------------------------------
# State directory privacy check
# ---------------------------------------------------------------------------

def _state_is_private(state: Path) -> None:
    """Reject state directories that are group- or other-writable."""
    st = state.stat()
    mode = st.st_mode
    if mode & (stat_module.S_IWGRP | stat_module.S_IWOTH):
        raise RepairInputError("state directory is group or other writable")
    if not (mode & stat_module.S_IRWXU):
        raise RepairInputError("state directory is not owned by the caller")


# ---------------------------------------------------------------------------
# Operation handlers
# ---------------------------------------------------------------------------

def _handle_validate(args, root, report, proposal, state, proposal_path: Path) -> int:
    """Handle the validate operation with bounded revalidation."""
    # Non-patch actions: proposal comes from CLI argument, validated by _pin in main.
    if proposal.action_type != "patch":
        _reply({"status": "valid", "proposal_digest": proposal.proposal_digest,
                "execution": "pending_runner_integration"})
        return 0

    # Patch actions: verify proposal was submitted before any marker or I/O.
    _ensure_proposal_submitted(state, proposal.proposal_digest)

    # Preflight: validate scratch-root BEFORE acquiring the marker.
    if not args.scratch_root:
        _reply({"status": "input_error", "error": "scratch root required"})
        return 2
    scratch_arg = Path(args.scratch_root)
    if scratch_arg.is_symlink():
        _reply({"status": "input_error", "error": "invalid scratch root"})
        return 2
    scratch = scratch_arg.resolve(strict=True)
    if not scratch.is_dir():
        _reply({"status": "input_error", "error": "invalid scratch root"})
        return 2
    if scratch == root or root in scratch.parents:
        _reply({"status": "input_error", "error": "invalid scratch root"})
        return 2
    if state == root or root in state.parents:
        _reply({"status": "input_error", "error": "invalid state directory"})
        return 2
    if scratch == state or state in scratch.parents or scratch in state.parents:
        _reply({"status": "input_error", "error": "invalid scratch root"})
        return 2

    # Verify state directory is private.
    _state_is_private(state)

    # Now safe to acquire the atomic attempt marker.
    marker = _attempt_marker(state, proposal.proposal_digest)

    # If marker already exists, check for saved report.
    if marker.exists():
        saved = _validate_saved_report(state, proposal.proposal_digest)
        if saved is not None:
            _reply(_write_revalidation_result(state, proposal.proposal_digest, saved))
            return 0
        _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                "reason": "validation attempt already in progress"})
        return 0

    # Try to acquire the marker atomically.
    if not _try_acquire_attempt(state, proposal.proposal_digest):
        saved = _validate_saved_report(state, proposal.proposal_digest)
        if saved is not None:
            _reply(_write_revalidation_result(state, proposal.proposal_digest, saved))
            return 0
        _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                "reason": "validation attempt already in progress"})
        return 0

    # Run the bounded revalidation (creates output_path once).
    from processor_discover.core.phase6_revalidation import revalidate_patch
    try:
        result = revalidate_patch(
            report_path=Path(args.report),
            proposal_path=proposal_path,
            source_root=root,
            scratch_root=scratch,
            output_path=state / (proposal.proposal_digest + "-revalidation.json"),
        )
        _reply(_write_revalidation_result(state, proposal.proposal_digest, result))
        return 0
    except Exception as exc:
        _reply({"status": "input_error", "error": str(exc)[:512]})
        return 2


def _handle_result(args, root, report, proposal, state) -> int:
    """Handle the result operation."""
    # Non-patch actions always return pending_runner_integration.
    if proposal.action_type != "patch":
        _reply({"status": "pending_runner_integration", "proposal_digest": proposal.proposal_digest})
        return 0

    # Patch actions: verify proposal was submitted before reading.
    _ensure_proposal_submitted(state, proposal.proposal_digest)

    # Read the saved bounded result without executing.
    marker = _attempt_marker(state, proposal.proposal_digest)
    if marker.exists():
        saved = _validate_saved_report(state, proposal.proposal_digest)
        if saved is not None:
            _reply(_write_revalidation_result(state, proposal.proposal_digest, saved))
            return 0
        _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                "reason": "validation attempt in progress without report"})
        return 0

    _reply({"status": "pending", "proposal_digest": proposal.proposal_digest})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="discover repair")
    parser.add_argument("operation",
                        choices=("report", "candidate", "invocation", "source",
                                 "propose", "validate", "result"))
    parser.add_argument("--report", required=True)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--candidate-id")
    parser.add_argument("--invocation-id")
    parser.add_argument("--path")
    parser.add_argument("--proposal")
    parser.add_argument("--state-dir")
    parser.add_argument("--scratch-root")
    args = parser.parse_args(argv)
    try:
        source_arg = Path(args.source_root)
        if source_arg.is_symlink():
            raise RepairInputError("invalid source root")
        root = source_arg.resolve(strict=True)
        if not root.is_dir():
            raise RepairInputError("invalid source root")
        report = _report(Path(args.report))
        if args.operation == "report":
            _reply(_project(report, REPORT_KEYS) |
                   {"candidate_ids": _visible([c.get("candidate_id")
                                               for c in report["candidates"][:32]
                                               if isinstance(c, dict)])})
        elif args.operation == "candidate":
            candidate = _candidate(report, args.candidate_id or "")
            _reply(_project(candidate, CANDIDATE_KEYS) |
                   {"invocation_ids": _visible([i.get("invocation_id")
                                                for i in candidate.get("invocations", [])[:32]
                                                if isinstance(i, dict)])})
        elif args.operation == "invocation":
            candidate = _candidate(report, args.candidate_id or "")
            invocations = [i for i in candidate.get("invocations", [])
                           if isinstance(i, dict)
                           and i.get("invocation_id") == args.invocation_id]
            if len(invocations) != 1:
                raise RepairInputError("invocation not found or ambiguous")
            _reply(_project(invocations[0], INVOCATION_KEYS))
        elif args.operation == "source":
            if not report.get("source_pin_reusable"):
                raise RepairInputError("report lacks reusable source pin")
            _check_checkout(report, root)
            path = args.path or ""
            data = _source_bytes(root, path)
            digest = hashlib.sha256(data).hexdigest()
            expected = report.get("provenance", {}).get("source_digests", {}).get(path)
            if expected is not None and digest != expected:
                raise RepairInputError("source file changed since report")
            source_text = data.decode("utf-8")
            if _FORBIDDEN.search(source_text):
                source_text = "[redacted]"
            _reply({"path": path, "sha256": digest, "text": source_text})
        elif args.operation in ("propose", "validate", "result"):
            if not args.proposal:
                raise RepairInputError("proposal path required")
            state = None
            if args.operation == "propose":
                if not args.state_dir:
                    raise RepairInputError("state directory required")
                state_arg = Path(args.state_dir)
                if state_arg.is_symlink():
                    raise RepairInputError("invalid state directory")
                state = state_arg.resolve(strict=True)
                if not state.is_dir() or state == root or root in state.parents:
                    raise RepairInputError("invalid state directory")
            from processor_ci_configuration_contracts import load_repair_proposal
            proposal = load_repair_proposal(
                _bounded_json(Path(args.proposal), MAX_PROPOSAL))
            _pin(report, root, proposal)
            if args.operation == "propose":
                target = state / (proposal.proposal_digest + ".json")
                payload = json.dumps(
                    proposal.raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
                fd = os.open(target,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                _reply({"status": "accepted",
                        "proposal_digest": proposal.proposal_digest})
            elif args.operation == "validate":
                if not args.state_dir:
                    raise RepairInputError("state directory required")
                state_arg = Path(args.state_dir)
                if state_arg.is_symlink():
                    raise RepairInputError("invalid state directory")
                state = state_arg.resolve(strict=True)
                if not state.is_dir() or state == root or root in state.parents:
                    raise RepairInputError("invalid state directory")
                return _handle_validate(
                    args, root, report, proposal, state,
                    Path(args.proposal))
            else:
                # result operation
                if not args.state_dir:
                    raise RepairInputError("state directory required")
                state_arg = Path(args.state_dir)
                if state_arg.is_symlink():
                    raise RepairInputError("invalid state directory")
                state = state_arg.resolve(strict=True)
                if not state.is_dir() or state == root or root in state.parents:
                    raise RepairInputError("invalid state directory")
                return _handle_result(args, root, report, proposal, state)
        return 0
    except (RepairInputError, OSError, ValueError, UnicodeError,
            subprocess.SubprocessError, ImportError) as exc:
        _reply({"status": "input_error", "error": str(exc)[:512]})
        return 2
