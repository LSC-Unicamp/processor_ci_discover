"""Bounded replay of an admitted neutral Verilator lint job on a new checkout.

The prior config is an immutable input. A new receipt records the new source
revision and exact replay; it never rewrites or silently updates that config.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator

from processor_discover.core.config_generator import (
    _static_default_after_missing_fusesoc, _static_manifest_selection,
)
from processor_discover.reporting.output import collect_provenance
from processor_discover.runners.verilator_runner import _run


_CORE_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "core-config-v1.1.json"
_RECEIPT_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "core-revalidation-v1.json"
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}\Z")
_MAX_INPUT = 4 * 1024 * 1024


def _read_json(path: Path) -> tuple[dict[str, Any], str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_INPUT:
        raise ValueError(f"input is missing, symlinked or too large: {path}")
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("revalidation input must be a JSON object")
    return value, hashlib.sha256(raw).hexdigest()


def _selected_path(root: Path, name: str, *, directory: bool = False) -> Path:
    if not isinstance(name, str) or not name or "\\" in name or any(ord(c) < 32 for c in name):
        raise ValueError("invalid selected source path")
    part = PurePosixPath(name)
    if part.is_absolute() or ".." in part.parts or part.as_posix() != name:
        raise ValueError("selected source path escapes checkout")
    path = root
    for component in part.parts:
        path = path / component
        if path.is_symlink():
            raise ValueError("selected source path contains a symlink")
    if (not path.is_dir() if directory else not path.is_file()):
        raise ValueError("selected source path is unavailable")
    return path


def _source_provenance(root: Path, paths: list[str]) -> tuple[str, dict[str, str], str]:
    evidence = collect_provenance(str(root), source_files=paths)
    revision = evidence.get("repository_revision")
    if (evidence.get("repository_dirty") is not False or not isinstance(revision, str)
            or _SHA.fullmatch(revision) is None):
        raise ValueError("new checkout must be a clean Git repository root")
    digests = evidence.get("source_digests") or {}
    if set(digests) != set(paths) or any(re.fullmatch(r"[0-9a-f]{64}", value) is None
                                       for value in digests.values()):
        raise ValueError("selected source digest is unavailable")
    return revision, digests, evidence.get("tool_versions", {}).get("verilator", "unavailable")


def _job(config: dict[str, Any], report: dict[str, Any], config_sha: str) -> dict[str, Any]:
    schema = json.loads(_CORE_SCHEMA.read_text(encoding="utf-8"))
    error = next(iter(Draft202012Validator(schema).iter_errors(config)), None)
    if error is not None:
        raise ValueError(f"invalid neutral config: {error.message}")
    if config.get("preparation") or config.get("design", {}).get("selected_values"):
        raise ValueError("generated or selected-parameter configs require a separate replay path")
    sources = config.get("source_sets") or {}
    files = sources.get("files")
    includes = sources.get("include_dirs", [])
    top = (config.get("elaboration") or {}).get("top")
    options = (config.get("tool_options") or {}).get("simulation") or {}
    defines = options.get("defines", [])
    flags = (options.get("flags") or {}).get("verilator", [])
    if (not isinstance(files, list) or not files or any(
            not isinstance(name, str) or Path(name).suffix.lower() not in {".v", ".sv"}
            for name in files) or len(files) != len(set(files))
            or not isinstance(top, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top)
            or sources.get("stages") or sources.get("source_files") and sources["source_files"] != files):
        raise ValueError("revalidation supports one direct Verilog/SV source selection")
    if (report.get("final_status") != "success" or report.get("source_pin_reusable") is not True
            or report.get("source_dirty") is not False
            or report.get("repository_url") != config.get("repository")
            or config.get("source_revision", report.get("source_revision")) != report.get("source_revision")
            or not isinstance(report.get("source_revision"), str)
            or _SHA.fullmatch(report["source_revision"]) is None
            or (report.get("canonical_config_artifact") or {}).get("sha256") != config_sha):
        raise ValueError("prior report does not pin this neutral config and source")
    candidate = report.get("successful_candidate") or {}
    if (candidate.get("status") != "compilation_success" or candidate.get("top_module") != top
            or candidate.get("files") != files or candidate.get("include_dirs") != includes):
        raise ValueError("prior selected candidate differs from neutral config")
    invocations = [item for item in candidate.get("invocations", [])
                   if item.get("command") == "verilator" and item.get("outcome") == "success"]
    if len(invocations) != 1:
        raise ValueError("revalidation requires one successful prior Verilator job")
    invocation = invocations[0]
    argv = invocation.get("argv")
    if (not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv)
            or not argv or argv[0] != "verilator" or "--lint-only" not in argv
            or any(arg in argv for arg in ("--build", "--binary", "--cc", "--exe"))
            or argv[-len(files):] != files or invocation.get("source_files") != files
            or invocation.get("include_dirs") != includes
            or argv.count("--top-module") != 1 or argv.index("--top-module") + 1 >= len(argv)
            or argv[argv.index("--top-module") + 1] != top):
        raise ValueError("prior frontend argv differs from selected source and top")
    actual_defines = [arg[2:] for arg in argv if arg.startswith("-D")]
    actual_includes = [arg[2:] for arg in argv if arg.startswith("-I") and len(arg) > 2]
    if actual_defines != defines or actual_includes != includes or any(flag not in argv for flag in flags):
        raise ValueError("prior frontend options differ from neutral config")
    controls = {"--lint-only", "-Wall", "-Wno-fatal", "--no-timing",
                "-Wno-PROCASSWIRE", "--relative-includes", "--sv", "--language",
                "1800-2023", "1800-2017", "1364-2005", "--top-module", top}
    for arg in argv[1:-len(files)]:
        if (arg not in controls and not re.fullmatch(r"-Wno-[A-Za-z0-9_]+", arg)
                and not re.fullmatch(r"-D[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.+\-]+)?", arg)
                and not (arg.startswith("-I") and arg[2:] in includes)):
            raise ValueError("prior frontend argv uses an unsupported replay option")
    return {"files": files, "include_dirs": includes, "top": top,
            "defines": defines, "flags": flags, "argv": argv,
            "prior_invocation_id": invocation.get("invocation_id")}


def _write_atomic(path: Path, content: bytes) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".revalidate-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def revalidate_core(
    config_path: str | Path, prior_report_path: str | Path,
    local_repo: str | Path, output_dir: str | Path, *, timeout: float = 60,
) -> dict[str, Any]:
    """Replay a pinned lint job and write one receipt; raise on unsafe input."""
    config_path = Path(config_path)
    report_path = Path(prior_report_path)
    root = Path(local_repo)
    output = Path(output_dir)
    if config_path.is_symlink() or report_path.is_symlink() or root.is_symlink() or output.is_symlink():
        raise ValueError("revalidation inputs and output directory may not be symlinks")
    config_path = config_path.resolve(strict=True)
    report_path = report_path.resolve(strict=True)
    root = root.resolve(strict=True)
    output = output.resolve()
    if output == root or output.is_relative_to(root) or output == config_path.parent:
        raise ValueError("receipt directory must be separate from checkout and config")
    config, config_sha = _read_json(config_path)
    report, report_sha = _read_json(report_path)
    job = _job(config, report, config_sha)
    for name in job["files"]:
        _selected_path(root, name)
    for name in job["include_dirs"]:
        _selected_path(root, name, directory=True)
    manifest = report.get("manifest_selection") or {}
    manifest_path = manifest.get("manifest_path")
    if not (manifest_path and manifest.get("manager") == "fusesoc"
            and manifest.get("target") == "default"
            and manifest.get("source_files") == job["files"]
            and manifest.get("include_dirs") == job["include_dirs"]):
        raise ValueError("revalidation currently requires a source-backed CAPI default selection")
    _selected_path(root, manifest_path)
    current_record, _, _, _ = _static_manifest_selection(str(root), None)
    fallback = _static_default_after_missing_fusesoc(str(root), current_record or {})
    if (fallback is None or fallback[0]["source_files"] != job["files"]
            or fallback[0]["include_dirs"] != job["include_dirs"]
            or fallback[0]["defines"] != manifest.get("defines")):
        raise ValueError("new CAPI default source closure differs from admitted config")
    # Directory entries have no byte digest; they are checked for identity above.
    source_paths = [*job["files"], manifest_path]
    revision, digests, tool_version = _source_provenance(root, source_paths)
    if timeout <= 0 or timeout > 300:
        raise ValueError("timeout must be in (0, 300] seconds")
    code, log = _run(job["argv"], str(root), timeout=timeout)
    after_revision, after_digests, after_tool_version = _source_provenance(root, source_paths)
    unchanged = (revision == after_revision and digests == after_digests
                 and tool_version == after_tool_version)
    inputs_unchanged = (
        hashlib.sha256(config_path.read_bytes()).hexdigest() == config_sha
        and hashlib.sha256(report_path.read_bytes()).hexdigest() == report_sha
    )
    passed = (code == 0 and unchanged and inputs_unchanged
              and "[OUTPUT_LIMIT]" not in log and "[TIMEOUT]" not in log)
    receipt: dict[str, Any] = {
        "kind": "core-revalidation", "schema_version": "1.0",
        "status": "validated" if passed else "blocked",
        "config_key": config["config_key"], "repository": config["repository"],
        "config_sha256": config_sha, "prior_report_sha256": report_sha,
        "prior_source_revision": report["source_revision"], "new_source_revision": revision,
        "source_digests": digests, "effective_job": job,
        "frontend": {"exit_code": code, "outcome": "success" if passed else "failure",
                     "tool_version": tool_version,
                     "log_sha256": hashlib.sha256(log.encode()).hexdigest()},
        "checkout_unchanged_during_run": unchanged,
        "inputs_unchanged_during_run": inputs_unchanged,
        "scope": "exact Verilator lint replay; CFG-02 consumer comparison remains proposed",
    }
    receipt_schema = json.loads(_RECEIPT_SCHEMA.read_text(encoding="utf-8"))
    error = next(iter(Draft202012Validator(receipt_schema).iter_errors(receipt)), None)
    if error is not None:
        raise ValueError(f"invalid revalidation receipt: {error.message}")
    output.mkdir(parents=True, exist_ok=True)
    if output.is_symlink():
        raise ValueError("receipt directory is symlinked")
    _write_atomic(output / "frontend.log", log.encode())
    _write_atomic(output / "receipt.json", (json.dumps(receipt, indent=2) + "\n").encode())
    return {"status": receipt["status"], "result_schema_version": "1.0",
            "config_sha256": config_sha, "prior_source_revision": report["source_revision"],
            "new_source_revision": revision,
            "receipt_path": str(output / "receipt.json"), "log_path": str(output / "frontend.log")}
