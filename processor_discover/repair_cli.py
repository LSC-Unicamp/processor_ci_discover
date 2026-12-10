"""Structured, bounded repair assistance at the Discover CLI boundary."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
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


def _source_bytes(root: Path, raw: str, limit: int = MAX_SOURCE,
                  *, excerpt: bool = False) -> bytes | tuple[bytes, bool]:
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
            if not stat_module.S_ISREG(mode) or (size > limit and not excerpt):
                raise RepairInputError("source is not a bounded regular file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read((min(limit, 16 * 1024) if size > limit else limit + 1))
            truncated = size > limit or len(data) > limit
            if (truncated and not excerpt) or b"\0" in data:
                raise RepairInputError("source is not bounded UTF-8 text")
            data = data[:limit]
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                if not excerpt or not truncated or exc.reason != "unexpected end of data" or exc.start < len(data) - 4:
                    raise RepairInputError("source is not bounded UTF-8 text") from exc
                data = data[:exc.start]
            return (data, truncated) if excerpt else data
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


def _reported_source_input_digest(report: dict) -> str | None:
    """Expose the existing proposal pin without exposing the source manifest."""
    provenance = report.get("provenance")
    digests = provenance.get("source_digests") if isinstance(provenance, dict) else None
    if not isinstance(digests, dict) or not digests:
        return None
    for path, digest in digests.items():
        try:
            _safe_relative(path)
        except RepairInputError:
            return None
        if not isinstance(digest, str) or not _SHA.fullmatch(digest):
            return None
    from processor_ci_configuration_contracts import compute_input_digest
    return compute_input_digest(digests)


REPORT_KEYS = ("report_id", "report_schema_version", "final_status", "stop_reason",
               "source_revision", "source_pin_reusable", "core_input_digest", "repo_name")
CANDIDATE_KEYS = ("candidate_id", "status", "top_module", "top_file", "errors",
                  "diagnostics", "source_sets", "validation_level")
INVOCATION_KEYS = ("invocation_id", "invocation_index", "stage", "command", "outcome",
                   "exit_code", "reason", "not_run_reason", "stdout_excerpt",
                   "stderr_excerpt", "raw_log", "source_files", "input_files")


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
    if config != report.get("core_input_digest"):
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


def _read_private_json(path: Path, limit: int) -> dict:
    """Read a bounded regular state file without following its final symlink."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat_module.S_ISREG(info.st_mode) or info.st_size > limit:
            raise RepairInputError("invalid bounded state file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise RepairInputError("state file exceeds byte limit")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise RepairInputError("expected state JSON object")
        return value
    finally:
        os.close(fd)


def _saved_artifact_digest(path: Path, limit: int) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat_module.S_ISREG(info.st_mode) or info.st_size > limit:
            raise RepairInputError("saved artifact exceeds byte limit")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise RepairInputError("saved artifact exceeds byte limit")
        return hashlib.sha256(data).hexdigest()
    finally:
        os.close(fd)


def _submitted_path(state: Path, proposal) -> Path:
    return state / (proposal.proposal_digest + ".json")


def _check_single_proposal(state: Path, proposal_digest: str) -> None:
    """The frozen default permits one submitted proposal in a state directory."""
    for item in state.iterdir():
        if re.fullmatch(r"[0-9a-f]{64}\.json", item.name) and item.name != proposal_digest + ".json":
            raise RepairInputError("state directory already contains another submitted proposal")


# ---------------------------------------------------------------------------
# Saved revalidation report validation
# ---------------------------------------------------------------------------

def _validate_saved_report(state: Path, proposal) -> dict | None:
    """Strictly validate a saved revalidation report; return it or None."""
    proposal_digest = proposal.proposal_digest
    path = state / (proposal_digest + "-revalidation.json")
    try:
        marker_info = _attempt_marker(state, proposal_digest).lstat()
        if not stat_module.S_ISREG(marker_info.st_mode):
            return None
        report = _read_private_json(path, MAX_REPORT)
    except (RepairInputError, OSError, ValueError, UnicodeError):
        return None
    if report.get("kind") != "phase6-patch-revalidation" or report.get("schema_version") != "1.0.0":
        return None
    report_id = report.get("report_id")
    if not isinstance(report_id, str) or not _SHA.fullmatch(report_id):
        return None
    rr = report.get("repair_result")
    if (not isinstance(rr, dict) or rr.get("kind") != "repair-result"
            or rr.get("schema_version") != "1.0.0"
            or rr.get("proposal_digest") != proposal_digest
            or rr.get("report_id") != proposal.report_id
            or rr.get("candidate_id") != proposal.candidate_id
            or rr.get("new_report_id") != report_id
            or rr.get("outcome") not in ("validated", "rejected")):
        return None
    si = report.get("stable_identity")
    if (not isinstance(si, dict) or si.get("proposal_digest") != proposal_digest
            or si.get("parent_report_id") != proposal.report_id
            or si.get("parent_candidate_id") != proposal.candidate_id
            or si.get("source_revision") != proposal.source_revision
            or si.get("config_digest") != proposal.input_digests.get("config")):
        return None
    expected_id = hashlib.sha256(json.dumps(
        si, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if report_id != expected_id:
        return None
    stable_invocation = hashlib.sha256((report_id + ":verilator:1").encode()).hexdigest()
    if report.get("stable_invocation_id") != stable_invocation:
        return None
    invocation = report.get("invocation")
    if (not isinstance(invocation, dict)
            or invocation.get("outcome") != si.get("outcome")
            or invocation.get("exit_code") != si.get("exit_code")):
        return None
    passed = invocation.get("outcome") == "success" and invocation.get("exit_code") == 0
    if rr["outcome"] != ("validated" if passed else "rejected"):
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
    result = {
        "status": status,
        "proposal_digest": proposal_digest,
        "outcome": _visible(outcome),
        "report_id": _visible(report.get("report_id")),
        "invocation_id": _visible(report.get("stable_invocation_id")),
        "report_path": str(state / (proposal_digest + "-revalidation.json")),
    }
    config_path = state / (proposal_digest + "-candidate-config.json")
    if status == "validated" and config_path.exists():
        if config_path.is_symlink():
            raise RepairInputError("candidate config is a symlink")
        from processor_ci_configuration_contracts import load_core
        config = _read_private_json(config_path, MAX_REPORT)
        load_core(config)
        patches = config.get("preparation", {}).get("reviewed_patches")
        if not isinstance(patches, list) or len(patches) != 1:
            raise RepairInputError("candidate config has invalid patch record")
        patch = patches[0]
        if (patch.get("proposal_digest") != proposal_digest
                or patch.get("revalidation_report_id") != report.get("report_id")
                or patch.get("base_revision") != report.get("stable_identity", {}).get("source_revision")
                or not isinstance(patch.get("diff"), str)
                or patch.get("diff_sha256") != hashlib.sha256(
                    patch.get("diff", "").encode()).hexdigest()):
            raise RepairInputError("candidate config differs from saved replay")
        result["candidate_config_path"] = str(config_path)
    return result


def _save_validated_patch_config(root: Path, parent: dict, proposal, state: Path,
                                 scratch: Path, replay: dict) -> dict:
    """Automatically bind successful replay to a neutral candidate config."""
    if replay.get("repair_result", {}).get("outcome") != "validated":
        return _write_revalidation_result(state, proposal.proposal_digest, replay)
    from processor_discover.core.phase6_patch_config import build_patch_config, save_patch_config
    config = build_patch_config(parent, proposal.raw, replay, root, scratch)
    target = state / (proposal.proposal_digest + "-candidate-config.json")
    save_patch_config(config, target)
    return _write_revalidation_result(state, proposal.proposal_digest, replay)


def _assisted_result_path(state: Path, proposal) -> Path:
    return state / (proposal.proposal_digest + "-assisted-result.json")


def _read_assisted_result(state: Path, proposal) -> dict | None:
    try:
        saved = _read_private_json(_assisted_result_path(state, proposal), MAX_REPORT)
    except (OSError, RepairInputError, ValueError, UnicodeError):
        return None
    identity = saved.get("identity")
    result = saved.get("result")
    if (not isinstance(identity, dict) or not isinstance(result, dict)
            or identity != {"proposal_digest": proposal.proposal_digest,
                            "parent_report_id": proposal.report_id,
                            "source_revision": proposal.source_revision,
                            "action_type": proposal.action_type}):
        return None
    digest = hashlib.sha256(json.dumps(
        {"identity": identity, "result": result}, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    if saved.get("result_id") != digest:
        return None
    if proposal.action_type == "parameter_selection" and result.get("report_path") is not None:
        report_path = result.get("report_path")
        report_hash = result.get("report_sha256")
        if not isinstance(report_path, str) or not isinstance(report_hash, str) or not _SHA.fullmatch(report_hash):
            return None
        try:
            if _saved_artifact_digest(Path(report_path), MAX_REPORT) != report_hash:
                return None
        except (OSError, RepairInputError):
            return None
    if result.get("status") in {"validated", "rejected"} and proposal.action_type == "parameter_selection" and result.get("report_path") is None:
        return None
    if result.get("status") == "validated" and proposal.action_type == "parameter_selection":
        path = result.get("config_path")
        if not isinstance(path, str) or not Path(path).is_file():
            return None
        config_hash = result.get("config_sha256")
        if not isinstance(config_hash, str) or not _SHA.fullmatch(config_hash):
            return None
        if _saved_artifact_digest(Path(path), MAX_REPORT) != config_hash:
            return None
        from processor_ci_configuration_contracts import load_core
        load_core(_bounded_json(Path(path), MAX_REPORT))
    return {**result, "proposal_digest": proposal.proposal_digest,
            "result_id": digest}


def _run_assisted_action(root: Path, report: dict, proposal, state: Path,
                         scratch: Path | None) -> dict:
    from processor_discover.core.phase6_mcp_actions import (
        run_parameter_selection, run_tool_requirement,
    )
    if proposal.action_type == "tool_requirement":
        result = run_tool_requirement(report, proposal, root)
    else:
        if scratch is None:
            raise RepairInputError("parameter validation requires a scratch root")
        # The search implementation emits progress on stdout; MCP responses
        # must remain one bounded JSON document. Its durable report holds the
        # actual diagnostics and invocations.
        with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink):
            result = run_parameter_selection(
                report, proposal, root, scratch / proposal.proposal_digest, state)
    _check_checkout(report, root)
    identity = {"proposal_digest": proposal.proposal_digest,
                "parent_report_id": proposal.report_id,
                "source_revision": proposal.source_revision,
                "action_type": proposal.action_type}
    payload = {"identity": identity, "result": result}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode()).hexdigest()
    data = json.dumps({**payload, "result_id": digest}, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()
    target = _assisted_result_path(state, proposal)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return {**result, "proposal_digest": proposal.proposal_digest,
            "result_id": digest}


# ---------------------------------------------------------------------------
# Proposal submission verification
# ---------------------------------------------------------------------------

def _ensure_proposal_submitted(state: Path, proposal) -> None:
    """Verify the canonical proposal file exists and matches its digest."""
    proposal_digest = proposal.proposal_digest
    _check_single_proposal(state, proposal_digest)
    target = _submitted_path(state, proposal)
    try:
        stored = _read_private_json(target, MAX_PROPOSAL)
    except (OSError, ValueError, UnicodeError) as exc:
        raise RepairInputError("proposal has not been submitted") from exc
    canonical = json.dumps(stored, sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected = json.dumps(proposal.raw, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if stored != proposal.raw or canonical != expected or hashlib.sha256(canonical).hexdigest() != proposal_digest:
        raise RepairInputError("stored proposal bytes do not match digest")


# ---------------------------------------------------------------------------
# State directory privacy check
# ---------------------------------------------------------------------------

def _state_is_private(state: Path) -> None:
    """Require an owner-only state directory for submitted repair evidence."""
    st = state.stat()
    if (not stat_module.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & 0o077 or st.st_mode & 0o700 != 0o700):
        raise RepairInputError("state directory must be owner-only")


# ---------------------------------------------------------------------------
# Operation handlers
# ---------------------------------------------------------------------------

def _handle_validate(args, root, report, proposal, state, proposal_path: Path) -> int:
    """Handle the validate operation with bounded revalidation."""
    veer_recipe = (proposal.action_type == "preparation_recipe"
                   and report.get("repo_name") == "Cores-VeeR-EH1")
    assisted = proposal.action_type in {"tool_requirement", "parameter_selection"}
    # Other actions remain proposal-only.
    if proposal.action_type != "patch" and not veer_recipe and not assisted:
        _reply({"status": "valid", "proposal_digest": proposal.proposal_digest,
                "execution": "pending_runner_integration"})
        return 0

    # Patch actions: verify proposal was submitted before any marker or I/O.
    _ensure_proposal_submitted(state, proposal)

    # Tool assessment probes a fixed host allowlist and needs no execution
    # scratch. Parameter, patch and preparation replay require separate space.
    if not args.scratch_root and proposal.action_type != "tool_requirement":
        _reply({"status": "input_error", "error": "scratch root required"})
        return 2
    scratch = None
    if args.scratch_root:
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
    if scratch is not None and (scratch == state or state in scratch.parents or scratch in state.parents):
        _reply({"status": "input_error", "error": "invalid scratch root"})
        return 2

    # Verify state directory is private.
    _state_is_private(state)

    # Now safe to acquire the atomic attempt marker.
    marker = _attempt_marker(state, proposal.proposal_digest)

    def saved_result():
        if assisted:
            return _read_assisted_result(state, proposal)
        if veer_recipe:
            from processor_discover.core.phase6_veer_mcp_runner import read_veer_mcp_result
            return read_veer_mcp_result(state, proposal)
        saved = _validate_saved_report(state, proposal)
        return None if saved is None else _save_validated_patch_config(
            root, report, proposal, state, scratch, saved)

    # If marker already exists, check for saved report.
    if marker.exists():
        saved = saved_result()
        if saved is not None:
            _reply(saved)
            return 0
        _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                "reason": "validation attempt already in progress"})
        return 0

    # Try to acquire the marker atomically.
    if not _try_acquire_attempt(state, proposal.proposal_digest):
        saved = saved_result()
        if saved is not None:
            _reply(saved)
            return 0
        _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                "reason": "validation attempt already in progress"})
        return 0

    # Run the bounded revalidation (creates output_path once).
    try:
        if assisted:
            _reply(_run_assisted_action(root, report, proposal, state, scratch))
            return 0
        if veer_recipe:
            from processor_discover.core.phase6_veer_mcp_runner import run_veer_mcp_recipe
            _reply(run_veer_mcp_recipe(parent=report, proposal=proposal,
                                       source_root=root, scratch_root=scratch,
                                       state_dir=state))
            return 0
        from processor_discover.core.phase6_revalidation import revalidate_patch
        result = revalidate_patch(
            report_path=Path(args.report),
            proposal_path=_submitted_path(state, proposal),
            source_root=root,
            scratch_root=scratch,
            output_path=state / (proposal.proposal_digest + "-revalidation.json"),
        )
        _reply(_save_validated_patch_config(root, report, proposal, state, scratch, result))
        return 0
    except Exception as exc:
        _reply({"status": "input_error", "error": str(exc)[:512]})
        return 2


def _handle_result(args, root, report, proposal, state) -> int:
    """Handle the result operation."""
    if (proposal.action_type == "preparation_recipe"
            and report.get("repo_name") == "Cores-VeeR-EH1"):
        _ensure_proposal_submitted(state, proposal)
        from processor_discover.core.phase6_veer_mcp_runner import read_veer_mcp_result
        saved = read_veer_mcp_result(state, proposal)
        if saved is not None:
            _reply(saved)
        elif _attempt_marker(state, proposal.proposal_digest).exists():
            _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                    "reason": "validation attempt in progress without report"})
        else:
            _reply({"status": "pending", "proposal_digest": proposal.proposal_digest})
        return 0
    if proposal.action_type in {"tool_requirement", "parameter_selection"}:
        _ensure_proposal_submitted(state, proposal)
        saved = _read_assisted_result(state, proposal)
        if saved is not None:
            _reply(saved)
        elif _attempt_marker(state, proposal.proposal_digest).exists():
            _reply({"status": "blocked", "proposal_digest": proposal.proposal_digest,
                    "reason": "validation attempt in progress without report"})
        else:
            _reply({"status": "pending", "proposal_digest": proposal.proposal_digest})
        return 0
    # Other non-patch actions remain pending runner integration.
    if proposal.action_type != "patch":
        _reply({"status": "pending_runner_integration", "proposal_digest": proposal.proposal_digest})
        return 0

    # Patch actions: verify proposal was submitted before reading.
    _ensure_proposal_submitted(state, proposal)

    # Read the saved bounded result without executing.
    marker = _attempt_marker(state, proposal.proposal_digest)
    if marker.exists():
        saved = _validate_saved_report(state, proposal)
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
                   {"source_input_digest": _reported_source_input_digest(report)} |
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
            data, truncated = _source_bytes(root, path, excerpt=True)
            digest = hashlib.sha256(data).hexdigest()
            expected = report.get("provenance", {}).get("source_digests", {}).get(path)
            if expected is not None and not truncated and digest != expected:
                raise RepairInputError("source file changed since report")
            source_text = data.decode("utf-8")
            if _FORBIDDEN.search(source_text):
                source_text = "[redacted]"
            _reply({"path": path, "sha256": None if truncated else digest,
                    "excerpt_sha256": digest if truncated else None,
                    "truncated": truncated, "text": source_text})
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
                _state_is_private(state)
            from processor_ci_configuration_contracts import load_repair_proposal
            proposal = load_repair_proposal(
                _bounded_json(Path(args.proposal), MAX_PROPOSAL))
            _pin(report, root, proposal)
            if args.operation == "propose":
                _check_single_proposal(state, proposal.proposal_digest)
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
                _state_is_private(state)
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
                _state_is_private(state)
                return _handle_result(args, root, report, proposal, state)
        return 0
    except (RepairInputError, OSError, ValueError, UnicodeError,
            subprocess.SubprocessError, ImportError) as exc:
        _reply({"status": "input_error", "error": str(exc)[:512]})
        return 2
