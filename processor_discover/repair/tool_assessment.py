"""Assemble pinned tool requirements, bounded host observations, and compatibility.

The caller pins source bytes and failed invocation records.  This adapter only
asks the fixed host probe for versions; it never executes a build or generator.
An inconclusive probe has its own ``probe_unknown`` row, so it cannot become a
false compatibility match or a false missing-tool finding.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Sequence

from processor_discover.repair.tool_compatibility import (
    ToolCompatibilityResult,
    _is_valid_version,
    propose_tool_compatibility,
)
from processor_discover.repair.tool_probe import (
    ToolVersionProbeResults,
    probe_installed_tool_versions,
)
from processor_discover.repair.tool_requirements import (
    MAX_DIAGNOSTIC_CHARS,
    MAX_SOURCE_BYTES,
    ToolRequirementsResult,
    propose_tool_requirements,
)


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_FAILED = frozenset({"failure", "blocked", "timeout"})


def invocation_digest(record: dict[str, Any]) -> str:
    """Hash the exact JSON invocation supplied to the extractor."""
    try:
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("invocation must be JSON serializable") from exc
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ToolAssessment:
    requirements: ToolRequirementsResult
    probes: ToolVersionProbeResults
    compatibility: ToolCompatibilityResult

    def to_dict(self) -> dict[str, Any]:
        return {
            "requirements": self.requirements.to_dict(),
            "probes": self.probes.to_dict(),
            "compatibility": self.compatibility.to_dict(),
        }


def _check_digest(value: str, label: str) -> None:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")


def _source_paths(repo_root: str, source_hashes: dict[str, str]) -> list[str]:
    root = Path(repo_root).resolve()
    if not root.is_dir() or not isinstance(source_hashes, dict):
        raise ValueError("repo_root and source_hashes must identify a repository and pins")
    paths: list[str] = []
    for name, digest in source_hashes.items():
        _check_digest(digest, f"source {name!r} pin")
        if not isinstance(name, str) or not name or Path(name).is_absolute():
            raise ValueError("source pin path must be relative")
        relative = Path(name)
        if ".." in relative.parts or relative.as_posix() != name:
            raise ValueError("source pin path must be normalized")
        path = root / relative
        if any((root / Path(*relative.parts[:i])).is_symlink()
               for i in range(1, len(relative.parts) + 1)):
            raise ValueError(f"source {name!r} is symlinked")
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError(f"source {name!r} is unavailable or outside root")
        with path.open("rb") as handle:
            content = handle.read(MAX_SOURCE_BYTES + 1)
        if len(content) > MAX_SOURCE_BYTES or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"source {name!r} differs from its bounded pin")
        paths.append(name)
    return paths


def assess_tool_compatibility(
    repo_root: str,
    source_hashes: dict[str, str],
    failed_invocations: Sequence[dict[str, Any]],
    invocation_hashes: dict[str, str],
    report_invocation_id: str | None = None,
    diagnostic_text: str = "",
    diagnostic_hash: str | None = None,
) -> ToolAssessment:
    """Assess exact pinned evidence against versions observed on this host.

    ``source_hashes`` uses normalized repository-relative paths.  Each failed
    invocation must have a unique ID and the SHA-256 of its canonical JSON
    record in ``invocation_hashes``.  Nonempty diagnostics also need a pin.
    The returned probe records are the host observation used for every row.
    """
    if not isinstance(source_hashes, dict) or not isinstance(invocation_hashes, dict):
        raise ValueError("source and invocation pins must be dictionaries")
    if not isinstance(failed_invocations, (list, tuple)):
        raise ValueError("failed_invocations must be a sequence")
    if not source_hashes and not failed_invocations:
        raise ValueError("at least one pinned source or failed invocation is required")
    if len(source_hashes) + len(failed_invocations) > 4096:
        raise ValueError("too many evidence records")
    paths = _source_paths(repo_root, source_hashes)
    if not isinstance(diagnostic_text, str) or len(diagnostic_text) > MAX_DIAGNOSTIC_CHARS:
        raise ValueError("diagnostic text exceeds the evidence bound")
    if diagnostic_text:
        _check_digest(diagnostic_hash, "diagnostic pin")
        if hashlib.sha256(diagnostic_text.encode("utf-8")).hexdigest() != diagnostic_hash:
            raise ValueError("diagnostic differs from its pin")
    elif diagnostic_hash is not None:
        raise ValueError("diagnostic pin supplied without text")

    ids: set[str] = set()
    for record in failed_invocations:
        if not isinstance(record, dict):
            raise ValueError("failed invocation must be a record")
        identity = record.get("invocation_id")
        if not isinstance(identity, str) or not identity or identity in ids:
            raise ValueError("failed invocation IDs must be unique and nonempty")
        if record.get("outcome") not in _FAILED:
            raise ValueError("invocation must have a failed outcome")
        _check_digest(invocation_hashes.get(identity), f"invocation {identity!r} pin")
        if invocation_digest(record) != invocation_hashes[identity]:
            raise ValueError(f"invocation {identity!r} differs from its pin")
        ids.add(identity)
    if set(invocation_hashes) != ids:
        raise ValueError("invocation pins must exactly cover failed records")
    if report_invocation_id is not None and report_invocation_id not in ids:
        raise ValueError("report invocation ID is not among pinned failed records")

    requirements = propose_tool_requirements(
        repo_root, paths, failed_invocations, diagnostic_text, report_invocation_id
    )
    # Reject source mutation between pin verification and extraction.
    for req in requirements.requirements:
        if req.source_path and req.source_hash != source_hashes.get(req.source_path):
            raise ValueError("source changed during requirement extraction")
        if req.invocation_id and req.invocation_id not in ids:
            raise ValueError("requirement has unpinned invocation provenance")

    names = list(dict.fromkeys(req.tool_name for req in requirements.requirements))
    probes = probe_installed_tool_versions(names)
    observed = {p.tool_name: p for p in probes.results}
    if len(observed) != len(names) or set(observed) != set(names):
        raise ValueError("host probe did not return one observation per required tool")
    installed: dict[str, str | None] = {}
    unknown: set[str] = set()
    for name in names:
        probe = observed[name]
        if probe.disposition == "installed":
            if probe.version is not None and _is_valid_version(probe.version):
                installed[name] = probe.version
            else:
                unknown.add(name)
        elif probe.disposition == "unavailable":
            if probe.version is not None:
                raise ValueError("unavailable probe cannot carry a version")
        elif probe.disposition in {"unprobed", "error"}:
            unknown.add(name)
        else:
            raise ValueError("host probe returned an invalid disposition")
        if name in {"sbt", "mill"} and (probe.disposition != "unprobed" or probe.argv):
            raise ValueError("sbt and mill must remain unprobed")

    compatibility = propose_tool_compatibility(requirements, installed)
    rows = []
    for row in compatibility.rows:
        if row.tool_name in unknown and row.disposition not in {"conflict", "unsupported"}:
            probe = observed[row.tool_name]
            row = replace(row, disposition="probe_unknown", installed_version=None,
                          reason=f"Host probe for {row.tool_name} is {probe.disposition}; "
                                 "installed version or availability is unproved")
        rows.append(row)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.disposition] = counts.get(row.disposition, 0) + 1
    blocked = [r for r in rows if r.disposition in
               {"missing", "mismatched", "conflict", "unsupported"}]
    overall = "blocked" if blocked else (
        "matched" if rows and all(r.disposition == "matched" for r in rows) else "unknown"
    )
    compatibility = replace(compatibility, rows=rows, status_counts=counts,
                            blocked_rows=blocked, overall_status=overall)
    return ToolAssessment(requirements, probes, compatibility)


__all__ = ["ToolAssessment", "assess_tool_compatibility", "invocation_digest"]
