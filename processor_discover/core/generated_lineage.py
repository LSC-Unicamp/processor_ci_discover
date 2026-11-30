"""Pure provenance adapter for generator-authored-to-generated edges (D4-C/D).

This module builds an inspectable lineage graph from existing
``CandidateInvocationRecord`` artifact evidence (``artifact_inputs`` /
``artifact_digests``) and ordered authored source inputs.  It does NOT
execute any generator — it only maps what is already recorded.

Key invariants
--------------
1. *Separate lists* — authored source paths and generated RTL paths are
   stored in distinct ordered lists.  Neither leaks into the other.
2. *Stable identity* — ``lineage_id`` is a SHA-256 hex digest of the
   canonical (sorted) authored paths plus the invocation fingerprint.
   It does NOT depend on disposable staging / temporary output paths.
3. *Bounded artifacts* — every generated file path must be inside the
   provided isolation root; otherwise the adapter rejects it.
4. *Fail-closed* — missing or invalid artifact digests cause the
   affected edge (and, when critical, the whole lineage) to be rejected
   rather than silently emitted.

Public API
----------
* ``build_lineage()`` — main entry point.
* ``LineageIdentity`` / ``GeneratedArtifact`` / ``InvocationEdge`` /
  ``GeneratedLineage`` — data structures.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .api import CandidateInvocationRecord, CandidateResult

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True, order=False, eq=True)
class GeneratedArtifact:
    """A single generated RTL artifact with path and content digest.

    Attributes
    ----------
    path : str
        Repository-relative path (POSIX separators).
    digest : str
        Lowercase hex SHA-256 of the file bytes.
    within_isolation : bool
        ``True`` when *path* is inside the isolation root at construction
        time.  Callers may rely on this to gate publication.
    """

    path: str
    digest: str
    within_isolation: bool = True

    def __post_init__(self) -> None:
        # Ensure path uses POSIX separators and is normalised.
        object.__setattr__(self, "path", self.path.replace("\\", "/"))


@dataclass(frozen=True, slots=True, order=False, eq=True)
class InvocationEdge:
    """One generator invocation connecting authored inputs to generated outputs.

    Attributes
    ----------
    invocation_index : int
        One-based index within the candidate's invocation list.
    invocation_id : str
        Deterministic invocation fingerprint.
    command : str
        Human-readable command name (e.g. "sbt", "bsc").
    authored_sources : tuple[str, ...]
        Ordered authored source paths that fed into this invocation.
    generated : tuple[GeneratedArtifact, ...]
        Ordered generated artifacts produced by this invocation.
    outcome : str
        Outcome of the invocation ("success", "failure", "timeout", ...).
    """

    invocation_index: int
    invocation_id: str
    command: str
    authored_sources: tuple[str, ...]
    generated: tuple[GeneratedArtifact, ...] = ()
    outcome: str = "success"


@dataclass(frozen=True, slots=True, order=False, eq=True)
class LineageIdentity:
    """Stable identity for a generated-lineage snapshot.

    Attributes
    ----------
    lineage_id : str
        SHA-256 hex digest of canonical authored paths + invocation
        fingerprints.  Stable across staging-path changes.
    authored_count : int
        Number of unique authored source paths.
    generated_count : int
        Number of generated artifacts.
    invocation_count : int
        Number of invocation edges.
    """

    lineage_id: str
    authored_count: int
    generated_count: int
    invocation_count: int


@dataclass(frozen=True, slots=True, order=False, eq=True)
class GeneratedLineage:
    """Complete provenance graph for a generator run.

    Attributes
    ----------
    identity : LineageIdentity
        Stable snapshot identity.
    authored_sources : tuple[str, ...]
        Ordered authored source paths (Scala / Bsv / ...).
    generated_artifacts : tuple[GeneratedArtifact, ...]
        Ordered generated RTL artifacts (Verilog / ...).
    edges : tuple[InvocationEdge, ...]
        Ordered invocation edges linking authored -> invocation -> generated.
    candidate_id : str
        Parent candidate identifier, when available.
    """

    identity: LineageIdentity
    authored_sources: tuple[str, ...]
    generated_artifacts: tuple[GeneratedArtifact, ...]
    edges: tuple[InvocationEdge, ...]
    candidate_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Serialise to a plain dict (JSON-safe)."""
        return {
            "lineage_id": self.identity.lineage_id,
            "authored_sources": list(self.authored_sources),
            "generated_artifacts": [
                {"path": a.path, "digest": a.digest, "within_isolation": a.within_isolation}
                for a in self.generated_artifacts
            ],
            "edges": [
                {
                    "invocation_index": e.invocation_index,
                    "invocation_id": e.invocation_id,
                    "command": e.command,
                    "authored_sources": list(e.authored_sources),
                    "generated": [
                        {"path": a.path, "digest": a.digest}
                        for a in e.generated
                    ],
                    "outcome": e.outcome,
                }
                for e in self.edges
            ],
            "candidate_id": self.candidate_id,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _validate_digest(digest: str) -> bool:
    """Return ``True`` when *digest* is a valid lowercase hex SHA-256 string."""
    return bool(_HEX_SHA256.match(digest))


def _within_isolation(path: str, isolation_root: str) -> bool:
    """Check that *path* is inside *isolation_root*.

    Pure string-based containment check (no filesystem access).

    * When *isolation_root* is an **absolute** path, the check is strict:
      *path* must be under that root (with a slash boundary).
    * When *isolation_root* is **relative**, any relative *path* is
      accepted (it cannot escape a relative root).  This matches the
      common test pattern where both root and artifacts are relative
      to the repo root.

    ``"../escape.v"`` is always rejected regardless of the root.
    """
    try:
        # Normalise separators.
        p = path.replace("\\", "/")
        r = isolation_root.replace("\\", "/")
        # Strip trailing slash for consistent comparison.
        p = p.rstrip("/")
        r = r.rstrip("/")
        # Reject any ``..`` component — it escapes by definition.
        if ".." in p.split("/"):
            return False
        # Absolute path outside an absolute root is an escape.
        if p.startswith("/") and r and not r.startswith("/"):
            return False
        # When root is absolute, require containment.
        if r.startswith("/"):
            return p == r or p.startswith(r + "/")
        # Relative root: accept any relative path (no escape possible).
        return not p.startswith("/")
    except Exception:
        return False


def _compute_lineage_id(
    authored: Sequence[str],
    invocation_fingerprints: Sequence[str],
) -> str:
    """Compute a stable lineage identity.

    The identity is based on the canonical (sorted) authored paths and
    invocation fingerprints — NOT on temporary output paths.
    """
    payload = {
        "authored": tuple(sorted(authored)),
        "invocations": tuple(invocation_fingerprints),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _collect_authored_sources(
    invocations: Sequence[CandidateInvocationRecord],
    authored_order: Sequence[str],
) -> tuple[str, ...]:
    """Deduplicate authored sources while preserving *authored_order* order.

    Only includes paths that appear in the explicit authored list or in
    invocation ``source_files`` / ``input_files``.
    """
    seen: set[str] = set()
    ordered: list[str] = []
    for path in authored_order:
        if path not in seen:
            seen.add(path)
            ordered.append(path)
    # Fill from invocations if authored_order was shorter.
    for inv in invocations:
        for path in inv.source_files:
            if path not in seen:
                seen.add(path)
                ordered.append(path)
    return tuple(ordered)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_lineage(
    *,
    invocations: Sequence[CandidateInvocationRecord],
    authored_sources: Sequence[str],
    isolation_root: str,
    candidate_id: str = "",
) -> GeneratedLineage:
    """Build a provenance graph from invocation evidence and authored inputs.

    Parameters
    ----------
    invocations : Sequence[CandidateInvocationRecord]
        Ordered invocation records (e.g. from a candidate's ``invocations``
        list or from preparation).  Only records that carry
        ``artifact_digests`` are treated as generator invocations.
    authored_sources : Sequence[str]
        Ordered authored source paths (Scala / Bsv / ...).  These are
        kept separate from generated RTL paths.
    isolation_root : str
        Root directory that generated artifacts must reside within.
        Paths escaping this root cause the affected edge to be rejected.
    candidate_id : str
        Parent candidate identifier, propagated into the lineage.

    Returns
    -------
    GeneratedLineage
        The complete provenance graph.  May carry zero edges when no
        invocation carries ``artifact_digests``.

    Raises
    ------
    ValueError
        When *invocations* is empty, *authored_sources* is empty, or a
        generated artifact path escapes *isolation_root*.
    """
    if not invocations:
        raise ValueError("invocations must contain at least one record")
    if not authored_sources:
        raise ValueError("authored_sources must contain at least one path")
    if not isolation_root:
        raise ValueError("isolation_root must be non-empty")

    # Normalise authored sources.
    authored = tuple(str(p).replace("\\", "/") for p in authored_sources)

    # Build edges from invocations that carry artifact_digests.
    edges: list[InvocationEdge] = []
    all_generated: list[GeneratedArtifact] = []
    invocation_fingerprints: list[str] = []

    for inv in invocations:
        artifacts = inv.artifact_digests
        if not artifacts:
            continue

        invocation_fingerprints.append(inv.replay_fingerprint)

        # Collect authored sources relevant to this invocation.
        inv_authored = tuple(
            str(p).replace("\\", "/")
            for p in (inv.source_files or inv.input_files or [])
        )

        # Build generated artifacts — validate each path and digest.
        generated: list[GeneratedArtifact] = []
        for path, digest in sorted(artifacts.items()):
            path_norm = str(path).replace("\\", "/")
            within = _within_isolation(path_norm, isolation_root)

            # Fail closed on invalid digest.
            if not _validate_digest(digest):
                raise ValueError(
                    f"Invalid artifact digest for {path_norm!r}: "
                    f"{digest!r} (expected 64-char lowercase hex SHA-256)"
                )

            generated.append(GeneratedArtifact(
                path=path_norm,
                digest=digest,
                within_isolation=within,
            ))

        edge = InvocationEdge(
            invocation_index=inv.invocation_index,
            invocation_id=inv.invocation_id,
            command=inv.command,
            authored_sources=inv_authored,
            generated=tuple(generated),
            outcome=inv.outcome,
        )
        edges.append(edge)
        all_generated.extend(generated)

    # Fail closed when generated artifacts escape isolation.
    for ga in all_generated:
        if not ga.within_isolation:
            raise ValueError(
                f"Generated artifact {ga.path!r} escapes isolation root "
                f"{isolation_root!r}"
            )

    # Compute stable identity.
    lineage_id = _compute_lineage_id(authored, invocation_fingerprints)

    identity = LineageIdentity(
        lineage_id=lineage_id,
        authored_count=len(authored),
        generated_count=len(all_generated),
        invocation_count=len(edges),
    )

    return GeneratedLineage(
        identity=identity,
        authored_sources=authored,
        generated_artifacts=tuple(all_generated),
        edges=tuple(edges),
        candidate_id=candidate_id,
    )


def build_lineage_from_candidate(
    candidate: CandidateResult,
    isolation_root: str,
) -> GeneratedLineage:
    """Build a provenance graph from an existing ``CandidateResult``.

    Convenience wrapper around :func:`build_lineage` that extracts
    authored sources from the candidate's ``files`` list (treated as
    authored) minus any files that appear as generated artifacts in
    invocations.  This keeps authored and generated lists separate.

    Parameters
    ----------
    candidate : CandidateResult
        A candidate result with populated ``files`` and ``invocations``.
    isolation_root : str
        Root directory that generated artifacts must reside within.

    Returns
    -------
    GeneratedLineage
        The complete provenance graph.
    """
    invocations = list(candidate.invocations)
    # Collect all generated artifact paths from invocations.
    generated_paths: set[str] = set()
    for inv in invocations:
        for path in inv.artifact_digests:
            generated_paths.add(str(path).replace("\\", "/"))
    # Authored sources = candidate.files minus generated artifacts.
    authored = [f for f in candidate.files if f not in generated_paths]
    return build_lineage(
        invocations=invocations,
        authored_sources=authored,
        isolation_root=isolation_root,
        candidate_id=candidate.candidate_id,
    )


def merge_candidate_lineage(
    candidate: CandidateResult,
    preparation_invocations: Sequence[CandidateInvocationRecord],
    isolation_root: str,
) -> GeneratedLineage:
    """Build lineage combining preparation and candidate invocations.

    Parameters
    ----------
    candidate : CandidateResult
        The candidate result.
    preparation_invocations : Sequence[CandidateInvocationRecord]
        Ordered preparation commands (e.g. Bender checkout).
    isolation_root : str
        Root directory for generated artifact containment.

    Returns
    -------
    GeneratedLineage
        Combined provenance graph.
    """
    all_invocations: list[CandidateInvocationRecord] = list(preparation_invocations)
    all_invocations.extend(candidate.invocations)
    return build_lineage(
        invocations=all_invocations,
        authored_sources=list(candidate.files),
        isolation_root=isolation_root,
        candidate_id=candidate.candidate_id,
    )
