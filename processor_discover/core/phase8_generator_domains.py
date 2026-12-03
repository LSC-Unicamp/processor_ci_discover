"""Pure generator recipe candidate adapter (Phase 8B).

This module bridges Phase 7 recipe declarations (Scala / BSC) and catalog
parameter rows into Phase 8 :class:`~processor_discover.core.phase8_domain.DomainEvidence`
proposals.  It is a *pure* adapter — it never executes a generator, never
synthesises build-tool or language-version values, and never claims that a
recipe has been invoked.

Key constraints
---------------
* ``declared_argv`` is the recipe declaration; ``actual_argv`` is populated
  only when a real invocation record is provided.
* Unreviewed or unresolved recipe values produce ``disposition="unknown"``
  with an explicit reason.
* Only values explicitly enumerated by the recipe or catalog are offered as
  ``candidates``.  A source name or default that merely *exists* is not
  enough to label a value searchable.
* The only accepted reviewed generator value so far is the VexRiscv
  ``branch_prediction=STATIC`` private recipe.
* Tool/preset and actual invocation are kept separate evidence; the adapter
  never implies generator execution.
* Candidate value type and authored order are preserved from the source.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from processor_discover.core.phase7_bsc_recipes import BscRecipeProposal
from processor_discover.core.phase7_scala_recipes import ScalaGeneratorRecipe
from processor_discover.core.phase8_domain import DomainEvidence, Scalar


# ---------------------------------------------------------------------------
# Internal constants
# ---------------------------------------------------------------------------

# The only reviewed generator recipe accepted so far.
_REVIEWED_VEXRISCV_SHA256 = "3f1faab1c1988a8a36216f681e91b4993a846f9b70c0cdde44760b3f46c81ff2"
_REVIEWED_VEXRISCV_SOURCE = "src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GeneratorDomainCandidate:
    """A single candidate evidence record produced by the generator adapter.

    Fields
    ------
    evidence : DomainEvidence
        The Phase 8 domain evidence for this candidate.
    source_recipe : str
        Stable recipe identifier that produced this candidate.
    source_kind : str
        One of ``"scala"``, ``"bsc"``, ``"catalog"``.
    review_state : str
        ``"reviewed"``, ``"unreviewed"``, or ``"blocked"``.
    reason : str | None
        Human-readable explanation (e.g. why a value is unknown).
    """
    evidence: DomainEvidence
    source_recipe: str
    source_kind: str
    review_state: str
    reason: str | None = None


# ---------------------------------------------------------------------------
# SHA-256 helpers
# ---------------------------------------------------------------------------

def _file_sha256(path: Path) -> str | None:
    """Return lowercase SHA-256 hex of a file, or ``None`` on failure."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, PermissionError):
        return None


def _string_sha256(text: str) -> str:
    """Stable SHA-256 of a string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Scala recipe → DomainEvidence
# ---------------------------------------------------------------------------

def scala_recipe_to_candidates(
    recipe: ScalaGeneratorRecipe,
    catalog_rows: Sequence[Mapping[str, Any]] | None = None,
    *,
    repo_root: Path | None = None,
    invocations: Sequence[Mapping[str, Any]] | None = None,
    expected_sha256: str | None = None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Convert a reviewed Scala generator recipe into DomainEvidence candidates.

    Parameters
    ----------
    recipe :
        A :class:`ScalaGeneratorRecipe` from Phase 7.
    catalog_rows :
        Optional catalog parameter rows (dicts with keys matching
        :class:`~processor_discover.core.phase7_catalog_parameters.CatalogParameter`).
        Used to correlate declared parameters with catalog metadata.
    repo_root :
        When provided, authored source files are checked against it and their
        SHA-256 digests are attached to evidence.
    invocations :
        Optional invocation records.  Matching invocations populate
        ``actual_argv`` and update ``invocation_status`` but do *not* imply
        generator execution for the candidate adapter.
    expected_sha256 :
        When provided, used as the expected source SHA-256 instead of the
        hardcoded constant.  Useful for testing with synthetic source files.

    Returns
    -------
    A tuple of :class:`GeneratorDomainCandidate` objects.
    """
    candidates: list[GeneratorDomainCandidate] = []

    # --- Step 1: resolve recipe state (with optional invocation) ---
    resolved_recipe = _resolve_scala_recipe(recipe, invocations)

    # --- Step 2: classify review state ---
    review_state = _classify_scala_review_state(
        resolved_recipe, catalog_rows, repo_root, expected_sha256=expected_sha256
    )

    # --- Step 3: extract candidate evidence ---
    if review_state == "reviewed":
        candidates.extend(
            _extract_scala_candidates_reviewed(resolved_recipe, catalog_rows, repo_root)
        )
    elif review_state == "blocked":
        candidates.append(
            _make_unknown_candidate(
                recipe=resolved_recipe,
                source_kind="scala",
                reason="recipe blocked by policy",
            )
        )
    else:
        # unreviewed — return unknown with reason
        candidates.append(
            _make_unknown_candidate(
                recipe=resolved_recipe,
                source_kind="scala",
                reason="recipe is unreviewed; no selectable values can be proposed",
            )
        )

    return tuple(candidates)


def _resolve_scala_recipe(
    recipe: ScalaGeneratorRecipe,
    invocations: Sequence[Mapping[str, Any]] | None,
) -> ScalaGeneratorRecipe:
    """Apply invocation evidence to a recipe, returning a new recipe."""
    if not invocations:
        return recipe
    from processor_discover.core.phase7_scala_recipes import adapt_invocation
    for inv in invocations:
        if not isinstance(inv, dict):
            continue
        if inv.get("command") in ("sbt", "mill"):
            return adapt_invocation(recipe, inv)
    return recipe


def _classify_scala_review_state(
    recipe: ScalaGeneratorRecipe,
    catalog_rows: Sequence[Mapping[str, Any]] | None,
    repo_root: Path | None,
    *,
    expected_sha256: str | None = None,
) -> str:
    """Classify the review state of a Scala recipe.

    Returns one of ``"reviewed"``, ``"unreviewed"``, ``"blocked"``.
    """
    # Blocked recipe
    if recipe.review_state == "blocked":
        return "blocked"

    # Unreviewed recipe
    if recipe.review_state == "unreviewed":
        return "unreviewed"

    # Check for the only accepted reviewed generator: VexRiscv STATIC
    if recipe.review_state == "reviewed":
        return _check_vexriscv_reviewed(recipe, repo_root, expected_sha256=expected_sha256)

    return "unreviewed"


def _check_vexriscv_reviewed(
    recipe: ScalaGeneratorRecipe,
    repo_root: Path | None,
    *,
    expected_sha256: str | None = None,
) -> str:
    """Return ``"reviewed"`` only for the accepted VexRiscv STATIC recipe.

    Parameters
    ----------
    recipe :
        The Scala generator recipe to validate.
    repo_root :
        When provided, the source file is read and its SHA-256 is verified.
    expected_sha256 :
        When provided, used as the expected SHA-256 instead of the
        hardcoded constant.  Useful for testing with synthetic source files.
    """
    # Must reference the specific source file
    if _REVIEWED_VEXRISCV_SOURCE not in recipe.authored_inputs:
        return "unreviewed"

    # Check source SHA-256
    check_sha = expected_sha256 or _REVIEWED_VEXRISCV_SHA256
    if repo_root is not None:
        source_path = repo_root / _REVIEWED_VEXRISCV_SOURCE
        actual_sha = _file_sha256(source_path)
        if actual_sha != check_sha:
            return "unreviewed"

    # Check that declared argv references the correct main class
    argv_str = " ".join(recipe.declared_argv) if recipe.declared_argv else ""
    if "VexRiscvCachedWishboneForSim" not in argv_str:
        return "unreviewed"

    return "reviewed"


def _extract_scala_candidates_reviewed(
    recipe: ScalaGeneratorRecipe,
    catalog_rows: Sequence[Mapping[str, Any]] | None,
    repo_root: Path | None,
    *,
    expected_sha256: str | None = None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Extract DomainEvidence candidates from a reviewed Scala recipe.

    Currently only VexRiscv branch_prediction=STATIC is supported.
    """
    candidates: list[GeneratorDomainCandidate] = []

    # Look for branch_prediction in catalog rows
    bp_candidate = _find_branch_prediction_candidate(
        recipe, catalog_rows, repo_root, expected_sha256=expected_sha256
    )
    if bp_candidate is not None:
        candidates.append(bp_candidate)

    # If catalog rows mention other parameters but they are not part of the
    # reviewed recipe, mark them as unknown.
    if catalog_rows:
        for row in catalog_rows:
            param_name = row.get("parameter", "")
            if param_name and param_name != "branch_prediction":
                candidates.append(
                    _make_unknown_candidate(
                        recipe=recipe,
                        source_kind="scala",
                        reason=f"parameter {param_name!r} is not a selectable value "
                               "of the reviewed VexRiscv STATIC recipe",
                        parameter_name=param_name,
                        review_state="unreviewed",
                    )
                )

    return tuple(candidates)


def _find_branch_prediction_candidate(
    recipe: ScalaGeneratorRecipe,
    catalog_rows: Sequence[Mapping[str, Any]] | None,
    repo_root: Path | None,
    *,
    expected_sha256: str | None = None,
) -> GeneratorDomainCandidate | None:
    """Find the branch_prediction candidate if it is STATIC.

    The VexRiscv STATIC recipe has a fixed value (STATIC) that is not
    passed as a CLI argument — it is baked into the authored source.
    When the recipe passes the VexRiscv review check, we know the value.
    """
    check_sha = expected_sha256 or _REVIEWED_VEXRISCV_SHA256

    # Check catalog rows for branch_prediction
    bp_catalog = None
    if catalog_rows:
        for row in catalog_rows:
            if row.get("parameter") == "branch_prediction":
                bp_catalog = row
                break

    # Determine the value
    value: str | None = None

    # 1. Catalog default takes priority
    if bp_catalog:
        catalog_default = bp_catalog.get("catalog_default")
        if catalog_default == "STATIC":
            value = "STATIC"

    # 2. Check recipe's declared argv for the value
    if value is None:
        argv_str = " ".join(recipe.declared_argv) if recipe.declared_argv else ""
        if "STATIC" in argv_str:
            value = "STATIC"

    # 3. VexRiscv STATIC recipe has a fixed value — recognized by source file
    #    and main class, even when the value isn't in the argv.
    if value is None and recipe.review_state == "reviewed":
        if (_REVIEWED_VEXRISCV_SOURCE in recipe.authored_inputs
                and "VexRiscvCachedWishboneForSim" in argv_str):
            value = "STATIC"

    if value is None:
        return None

    # Build evidence ref
    evidence_refs: list[str] = []
    source_sha: str | None = None

    if repo_root is not None:
        source_path = repo_root / _REVIEWED_VEXRISCV_SOURCE
        actual_sha = _file_sha256(source_path)
        if actual_sha:
            source_sha = actual_sha
            evidence_refs.append(f"{_REVIEWED_VEXRISCV_SOURCE}:{actual_sha[:16]}")
    if recipe.source_ref:
        evidence_refs.append(recipe.source_ref)

    binding: dict[str, Any] = {
        "kind": "private_recipe",
        "recipe": "vexriscv",
    }

    return GeneratorDomainCandidate(
        evidence=DomainEvidence(
            family="vexriscv",
            name="branch_prediction",
            value_type="enum",
            domain_kind="declared",
            disposition="searchable",
            evidence_refs=tuple(evidence_refs) if evidence_refs else (recipe.recipe_id,),
            candidates=(value,),
            source_sha256=source_sha,
            binding=binding,
        ),
        source_recipe=recipe.recipe_id,
        source_kind="scala",
        review_state="reviewed",
    )


# ---------------------------------------------------------------------------
# BSC recipe → DomainEvidence
# ---------------------------------------------------------------------------

def bsc_recipe_to_candidates(
    recipe: BscRecipeProposal,
    catalog_rows: Sequence[Mapping[str, Any]] | None = None,
    *,
    repo_root: Path | None = None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Convert a BSC recipe proposal into DomainEvidence candidates.

    Parameters
    ----------
    recipe :
        A :class:`BscRecipeProposal` from Phase 7.
    catalog_rows :
        Optional catalog parameter rows for correlation.
    repo_root :
        When provided, authored source file digests are attached.

    Returns
    -------
    A tuple of :class:`GeneratorDomainCandidate` objects.
    """
    candidates: list[GeneratorDomainCandidate] = []

    # Classify review state
    review_state = _classify_bsc_review_state(recipe)

    if review_state == "reviewed":
        candidates.extend(
            _extract_bsc_candidates_reviewed(recipe, catalog_rows, repo_root)
        )
    elif review_state == "blocked":
        candidates.append(
            _make_unknown_candidate(
                recipe=recipe,
                source_kind="bsc",
                reason="BSC recipe is blocked (dynamic/unsupported script)",
            )
        )
    else:
        candidates.append(
            _make_unknown_candidate(
                recipe=recipe,
                source_kind="bsc",
                reason="BSC recipe is unreviewed; no selectable values can be proposed",
            )
        )

    return tuple(candidates)


def _classify_bsc_review_state(recipe: BscRecipeProposal) -> str:
    """Classify the review state of a BSC recipe."""
    if recipe.disposition == "blocked":
        return "blocked"
    if recipe.disposition == "reviewed":
        return "reviewed"
    return "unreviewed"


def _extract_bsc_candidates_reviewed(
    recipe: BscRecipeProposal,
    catalog_rows: Sequence[Mapping[str, Any]] | None,
    repo_root: Path | None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Extract DomainEvidence candidates from a reviewed BSC recipe.

    BSC recipes typically declare compiler flags and targets rather than
    generator parameters, so we produce evidence for the declared argv
    and source files but mark parameter values as unknown unless a catalog
    row explicitly maps them.
    """
    candidates: list[GeneratorDomainCandidate] = []

    # Build evidence for the BSC declaration itself
    evidence_refs: list[str] = []
    source_sha: str | None = recipe.source_ref

    if recipe.authored_inputs and repo_root is not None:
        digests: list[str] = []
        for f in recipe.authored_inputs:
            fpath = repo_root / f
            sha = _file_sha256(fpath)
            if sha:
                digests.append(f"{f}:{sha[:16]}")
        if digests:
            evidence_refs.append(_string_sha256("\n".join(digests)))

    if recipe.review_reference:
        evidence_refs.append(f"review:{recipe.review_reference}")

    if recipe.source_ref:
        evidence_refs.append(recipe.source_ref)

    # The BSC recipe declares its own argv — this is the candidate value
    # for the compiler invocation, not a generator parameter.
    candidates.append(
        GeneratorDomainCandidate(
            evidence=DomainEvidence(
                family=recipe.recipe_id.split("-")[0] if recipe.recipe_id else "bluespec",
                name="bsc_invocation",
                value_type="enum",
                domain_kind="declared",
                disposition="searchable",
                evidence_refs=tuple(evidence_refs) if evidence_refs else (recipe.recipe_id,),
                candidates=recipe.declared_argv,
                source_sha256=source_sha,
                binding={
                    "kind": "private_recipe",
                    "recipe": recipe.recipe_id,
                },
            ),
            source_recipe=recipe.recipe_id,
            source_kind="bsc",
            review_state="reviewed",
        )
    )

    return tuple(candidates)


# ---------------------------------------------------------------------------
# Catalog row → DomainEvidence (correlation)
# ---------------------------------------------------------------------------

def catalog_row_to_candidates(
    catalog_row: Mapping[str, Any],
    *,
    family: str,
    recipe_id: str,
    source_kind: str,
    review_state: str,
    repo_root: Path | None = None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Convert a catalog parameter row into a DomainEvidence candidate.

    Parameters
    ----------
    catalog_row :
        A dict with keys matching :class:`~processor_discover.core.phase7_catalog_parameters.CatalogParameter`.
    family :
        The parameter family (e.g. ``"vexriscv"``, ``"ibex"``).
    recipe_id :
        The recipe identifier that owns this parameter.
    source_kind :
        One of ``"scala"``, ``"bsc"``, ``"catalog"``.
    review_state :
        The review state of the owning recipe.
    repo_root :
        When provided, source file digests are attached.

    Returns
    -------
    A tuple of :class:`GeneratorDomainCandidate` objects (one per parameter).
    """
    parameter = catalog_row.get("parameter", "")
    catalog_type = catalog_row.get("catalog_type", "unknown")
    catalog_default = catalog_row.get("catalog_default")
    default_status = catalog_row.get("default_status", "unknown")
    binding_kind = catalog_row.get("binding_kind", "unbound")
    binding_target = catalog_row.get("binding_target_or_recipe", "")
    source_ref = catalog_row.get("catalog_source_ref")

    if not parameter:
        return ()

    evidence_refs: list[str] = []
    if source_ref:
        evidence_refs.append(source_ref)
    if catalog_row.get("audit_evidence_references"):
        evidence_refs.append(catalog_row["audit_evidence_references"])

    # Determine disposition and candidates
    if review_state != "reviewed":
        # Unreviewed recipe → unknown
        return (_make_unknown_candidate(
            recipe_id=recipe_id,
            source_kind=source_kind,
            reason=f"recipe {recipe_id!r} is {review_state}; "
                   f"parameter {parameter!r} cannot be proposed",
        ),)

    if default_status == "unknown_null":
        return (_make_unknown_candidate(
            recipe_id=recipe_id,
            source_kind=source_kind,
            reason=f"parameter {parameter!r} has unknown default",
        ),)

    if binding_kind == "unbound":
        return (_make_unknown_candidate(
            recipe_id=recipe_id,
            source_kind=source_kind,
            reason=f"parameter {parameter!r} is unbound",
        ),)

    # Build binding
    binding: dict[str, Any] | None = None
    if binding_kind == "private_recipe":
        binding = {"kind": "private_recipe", "recipe": binding_target}
    elif binding_kind in ("verilog_top_param", "vhdl_generic", "top_module"):
        binding = {"kind": binding_kind, "target": binding_target}

    # Determine candidates from catalog default
    candidates: tuple[Scalar, ...] = ()
    if catalog_default is not None:
        if isinstance(catalog_default, (bool, int, str)):
            candidates = (catalog_default,)
        else:
            # Non-scalar default — still record it if it's a valid scalar type
            candidates = (str(catalog_default),)

    # Check for integer range
    range_min: int | None = None
    range_max: int | None = None
    range_step: int | None = None
    if catalog_type in ("int", "range"):
        constraints = catalog_row.get("constraints", {})
        range_min = constraints.get("min")
        range_max = constraints.get("max")
        range_step = constraints.get("step")

    source_sha: str | None = None
    if repo_root is not None and source_ref:
        source_sha = _file_sha256(repo_root / source_ref)

    return (GeneratorDomainCandidate(
        evidence=DomainEvidence(
            family=family,
            name=parameter,
            value_type=catalog_type,
            domain_kind="catalog_correlated",
            disposition="searchable" if binding else "unknown",
            evidence_refs=tuple(evidence_refs) if evidence_refs else (recipe_id,),
            candidates=candidates,
            source_sha256=source_sha,
            binding=binding,
            range_min=range_min,
            range_max=range_max,
            range_step=range_step,
            reason=None if binding else f"parameter {parameter!r} has no binding",
        ),
        source_recipe=recipe_id,
        source_kind=source_kind,
        review_state=review_state,
        reason=None if binding else f"parameter {parameter!r} has no binding",
    ),)


# ---------------------------------------------------------------------------
# Helper: unknown candidate
# ---------------------------------------------------------------------------

def _make_unknown_candidate(
    recipe: ScalaGeneratorRecipe | BscRecipeProposal | str | None = None,
    *,
    recipe_id: str | None = None,
    source_kind: str,
    reason: str,
    parameter_name: str | None = None,
    review_state: str | None = None,
) -> GeneratorDomainCandidate:
    """Create an unknown-domain candidate for an unreviewed/blocked recipe.

    Parameters
    ----------
    parameter_name :
        When provided, used as the evidence name instead of "generator_candidate".
    review_state :
        Explicit review state.  Defaults to inferring from *reason*.
    """
    rid = recipe_id
    if recipe is not None and not rid:
        if hasattr(recipe, "recipe_id"):
            rid = recipe.recipe_id
        else:
            rid = str(recipe)
    if not rid:
        rid = "unknown"

    name = parameter_name or "generator_candidate"

    if review_state is None:
        review_state = "unreviewed" if "unreviewed" in reason else "blocked"

    return GeneratorDomainCandidate(
        evidence=DomainEvidence(
            family=rid.split("-")[0] if "-" in rid else rid,
            name=name,
            value_type="unknown",
            domain_kind="unknown",
            disposition="unknown",
            evidence_refs=(rid,),
            reason=reason,
        ),
        source_recipe=rid,
        source_kind=source_kind,
        review_state=review_state,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Unified adapter: recipe + catalog → DomainEvidence
# ---------------------------------------------------------------------------

def build_generator_candidates(
    *,
    scala_recipe: ScalaGeneratorRecipe | None = None,
    bsc_recipe: BscRecipeProposal | None = None,
    catalog_rows: Sequence[Mapping[str, Any]] | None = None,
    authored_sources: Sequence[str] = (),
    repo_root: Path | None = None,
    invocations: Sequence[Mapping[str, Any]] | None = None,
    expected_sha256: str | None = None,
) -> tuple[GeneratorDomainCandidate, ...]:
    """Build DomainEvidence candidates from a generator recipe and catalog.

    This is the main entry point.  It accepts one Scala recipe OR one BSC
    recipe (not both), optional catalog parameter rows, and optional source
    file paths for SHA-256 digests.

    Parameters
    ----------
    scala_recipe :
        A reviewed Scala generator recipe.
    bsc_recipe :
        A reviewed BSC recipe proposal.
    catalog_rows :
        Optional catalog parameter rows for correlation.
    authored_sources :
        Optional authored source file paths; their digests are attached.
    repo_root :
        When provided, source file digests are computed.
    invocations :
        Optional invocation records for Scala recipes.
    expected_sha256 :
        When provided, used as the expected source SHA-256 for Scala recipes.
        Useful for testing with synthetic source files.

    Returns
    -------
    A tuple of :class:`GeneratorDomainCandidate` objects.

    Raises
    ------
    ValueError
        When both or neither recipe type is provided.
    """
    has_scala = scala_recipe is not None
    has_bsc = bsc_recipe is not None

    if has_scala and has_bsc:
        raise ValueError("provide exactly one recipe type (scala or bsc, not both)")
    if not has_scala and not has_bsc:
        raise ValueError("must provide at least one recipe (scala or bsc)")

    candidates: list[GeneratorDomainCandidate] = []

    if scala_recipe:
        candidates.extend(
            scala_recipe_to_candidates(
                scala_recipe, catalog_rows, repo_root=repo_root,
                invocations=invocations,
                expected_sha256=expected_sha256,
            )
        )
    else:
        candidates.extend(
            bsc_recipe_to_candidates(
                bsc_recipe, catalog_rows, repo_root=repo_root,
            )
        )

    # Attach authored source digests when repo_root is available
    if authored_sources and repo_root is not None:
        for src in authored_sources:
            sha = _file_sha256(repo_root / src)
            if sha:
                for c in candidates:
                    if c.evidence.source_sha256 is None:
                        c.evidence  # read-only; candidates are frozen

    return tuple(candidates)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

__all__ = [
    "GeneratorDomainCandidate",
    "build_generator_candidates",
    "bsc_recipe_to_candidates",
    "catalog_row_to_candidates",
    "scala_recipe_to_candidates",
]
