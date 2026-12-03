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
    import stat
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
            if not stat.S_ISREG(mode) or size > limit:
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="discover repair")
    parser.add_argument("operation", choices=("report", "candidate", "invocation", "source", "propose", "validate", "result"))
    parser.add_argument("--report", required=True)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--candidate-id")
    parser.add_argument("--invocation-id")
    parser.add_argument("--path")
    parser.add_argument("--proposal")
    parser.add_argument("--state-dir")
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
            _reply(_project(report, REPORT_KEYS) | {"candidate_ids": _visible([c.get("candidate_id") for c in report["candidates"][:32] if isinstance(c, dict)])})
        elif args.operation == "candidate":
            candidate = _candidate(report, args.candidate_id or "")
            _reply(_project(candidate, CANDIDATE_KEYS) | {"invocation_ids": _visible([i.get("invocation_id") for i in candidate.get("invocations", [])[:32] if isinstance(i, dict)])})
        elif args.operation == "invocation":
            candidate = _candidate(report, args.candidate_id or "")
            invocations = [i for i in candidate.get("invocations", []) if isinstance(i, dict) and i.get("invocation_id") == args.invocation_id]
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
            # Other repository files may be inspected, but only inside the pinned checkout.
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
            proposal = load_repair_proposal(_bounded_json(Path(args.proposal), MAX_PROPOSAL))
            _pin(report, root, proposal)
            if args.operation == "propose":
                target = state / (proposal.proposal_digest + ".json")
                payload = json.dumps(proposal.raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                _reply({"status": "accepted", "proposal_digest": proposal.proposal_digest})
            elif args.operation == "validate":
                _reply({"status": "valid", "proposal_digest": proposal.proposal_digest,
                        "execution": "pending_runner_integration"})
            else:
                state = Path(args.state_dir).resolve(strict=True) if args.state_dir else None
                if state is None or not (state / (proposal.proposal_digest + ".json")).is_file():
                    raise RepairInputError("proposal has not been submitted")
                _reply({"status": "pending_runner_integration", "proposal_digest": proposal.proposal_digest})
        return 0
    except (RepairInputError, OSError, ValueError, UnicodeError, subprocess.SubprocessError, ImportError) as exc:
        _reply({"status": "input_error", "error": str(exc)[:512]})
        return 2
