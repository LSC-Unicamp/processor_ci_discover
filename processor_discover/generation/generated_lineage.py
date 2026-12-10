"""Read-only provenance verification for reviewed HDL generators.

The producer has already exited before this adapter is called.  Exact command
and stderr evidence remains on the invocation records; lineage links those
records to ordered authored inputs and verified emitted RTL.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from processor_discover.core.api import CandidateInvocationRecord
from processor_discover.generation.preparation_isolation import ArtifactRejected, digest_preparation_artifact

_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class LineageFile:
    path: str
    sha256: str


@dataclass(frozen=True)
class LineageEdge:
    invocation_id: str
    invocation_index: int
    command: str
    outcome: str
    authored_sources: tuple[str, ...]
    generated_files: tuple[str, ...]


@dataclass(frozen=True)
class GeneratedLineage:
    lineage_id: str
    authored_sources: tuple[LineageFile, ...]
    generated_files: tuple[LineageFile, ...]
    edges: tuple[LineageEdge, ...]
    errors: tuple[str, ...]

    @property
    def publishable(self) -> bool:
        return bool(self.generated_files) and not self.errors and all(
            edge.outcome == "success" for edge in self.edges
        )

    def to_dict(self) -> dict:
        return {
            "lineage_id": self.lineage_id,
            "authored_sources": [vars(f) for f in self.authored_sources],
            "generated_files": [vars(f) for f in self.generated_files],
            "edges": [
                {
                    "invocation_id": e.invocation_id,
                    "invocation_index": e.invocation_index,
                    "command": e.command,
                    "outcome": e.outcome,
                    "authored_sources": list(e.authored_sources),
                    "generated_files": list(e.generated_files),
                }
                for e in self.edges
            ],
            "errors": list(self.errors),
        }


def _read_digest(root: Path, path: str) -> str:
    return digest_preparation_artifact(root, path, max_bytes=_MAX_ARTIFACT_BYTES)


def build_lineage(
    *,
    authored_root: Path,
    isolation_root: Path,
    authored_sources: Sequence[str],
    expected_generated_files: Sequence[str],
    invocations: Sequence[CandidateInvocationRecord],
    recipe_id: str,
) -> GeneratedLineage:
    """Verify ordered authored-to-invocation-to-artifact evidence.

    Both file lists use relative paths within their respective roots.  Missing,
    escaping, symlinked, oversized, or digest-mismatched files are excluded from
    trusted outputs and recorded as errors.  Failed invocations remain edges
    even when they emitted no artifact.  The stable ID uses ordered authored
    content, a reviewed recipe ID and normalized replay commands, never the
    scratch root or exact transient argv.
    """
    if not recipe_id or not authored_sources or not invocations:
        raise ValueError("recipe, authored sources and invocations are required")
    authored: list[LineageFile] = []
    generated: list[LineageFile] = []
    errors: list[str] = []
    edges: list[LineageEdge] = []
    if len(set(authored_sources)) != len(authored_sources):
        errors.append("duplicate authored source")
    if len(set(expected_generated_files)) != len(expected_generated_files):
        errors.append("duplicate expected generated file")
    for path in authored_sources:
        try:
            authored.append(LineageFile(path, _read_digest(authored_root, path)))
        except ArtifactRejected as exc:
            errors.append(f"authored source {path}: {exc}")

    # Map each reported artifact to its producing command without sorting away
    # the producer's order.  An unreported expected output is a failure.
    reported: dict[str, tuple[int, str]] = {}
    for position, invocation in enumerate(invocations):
        for path, digest in invocation.artifact_digests.items():
            parsed = Path(path)
            if not parsed.parts or parsed.is_absolute() or ".." in parsed.parts:
                errors.append(f"generated file escapes isolation root: {path}")
                continue
            if path in reported:
                errors.append(f"generated file {path} has multiple producers")
            else:
                reported[path] = (position, digest)
    for path in expected_generated_files:
        if path not in reported:
            errors.append(f"missing generated file evidence: {path}")
            continue
        _, recorded_digest = reported[path]
        try:
            actual_digest = _read_digest(isolation_root, path)
        except ArtifactRejected as exc:
            errors.append(f"generated file {path}: {exc}")
            continue
        if actual_digest != recorded_digest:
            errors.append(f"generated file digest mismatch: {path}")
            continue
        generated.append(LineageFile(path, actual_digest))

    valid_paths = {file.path for file in generated}
    for position, invocation in enumerate(invocations):
        produced = tuple(
            path for path in expected_generated_files
            if path in valid_paths and reported.get(path, (-1, ""))[0] == position
        )
        edges.append(LineageEdge(
            invocation_id=invocation.invocation_id,
            invocation_index=invocation.invocation_index or position + 1,
            command=invocation.command,
            outcome=invocation.outcome,
            authored_sources=tuple(authored_sources),
            generated_files=produced,
        ))
    if not generated:
        errors.append("no verified generated RTL")
    if any(inv.outcome != "success" for inv in invocations):
        errors.append("generator invocation failed")
    stable_payload = {
        "recipe_id": recipe_id,
        "authored": [(f.path, f.sha256) for f in authored],
        "generated": [(f.path, f.sha256) for f in generated],
        "commands": [inv.command for inv in invocations],
    }
    identity = hashlib.sha256(json.dumps(
        stable_payload, separators=(",", ":"), sort_keys=True
    ).encode()).hexdigest()
    return GeneratedLineage(identity, tuple(authored), tuple(generated),
                            tuple(edges), tuple(errors))
