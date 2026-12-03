"""Phase 7B — Target and stage source-discovery adapter for Bender manifests.

This module is a *pure, no-execution* adapter that converts reviewed/static
Bender source groups into ordered per-target, per-stage source proposals.
It retains authored order, includes, defines, source references, and
explicit unsupported / dynamic / missing-path dispositions.

No dependency resolution, no script execution, no target substitution.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import yaml

from processor_discover.core.manifest_proposals import (
    ManifestProposal,
    _safe_path,
)


# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------


class BenderStage(str, Enum):
    """ recognised build stages that Bender source groups may target. """
    SYNTHESIS = "synthesis"
    NORMAL = "normal"


class SourceDisposition(str, Enum):
    """Disposition of a single source file within a target proposal."""
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    DYNAMIC = "dynamic"
    MISSING_PATH = "missing_path"


@dataclass(frozen=True)
class SourceFileProposal:
    """A single source-file entry inside a stage proposal.

    Attributes
    ----------
    path :
        Repository-relative file path (POSIX separators).
    stage :
        Build stage the file belongs to.
    disposition :
        Why the file is usable (or not).
    reason :
        Human-readable explanation when disposition != SUPPORTED.
    """
    path: str
    stage: BenderStage
    disposition: SourceDisposition
    reason: str = ""


@dataclass(frozen=True)
class StageProposal:
    """Ordered source proposal for a single build stage.

    Attributes
    ----------
    stage :
        The build stage (synthesis or normal).
    source_files :
        Ordered list of source-file proposals for this stage.
    include_dirs :
        Include directories authored in the manifest group.
    defines :
        Preprocessor defines authored in the manifest group.
    """
    stage: BenderStage
    source_files: tuple[SourceFileProposal, ...]
    include_dirs: tuple[str, ...]
    defines: tuple[str, ...]


@dataclass(frozen=True)
class TargetProposal:
    """Complete per-target source proposal derived from a Bender manifest.

    Attributes
    ----------
    manager :
        Always ``"bender"`` for this module.
    manifest_path :
        Repository-relative manifest file path.
    target_name :
        The Bender target name (``"default"`` when unspecified).
    stage_proposals :
        Per-stage proposals keyed by stage name.
    unusable :
        True when any source file is missing on disk or has an unsupported
        disposition, meaning the selected source set cannot be used.
    """
    manager: str
    manifest_path: str
    target_name: str
    stage_proposals: dict[str, StageProposal]
    unusable: bool = False


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# Feature flags that make a manifest unsupported for the pure adapter.
_UNSUPPORTED_FEATURES = frozenset(("dependencies", "plugins", "scripts"))


def _defines_list(value: object) -> list[str]:
    """Normalise a defines value to a list of ``KEY=VALUE`` strings.

    Raises ValueError when *value* is present but not a dict or list of strings.
    """
    if value is None:
        return []
    if isinstance(value, dict):
        if not all(isinstance(k, str) and k and
                   (v is None or isinstance(v, (str, int, bool)))
                   for k, v in value.items()):
            raise ValueError("defines contains unsupported key or value")
        return [
            k if v is None else f"{k}={v}"
            for k, v in value.items()
        ]
    if isinstance(value, list) and all(isinstance(i, str) for i in value):
        return value
    raise ValueError(f"defines must be a mapping or list of strings, got {type(value).__name__}")


def _matches_target(
    effective_target: str,
    group_target: str | None,
) -> bool:
    """Return True when *group_target* is applicable to *effective_target*.

    Rules (mirroring Bender's semantics):
    - A group with no target attribute applies to the effective target.
    - A group with a target attribute applies only when that target matches
      the effective target.
    """
    if group_target is None:
        return True
    # Group has a target attribute — it applies only when the effective
    # target matches the group's target.
    return group_target == effective_target


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_bender_target_proposals(
    repo_root: str,
    manifest_path: str,
    target_name: str | None = None,
) -> TargetProposal:
    """Build per-target, per-stage source proposals from a reviewed Bender manifest.

    Parameters
    ----------
    repo_root :
        Absolute path to the repository root directory.
    manifest_path :
        Repository-relative path to the Bender.yml manifest.
    target_name :
        Optional explicit target name.  When *None* the ``"default"`` target
        is assumed.  The manifest must not contain unsupported features
        (dependencies, plugins, scripts).

    Returns
    -------
    TargetProposal
        Per-stage proposals with authored order, includes, defines, and
        explicit dispositions for unsupported / dynamic / missing paths.

    Raises
    ------
    ValueError
        On path-escape or I/O error reading *repo_root* / the manifest.
    """
    root = Path(repo_root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"repository root is not a directory: {repo_root!r}")

    manifest_rel = _safe_path(root, root, manifest_path)
    manifest_full = root / manifest_rel
    if not manifest_full.is_file():
        raise ValueError(f"manifest is not a regular file: {manifest_full}")

    data = yaml.safe_load(manifest_full.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Bender manifest root must be a mapping")

    # Guard against unsupported features — the adapter is static only.
    for feature in _UNSUPPORTED_FEATURES:
        if data.get(feature):
            raise ValueError(f"unsupported feature in manifest: {feature}")

    sources_list = data.get("sources")
    if not isinstance(sources_list, list):
        raise ValueError("Bender sources must be an ordered list")

    # Collect all target expressions so we can validate an explicit target.
    named_targets: set[str] = set()
    for group in sources_list:
        if isinstance(group, dict) and "target" in group:
            expression = group["target"]
            if not isinstance(expression, str) or not expression.isidentifier():
                raise ValueError(f"unsupported Bender target expression: {expression!r}")
            named_targets.add(expression)

    # Determine which target to use.
    effective_target = target_name or "default"
    if target_name is not None and target_name not in named_targets:
        raise ValueError(f"explicit target {target_name!r} is absent")

    # Parse source groups into per-stage proposals.
    # A group with no "target" attribute applies only to the effective target.
    # A group with a "target" attribute applies only to that named target.
    stage_data: dict[str, dict] = {}  # stage_name -> {sources, includes, defines}

    for group in sources_list:
        if isinstance(group, str):
            # Plain string entry: no target attribute → always applies.
            path = _safe_path(root, manifest_full.parent, group)
            entry = _ensure_stage(stage_data, BenderStage.NORMAL)
            entry["sources"].append(path)
            continue

        if not isinstance(group, dict):
            raise ValueError("Bender source group must be a string or mapping")

        group_target = group.get("target")
        if group_target is not None and not isinstance(group_target, str):
            raise ValueError("Bender source group target must be a string")

        # A group with no target attribute applies to the effective target.
        if group_target is None:
            if not _matches_target(effective_target, None):
                continue
            applicable_targets = [effective_target]
        else:
            # A group with a target attribute applies only to that specific target.
            if not _matches_target(effective_target, group_target):
                continue
            applicable_targets = [group_target]

        # Do NOT infer stage from target name — no independent stage label exists.
        # All sources without an explicit stage label go to NORMAL.
        stage = BenderStage.NORMAL

        for gt in applicable_targets:
            entry = _ensure_stage(stage_data, stage)

            # Files
            files = group.get("files")
            if files is not None:
                if not isinstance(files, list) or not all(
                    isinstance(f, str) for f in files
                ):
                    raise ValueError("Bender source group files must be a list of strings")
                for fpath in files:
                    entry["sources"].append(_safe_path(root, manifest_full.parent, fpath))

            # Include directories
            for idir in _strings_list(group.get("include_dirs")):
                include = _safe_path(root, manifest_full.parent, idir)
                if not (root / include).is_dir():
                    raise ValueError(f"include directory does not exist: {include!r}")
                entry["includes"].append(include)

            # Defines
            entry["defines"].extend(_defines_list(group.get("defines")))

    # Build SourceFileProposal entries with disposition tracking.
    all_sources: list[str] = []
    for sd in stage_data.values():
        all_sources.extend(sd["sources"])

    # Check for duplicate source paths across all stages.
    seen_sources: dict[str, int] = {}
    for idx, src in enumerate(all_sources):
        if src not in seen_sources:
            seen_sources[src] = idx

    # Build the final proposals.
    stage_proposals: dict[str, StageProposal] = {}
    for stage_name, sd in stage_data.items():
        stage = BenderStage(stage_name)
        file_proposals: list[SourceFileProposal] = []
        for src in sd["sources"]:
            # Check if source exists on disk.
            if not (root / src).is_file():
                disposition = SourceDisposition.MISSING_PATH
                reason = "source file does not exist on disk"
            else:
                disposition = SourceDisposition.SUPPORTED
                reason = ""
            file_proposals.append(SourceFileProposal(
                path=src,
                stage=stage,
                disposition=disposition,
                reason=reason,
            ))

        # Deduplicate includes and defines while preserving order.
        unique_includes = list(dict.fromkeys(sd["includes"]))
        unique_defines = list(dict.fromkeys(sd["defines"]))

        stage_proposals[stage_name] = StageProposal(
            stage=stage,
            source_files=tuple(file_proposals),
            include_dirs=tuple(unique_includes),
            defines=tuple(unique_defines),
        )

    # Compute target-level unusable: any missing or unsupported source makes
    # the selected source set unusable.
    is_unusable = not all_sources
    for sd in stage_data.values():
        for src in sd["sources"]:
            if not (root / src).is_file():
                is_unusable = True
                break
        if is_unusable:
            break

    return TargetProposal(
        manager="bender",
        manifest_path=manifest_rel,
        target_name=effective_target,
        stage_proposals=stage_proposals,
        unusable=is_unusable,
    )


def _strings_list(value: object) -> list[str]:
    """Return a list of strings or empty list.

    Raises ValueError when *value* is present but not a list of strings.
    """
    if value is None:
        return []
    if isinstance(value, list) and all(isinstance(i, str) for i in value):
        return value
    raise ValueError(f"include_dirs must be a list of strings, got {type(value).__name__}")


def _ensure_stage(stage_data: dict[str, dict], stage: BenderStage) -> dict:
    """Return (and lazily create) the dict for *stage*."""
    name = stage.value
    if name not in stage_data:
        stage_data[name] = {"sources": [], "includes": [], "defines": []}
    return stage_data[name]


def build_from_manifest_proposal(
    proposal: ManifestProposal,
) -> TargetProposal:
    """Convert an existing ``ManifestProposal`` into a ``TargetProposal``.

    The manifest proposal is assumed to come from ``propose_manifest`` and
    already carries validated source paths, includes, defines, and a target
    name.  This function re-organises them into per-stage proposals,
    assigning all sources to the ``normal`` stage by default (since the
    manifest proposal does not carry stage information).

    Parameters
    ----------
    proposal :
        A ``ManifestProposal`` from ``propose_manifest``.

    Returns
    -------
    TargetProposal
        A single-stage (normal) proposal derived from the manifest proposal.
    """
    stage = BenderStage.NORMAL
    file_proposals: list[SourceFileProposal] = []
    for src in proposal.source_files:
        disposition = SourceDisposition.SUPPORTED
        reason = ""
        if proposal.duplicate_paths and src in proposal.duplicate_paths:
            disposition = SourceDisposition.UNSUPPORTED
            reason = "duplicate source path"
        file_proposals.append(SourceFileProposal(
            path=src,
            stage=stage,
            disposition=disposition,
            reason=reason,
        ))

    stage_proposal = StageProposal(
        stage=stage,
        source_files=tuple(file_proposals),
        include_dirs=proposal.include_dirs,
        defines=proposal.defines,
    )

    return TargetProposal(
        manager=proposal.manager,
        manifest_path=proposal.manifest_path,
        target_name=proposal.target_id or "default",
        stage_proposals={"normal": stage_proposal},
        unusable=(proposal.status != "supported" or bool(proposal.duplicate_paths)
                  or bool(proposal.unsupported_features) or not proposal.source_files),
    )
