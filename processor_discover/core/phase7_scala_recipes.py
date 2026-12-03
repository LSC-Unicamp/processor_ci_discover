"""Pure Scala generator recipe metadata adapter (Phase 7C).

No execution.  This module records SBT/Mill recipe declarations and reviewed
selection metadata so that downstream adapters can distinguish declared recipe
from actual invocation and track unresolved or unavailable fields.

Key constraints
---------------
* Never claims execution happened and never synthesises neutral
  ``build_tool`` or ``scala_version`` values.
* ``declared_argv`` is the recipe declaration; ``actual_argv`` is populated
  only when a real invocation record is provided.
* ``unresolved`` fields are explicitly recorded rather than defaulted.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ScalaGeneratorRecipe:
    """Immutable snapshot of a Scala generator recipe declaration.

    Fields
    ------
    recipe_id : str
        Stable identifier for this recipe declaration.
    tool : str
        Build tool name.  One of ``"sbt"``, ``"mill"``, or ``"unresolved"``
        when the tool cannot be determined from the available evidence.
    target_or_preset : str | None
        SBT task / Mill target / preset identifier (e.g. ``"runMain Cpu"``,
        ``"Cpu.run"``, ``"default"``).  ``None`` when not specified.
    authored_inputs : tuple[str, ...]
        Ordered source files authored by the project that feed into this
        recipe.
    declared_argv : tuple[str, ...]
        The *declared* argument vector extracted from the build file or
        catalog.  This is a proposal, not proof of execution.
    actual_argv : tuple[str, ...]
        The *actual* argument vector recorded from an invocation.  Empty
        tuple when no invocation has been performed (pure declaration).
    source_ref : str | None
        Human-readable reference to where the recipe was discovered
        (file path, line, catalog entry key, etc.).
    tool_env : tuple[tuple[str, str], ...]
        Tool environment claims extracted from the repository or build file.
        Stored as an immutable sequence of (key, value) pairs so the frozen
        dataclass invariant is preserved.  Keys may include ``"jvm"``,
        ``"java_version"``, ``"sbt_version"``, ``"mill_version"``,
        ``"scala_version"``.  Values are strings when available; absent keys
        are simply omitted (never synthesised).
    unresolved_fields : tuple[str, ...]
        Explicitly unresolved fields that could not be determined.  Common
        values: ``"build_tool"``, ``"scala_version"``, ``"jvm"``.
    unavailable_fields : tuple[str, ...]
        Fields known to be unavailable for this recipe (e.g. because the
        toolchain is not installed, the build file is missing, or the
        invocation was blocked).
    review_state : str
        One of ``"reviewed"``, ``"unreviewed"``, ``"blocked"``.
    review_reference : str | None
        Optional reference to the review artifact (commit hash, PR number,
        design document ID, etc.).
    invocation_status : str
        Execution status of the recipe.  One of:

        * ``"declared_only"`` – recipe exists but has not been invoked.
        * ``"success"`` – invocation completed successfully.
        * ``"failure"`` – invocation failed.
        * ``"blocked"`` – invocation could not be attempted.
        * ``"unavailable"`` – required tool or environment is unavailable.
    """

    recipe_id: str
    tool: str
    target_or_preset: Optional[str]
    authored_inputs: tuple[str, ...]
    declared_argv: tuple[str, ...]
    actual_argv: tuple[str, ...] = field(default=tuple())
    source_ref: Optional[str] = None
    tool_env: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    unresolved_fields: tuple[str, ...] = field(default_factory=tuple)
    unavailable_fields: tuple[str, ...] = field(default_factory=tuple)
    review_state: str = "unreviewed"
    review_reference: Optional[str] = None
    invocation_status: str = "declared_only"

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "tool": self.tool,
            "target_or_preset": self.target_or_preset,
            "authored_inputs": list(self.authored_inputs),
            "declared_argv": list(self.declared_argv),
            "actual_argv": list(self.actual_argv),
            "source_ref": self.source_ref,
            "tool_env": dict(self.tool_env),
            "unresolved_fields": list(self.unresolved_fields),
            "unavailable_fields": list(self.unavailable_fields),
            "review_state": self.review_state,
            "review_reference": self.review_reference,
            "invocation_status": self.invocation_status,
        }


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

_VALID_TOOLS = {"sbt", "mill", "unresolved"}
_VALID_INVOCATION_STATUSES = {
    "declared_only", "success", "failure", "blocked", "unavailable",
}


def _validate_recipe(recipe: ScalaGeneratorRecipe) -> list[str]:
    """Return a list of validation error strings (empty when valid)."""
    errors: list[str] = []

    if not recipe.recipe_id or not isinstance(recipe.recipe_id, str):
        errors.append("recipe_id must be a non-empty string")

    if recipe.tool not in _VALID_TOOLS:
        errors.append(
            f"tool must be one of {_VALID_TOOLS}, got {recipe.tool!r}"
        )

    if recipe.target_or_preset is not None and not isinstance(
        recipe.target_or_preset, str
    ):
        errors.append("target_or_preset must be a string or None")

    for inp in recipe.authored_inputs:
        if not isinstance(inp, str) or not inp:
            errors.append(f"authored_inputs must contain non-empty strings, got {inp!r}")

    for arg in recipe.declared_argv:
        if not isinstance(arg, str) or not arg:
            errors.append(f"declared_argv must contain non-empty strings, got {arg!r}")

    for arg in recipe.actual_argv:
        if not isinstance(arg, str) or not arg:
            errors.append(f"actual_argv must contain non-empty strings, got {arg!r}")

    if recipe.source_ref is not None and not isinstance(recipe.source_ref, str):
        errors.append("source_ref must be a string or None")

    for key, value in recipe.tool_env:
        if not isinstance(key, str) or not key:
            errors.append(f"tool_env key must be a non-empty string, got {key!r}")
        if not isinstance(value, str):
            errors.append(
                f"tool_env value for {key!r} must be a string, got {type(value).__name__}"
            )

    for uf in recipe.unresolved_fields:
        if not isinstance(uf, str) or not uf:
            errors.append(f"unresolved_fields must contain non-empty strings, got {uf!r}")

    for af in recipe.unavailable_fields:
        if not isinstance(af, str) or not af:
            errors.append(f"unavailable_fields must contain non-empty strings, got {af!r}")

    if recipe.review_state not in ("reviewed", "unreviewed", "blocked"):
        errors.append(
            f"review_state must be one of reviewed/unreviewed/blocked, got {recipe.review_state!r}"
        )

    if recipe.review_reference is not None and not isinstance(
        recipe.review_reference, str
    ):
        errors.append("review_reference must be a string or None")

    if recipe.invocation_status not in _VALID_INVOCATION_STATUSES:
        errors.append(
            f"invocation_status must be one of {_VALID_INVOCATION_STATUSES}, "
            f"got {recipe.invocation_status!r}"
        )

    # Cross-field invariants
    # actual_argv is required only when execution actually occurred
    if recipe.invocation_status in ("success", "failure") and recipe.actual_argv == ():
        errors.append(
            "actual_argv must be non-empty when invocation_status is "
            f"{recipe.invocation_status!r}"
        )

    if recipe.invocation_status == "declared_only" and recipe.actual_argv:
        errors.append(
            "actual_argv must be empty when invocation_status is declared_only"
        )

    # Declared vs actual distinction
    if recipe.invocation_status in ("success", "failure") and recipe.tool == "unresolved":
        errors.append(
            "invocation_status success/failure with unresolved tool is inconsistent"
        )

    return errors


def validate_recipe(recipe: ScalaGeneratorRecipe) -> bool:
    """Return ``True`` when the recipe passes all validation checks."""
    return len(_validate_recipe(recipe)) == 0


# ---------------------------------------------------------------------------
# Factory helpers
# ---------------------------------------------------------------------------

def make_scala_recipe(
    *,
    recipe_id: str,
    tool: str,
    target_or_preset: Optional[str] = None,
    authored_inputs: Sequence[str] = (),
    declared_argv: Sequence[str] = (),
    source_ref: Optional[str] = None,
    tool_env: Optional[Dict[str, str]] = None,
    unresolved_fields: Sequence[str] = (),
    unavailable_fields: Sequence[str] = (),
    review_state: str = "unreviewed",
    review_reference: Optional[str] = None,
    invocation_status: str = "declared_only",
    actual_argv: Sequence[str] = (),
) -> ScalaGeneratorRecipe:
    """Build and validate a :class:`ScalaGeneratorRecipe`.

    Raises ``ValueError`` with all validation errors when the recipe is
    invalid.
    """
    # Auto-derive target_or_preset from declared_argv when not explicitly set
    effective_target = target_or_preset
    if effective_target is None and declared_argv:
        effective_target = _extract_target_or_preset(tool, declared_argv)

    recipe = ScalaGeneratorRecipe(
        recipe_id=recipe_id,
        tool=tool,
        target_or_preset=effective_target,
        authored_inputs=tuple(authored_inputs),
        declared_argv=tuple(declared_argv),
        actual_argv=tuple(actual_argv),
        source_ref=source_ref,
        tool_env=tuple(tool_env.items()) if isinstance(tool_env, dict) else tuple(tool_env or ()),
        unresolved_fields=tuple(unresolved_fields),
        unavailable_fields=tuple(unavailable_fields),
        review_state=review_state,
        review_reference=review_reference,
        invocation_status=invocation_status,
    )
    errors = _validate_recipe(recipe)
    if errors:
        raise ValueError(
            "invalid ScalaGeneratorRecipe:\n" + "\n".join(f"  - {e}" for e in errors)
        )
    return recipe


# ---------------------------------------------------------------------------
# Adaptation helpers
# ---------------------------------------------------------------------------

def adapt_catalog_recipe(
    *,
    recipe_id: str,
    catalog_recipe: Dict[str, Any],
    source_ref: Optional[str] = None,
    tool_env: Optional[Dict[str, str]] = None,
    unresolved_fields: Sequence[str] = (),
) -> ScalaGeneratorRecipe:
    """Adapt a catalog :class:`~processor_discover.core.catalog_proposals.RecipeProposal`
    into a :class:`ScalaGeneratorRecipe`.

    The catalog recipe is a *proposal* – this function records it as a
    *declared* recipe without claiming execution.
    """
    language = catalog_recipe.get("language", "")
    if language not in ("chisel",):
        raise ValueError(
            f"catalog recipe language {language!r} is not a supported Scala generator"
        )

    # Derive tool from language when not explicitly provided
    tool = catalog_recipe.get("tool") or _infer_tool_from_language(language)

    # Derive target/preset from argv when available
    declared_argv = tuple(catalog_recipe.get("argv", ()))
    target_or_preset = _extract_target_or_preset(tool, declared_argv)

    return make_scala_recipe(
        recipe_id=recipe_id,
        tool=tool,
        target_or_preset=target_or_preset,
        authored_inputs=catalog_recipe.get("source_files", ()),
        declared_argv=declared_argv,
        source_ref=source_ref,
        tool_env=tool_env or {},
        unresolved_fields=tuple(unresolved_fields),
        review_state=catalog_recipe.get("review_state", "unreviewed"),
        review_reference=catalog_recipe.get("review_reference"),
        invocation_status="declared_only",
    )


def adapt_invocation(
    recipe: ScalaGeneratorRecipe,
    invocation: Dict[str, Any],
) -> ScalaGeneratorRecipe:
    """Update a declared recipe with actual invocation evidence.

    Returns a **new** :class:`ScalaGeneratorRecipe` with populated
    ``actual_argv`` and updated ``invocation_status``.

    Parameters
    ----------
    recipe
        The original declared recipe (must be valid).
    invocation
        A dict with keys ``"command"``, ``"argv"``, ``"outcome"`` and
        optionally ``"reason"``.

    Raises
    ------
    ValueError
        When the invocation's command or tool does not match the recipe
        (identity check) or the recipe is invalid.
    """
    if not validate_recipe(recipe):
        raise ValueError("cannot adapt an invalid recipe")

    actual_argv = tuple(invocation.get("argv", []))
    command = invocation.get("command", "")
    outcome = invocation.get("outcome", "skipped")
    reason = invocation.get("reason", "")

    # A missing command or a substring such as "not-sbt" is not tool
    # identity. Successful/failed observations also need the actual argv to
    # match the declared recipe, including target and repeated arguments.
    try:
        command_tokens = shlex.split(command)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid invocation command") from exc
    if recipe.tool in ("sbt", "mill"):
        if not command_tokens or Path(command_tokens[0]).name != recipe.tool:
            raise ValueError(
                f"invocation command {command!r} does not match recipe tool {recipe.tool!r}"
            )
    if outcome in ("success", "failure"):
        if not actual_argv or Path(actual_argv[0]).name != recipe.tool:
            raise ValueError("actual argv does not match recipe tool")
        if recipe.declared_argv and actual_argv[:len(recipe.declared_argv)] != recipe.declared_argv:
            raise ValueError("actual argv does not match declared recipe")

    if outcome == "success":
        new_status = "success"
    elif outcome == "failure":
        new_status = "failure"
    elif outcome in ("blocked", "unavailable", "timeout", "interrupted"):
        new_status = "unavailable"
    elif outcome == "skipped":
        new_status = "blocked"
    else:
        new_status = "declared_only"

    return make_scala_recipe(
        recipe_id=recipe.recipe_id,
        tool=recipe.tool,
        target_or_preset=recipe.target_or_preset,
        authored_inputs=recipe.authored_inputs,
        declared_argv=recipe.declared_argv,
        actual_argv=actual_argv,
        source_ref=recipe.source_ref,
        tool_env=recipe.tool_env,
        unresolved_fields=recipe.unresolved_fields,
        unavailable_fields=recipe.unavailable_fields,
        review_state=recipe.review_state,
        review_reference=recipe.review_reference,
        invocation_status=new_status,
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _infer_tool_from_language(language: str) -> str:
    """Return the conventional build tool for a given Scala HDL language.

    Chisel *may* use SBT or Mill – without an explicit reviewed tool or
    literal argv executable we cannot safely infer one, so we record
    ``"unresolved"``.  Bluespec is not a Scala language (it uses BSC) and
    is therefore also unresolved.
    """
    # Neither Chisel nor Bluespec can be safely mapped to a single tool
    # without explicit reviewed evidence or a literal argv executable.
    return "unresolved"


def _extract_target_or_preset(
    tool: str, argv: Sequence[str]
) -> Optional[str]:
    """Derive a target/preset identifier from the declared argv.

    SBT: ``sbt runMain <MainClass>`` → ``runMain <MainClass>``
    Mill: ``mill <target>`` → ``<target>``

    When the tool is unresolved we do *not* synthesise a target/preset
    from arbitrary unknown argv – that would be an unreviewed guess.
    """
    if not argv:
        return None
    args = list(argv)
    if tool == "sbt" and len(args) >= 2 and args[0] == "sbt":
        return " ".join(args[1:])
    if tool == "mill" and len(args) >= 1 and args[0] == "mill":
        return " ".join(args[1:])
    # unresolved or unknown tool – do not synthesise from arbitrary argv
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

__all__ = [
    "ScalaGeneratorRecipe",
    "adapt_catalog_recipe",
    "adapt_invocation",
    "make_scala_recipe",
    "validate_recipe",
]
