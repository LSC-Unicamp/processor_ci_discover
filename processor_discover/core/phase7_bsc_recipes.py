"""Pure no-execution proposal adapter for BSC / core-script recipes.

Phase 7C — Generator recipes and environments (7C.1 / 7C.4).

This module extracts BSC recipe metadata from *reviewed* declarations or
captured invocations.  It never executes a script, never infers ``bsc`` from
language alone, and never invents neutral ``build_tool`` / ``scala_version``
values.  Unsupported or dynamic scripts remain explicit unreviewed / blocked
dispositions.

See the Phase 7 plan (docs/phase7-implementation-plan.md) and the review note
in docs/coordination-state.md that the initial Scala adapter incorrectly
inferred SBT for Bluespec projects.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BscRecipeProposal:
    """A single BSC / core-script recipe proposal.

    Fields
    ------
    recipe_id : str
        Stable identifier for the recipe (review reference or generated hash).
    tool : str
        Selected build tool — only ``bsc`` when backed by literal command or
        reviewed evidence.  Never inferred from language alone.
    target : str | None
        Explicit target or preset from the reviewed recipe.
    preset : str | None
        Named preset when the recipe declares one.
    authored_inputs : tuple[str, ...]
        Ordered source-file paths as authored in the recipe.
    declared_argv : tuple[str, ...]
        Argument vector declared in the recipe.  Empty tuple when absent.
    actual_argv : tuple[str, ...] | None
        Exact argv captured from a matching invocation.  Attached only when
        the invocation evidence matches the recipe's source and declared argv.
        Kept separate from *declared_argv*.
    source_ref : str | None
        SHA-256 digest of the source file(s) referenced by the recipe, or
        ``None`` when unavailable.
    build_tool : str | None
        Explicitly declared build tool for the generator environment, or
        ``None`` when not provided.  Never invented.
    scala_version : str | None
        Explicitly declared Scala version for the generator environment, or
        ``None`` when not provided.  Never invented.
    tool_environment : dict[str, str]
        Tool / environment claims extracted from evidence (bsc version, etc.).
    disposition : str
        One of ``reviewed``, ``unreviewed``, ``blocked``, ``unavailable``.
    review_reference : str | None
        External review reference (e.g. commit SHA, fixture ID).
    unresolved : tuple[str, ...]
        Fields that could not be resolved from the evidence.
    """

    recipe_id: str
    tool: str
    target: Optional[str] = None
    preset: Optional[str] = None
    authored_inputs: tuple[str, ...] = ()
    declared_argv: tuple[str, ...] = ()
    actual_argv: Optional[tuple[str, ...]] = None
    source_ref: Optional[str] = None
    build_tool: Optional[str] = None
    scala_version: Optional[str] = None
    tool_environment: dict[str, str] = field(default_factory=dict)
    disposition: str = "unreviewed"
    review_reference: Optional[str] = None
    unresolved: tuple[str, ...] = ()
    observed_inputs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BscRecipeSet:
    """Container for all BSC recipe proposals in a discovery run."""

    proposals: tuple[BscRecipeProposal, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"proposals": [p.to_dict() for p in self.proposals]}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _digest_file(path: Path) -> str:
    """Return lowercase SHA-256 hex of a file's contents.

    Raises FileNotFoundError / PermissionError when the file cannot be read;
    callers should catch and treat as unavailable.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _digest_strings(items: Sequence[str]) -> str:
    """Stable SHA-256 of concatenated, newline-joined strings."""
    return hashlib.sha256("\n".join(items).encode()).hexdigest()


def _validate_source_files(
    source_files: Sequence[str],
    root: Optional[Path],
) -> tuple[str, ...]:
    """Retain authored occurrences and reject paths escaping *root*."""
    result: list[str] = []
    for f in source_files:
        if not isinstance(f, str) or not f:
            raise ValueError("source_files entries must be non-empty strings")
        if root is not None:
            root_path = root.resolve()
            resolved = (root_path / f).resolve()
            if not resolved.is_relative_to(root_path):
                raise ValueError("source_files path escapes repository root")
            rel = resolved.relative_to(root_path).as_posix()
        else:
            rel = f
        result.append(rel)
    return tuple(result)


def _validate_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """Preserve exact argv order and repeated switches or values."""
    if not isinstance(argv, (list, tuple)) or any(not isinstance(a, str) for a in argv):
        raise ValueError("argv must be a sequence of strings")
    return tuple(argv)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_bsc_recipe_proposals(
    reviewed_recipes: Sequence[Mapping[str, Any]],
    *,
    repo_root: Optional[Path] = None,
) -> BscRecipeSet:
    """Build BSC recipe proposals from reviewed recipe declarations.

    Parameters
    ----------
    reviewed_recipes :
        Each mapping must contain at least ``"recipe_id"`` and ``"tool"``
        (which must be ``"bsc"``).  Optional keys include ``"target"``,
        ``"preset"``, ``"source_files"``, ``"argv"``,
        ``"build_tool"``, ``"scala_version"``, ``"review_reference"``,
        ``"tool_environment"``.
    repo_root :
        When provided, source files are validated to be relative to this root.

    Returns
    -------
    BscRecipeSet with one proposal per reviewed recipe.

    Raises
    ------
    ValueError
        On malformed input (missing required keys, unsupported tool, etc.).
    """
    if not reviewed_recipes:
        return BscRecipeSet()

    proposals: list[BscRecipeProposal] = []
    for recipe in reviewed_recipes:
        if not isinstance(recipe, Mapping):
            raise ValueError("each recipe must be a mapping")

        recipe_id = recipe.get("recipe_id")
        if not isinstance(recipe_id, str) or not recipe_id:
            raise ValueError("recipe_id is required and must be a non-empty string")

        tool = recipe.get("tool")
        if tool != "bsc":
            raise ValueError(f"unsupported tool for BSC recipe: {tool!r}")

        # Target / preset
        target = recipe.get("target")
        preset = recipe.get("preset")

        # Authored inputs
        source_files = recipe.get("source_files", [])
        if not isinstance(source_files, (list, tuple)):
            raise ValueError("source_files must be a list")
        authored_inputs = _validate_source_files(source_files, repo_root)

        # Declared argv
        declared_argv = _validate_argv(recipe.get("argv", []))

        # Source reference (digest)
        source_ref: Optional[str] = None
        if authored_inputs and repo_root is not None:
            try:
                source_ref = _digest_strings(
                    (
                        f + ":" + _digest_file(repo_root / f)
                        for f in authored_inputs
                    )
                )
            except (FileNotFoundError, PermissionError):
                source_ref = None

        # Environment fields — never invent
        build_tool = recipe.get("build_tool")
        scala_version = recipe.get("scala_version")
        tool_environment: dict[str, str] = {}
        env_raw = recipe.get("tool_environment")
        if isinstance(env_raw, dict):
            for k, v in env_raw.items():
                if isinstance(k, str) and isinstance(v, str):
                    tool_environment[k] = v

        # Disposition
        review_ref = recipe.get("review_reference")
        disposition = "reviewed" if review_ref else "unreviewed"

        # Unresolved fields
        unresolved: list[str] = []
        if target is None:
            unresolved.append("target")
        if preset is None:
            unresolved.append("preset")
        if source_ref is None and authored_inputs:
            unresolved.append("source_ref")

        proposals.append(BscRecipeProposal(
            recipe_id=recipe_id,
            tool=tool,
            target=target,
            preset=preset,
            authored_inputs=authored_inputs,
            declared_argv=declared_argv,
            actual_argv=None,  # attached later from matching invocation
            source_ref=source_ref,
            build_tool=build_tool,
            scala_version=scala_version,
            tool_environment=tool_environment,
            disposition=disposition,
            review_reference=review_ref,
            unresolved=tuple(unresolved),
        ))

    return BscRecipeSet(tuple(proposals))


def attach_actual_argv(
    recipe_set: BscRecipeSet,
    invocations: Sequence[Mapping[str, Any]],
) -> BscRecipeSet:
    """Attach actual argv to proposals whose sources match an invocation.

    Only attaches when the invocation's input files and command match the
    proposal's authored_inputs and declared_argv prefix.  The actual argv is
    kept separate from declared_argv.

    Parameters
    ----------
    recipe_set :
        A BscRecipeSet (may be modified in place; returns a new set).
    invocations :
        Each mapping must have ``"input_files"`` (list of strings) and
        ``"argv"`` (list of strings).  Optional ``"command"`` is matched
        against ``bsc``.

    Returns
    -------
    A new BscRecipeSet with actual_argv populated where matching.
    """
    new_proposals: list[BscRecipeProposal] = []
    for prop in recipe_set.proposals:
        matched = False
        for inv in invocations:
            if not isinstance(inv, dict):
                continue
            inv_command = inv.get("command", "")
            if inv_command != "bsc":
                continue
            inv_files = inv.get("input_files", [])
            if not isinstance(inv_files, list):
                continue
            inv_argv = inv.get("argv", [])
            if not isinstance(inv_argv, list):
                continue

            # Preserve occurrence count and order; a set match would attach
            # an unrelated invocation to a recipe with repeated inputs.
            if tuple(inv_files) != prop.authored_inputs:
                continue

            # Match: declared argv must be a prefix of actual argv
            if prop.declared_argv and not inv_argv[:len(prop.declared_argv)] == list(prop.declared_argv):
                continue

            # Match found — attach actual argv
            actual = tuple(str(a) for a in inv_argv)
            new_proposals.append(BscRecipeProposal(
                recipe_id=prop.recipe_id,
                tool=prop.tool,
                target=prop.target,
                preset=prop.preset,
                authored_inputs=prop.authored_inputs,
                declared_argv=prop.declared_argv,
                actual_argv=actual,
                source_ref=prop.source_ref,
                build_tool=prop.build_tool,
                scala_version=prop.scala_version,
                tool_environment=dict(prop.tool_environment),
                disposition=prop.disposition,
                review_reference=prop.review_reference,
                unresolved=prop.unresolved,
            ))
            matched = True
            break

        if not matched:
            new_proposals.append(BscRecipeProposal(
                recipe_id=prop.recipe_id,
                tool=prop.tool,
                target=prop.target,
                preset=prop.preset,
                authored_inputs=prop.authored_inputs,
                declared_argv=prop.declared_argv,
                actual_argv=None,
                source_ref=prop.source_ref,
                build_tool=prop.build_tool,
                scala_version=prop.scala_version,
                tool_environment=dict(prop.tool_environment),
                disposition=prop.disposition,
                review_reference=prop.review_reference,
                unresolved=prop.unresolved,
            ))

    return BscRecipeSet(tuple(new_proposals))


def classify_bsc_disposition(
    tool: str,
    language: str,
    has_reviewed_recipe: bool,
    has_invocation_evidence: bool,
    script_is_dynamic: bool = False,
) -> str:
    """Classify the disposition for a BSC recipe without executing anything.

    Rules
    -----
    - ``tool`` must be ``"bsc"`` to be considered BSC.
    - Language alone (e.g. ``".bsv"``) is insufficient — tool must be explicit.
    - Reviewed recipes with invocation evidence → ``reviewed``.
    - Reviewed recipes without evidence → ``unreviewed``.
    - Dynamic / unsupported scripts → ``blocked``.
    - Unknown tool → ``unavailable``.

    Parameters
    ----------
    tool :
        The build tool — must be ``"bsc"`` for BSC classification.
    language :
        The language identifier (e.g. ``"bluespec"``).  Used only for
        documentation; never used to infer tool.
    has_reviewed_recipe :
        Whether a reviewed recipe declaration exists.
    has_invocation_evidence :
        Whether a matching captured invocation exists.
    script_is_dynamic :
        Whether the script is dynamic / unreviewable.

    Returns
    -------
    One of ``"reviewed"``, ``"unreviewed"``, ``"blocked"``, ``"unavailable"``.
    """
    if tool != "bsc":
        return "unavailable"
    if script_is_dynamic:
        return "blocked"
    if has_reviewed_recipe and has_invocation_evidence:
        return "reviewed"
    if has_reviewed_recipe:
        return "unreviewed"
    return "unreviewed"


def build_bsc_recipe_from_invocation(
    *,
    command: str,
    argv: Sequence[str],
    input_files: Sequence[str],
    recipe_id: str,
    review_reference: Optional[str] = None,
) -> Optional[BscRecipeProposal]:
    """Build a BSC recipe proposal from a captured invocation record.

    Only accepts invocations where the command is ``"bsc"``.  Language alone
    is never used to infer the tool.

    Parameters
    ----------
    command :
        The command name — must be ``"bsc"``.
    argv :
        The full argv vector.
    input_files :
        Source files passed to the invocation.
    recipe_id :
        Stable identifier for the recipe.
    review_reference :
        Optional review reference.

    Returns
    -------
    A BscRecipeProposal, or ``None`` when the command is not ``"bsc"``.
    """
    if command != "bsc":
        return None

    return BscRecipeProposal(
        recipe_id=recipe_id,
        tool="bsc",
        target=None,
        preset=None,
        authored_inputs=(),
        declared_argv=(),
        actual_argv=_validate_argv(argv),
        source_ref=None,
        build_tool=None,
        scala_version=None,
        tool_environment={},
        disposition="reviewed" if review_reference else "unreviewed",
        review_reference=review_reference,
        unresolved=("target", "preset", "source_ref", "authored_inputs"),
        observed_inputs=_validate_source_files(input_files, None),
    )
