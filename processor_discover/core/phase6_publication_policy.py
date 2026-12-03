"""Phase 6E — Deterministic publication-policy decision function.

This module implements the approved candidate-publication boundary as a
pure, deterministic function.  It never writes files, never invokes tools,
and never classifies risk itself — it receives already-classified inputs
from the caller and returns an immutable decision.

Input contract
--------------
* ``action_type`` — one of ``patch``, ``preparation_recipe``,
  ``tool_requirement``, ``parameter_selection``, ``no_proposal``
  (repair-proposal/v1).
* ``risk_class`` — one of ``build-only``, ``interface``, ``behavior``,
  ``unknown`` (runner-classified).
* ``evidence`` — a mapping of boolean evidence flags:
  - ``matching_parent_deterministic_gate`` — parent deterministic gate passed.
  - ``source_backed_recipe`` — recipe is source-backed.
  - ``isolated_generation`` — generation was isolated.
  - ``verified_artifact_digests`` — generated-artifact digests verified.
  - ``reviewer_approval`` — reviewer approved.
* ``validation_level`` — one of ``none``, ``syntax``, ``deterministic``,
  ``full`` (shared repair-result/v1).
* ``validation_failed`` — ``True`` when validation failed or was blocked.

Output
------
:class:`PublicationDecision` with:

* ``automatic_publish`` — whether the candidate may be published automatically.
* ``requires_review`` — whether human review is required before publication.
* ``reason`` — human-readable explanation.
* ``candidate_validation_level`` — the validation level attributed to the
  candidate (never claims behavioral qualification).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# ---------------------------------------------------------------------------
# Enums / constants
# ---------------------------------------------------------------------------

_VALID_ACTION_TYPES = frozenset({
    "patch",
    "preparation_recipe",
    "tool_requirement",
    "parameter_selection",
    "no_proposal",
})

_VALID_RISK_CLASSES = frozenset({
    "build-only",
    "interface",
    "behavior",
    "unknown",
})

_VALID_VALIDATION_LEVELS = frozenset({
    "none",
    "syntax",
    "deterministic",
    "full",
})

# Evidence keys that the policy recognises.
_VALID_EVIDENCE_KEYS = frozenset({
    "matching_parent_deterministic_gate",
    "source_backed_recipe",
    "isolated_generation",
    "verified_artifact_digests",
    "reviewer_approval",
})

# Gate levels that count as a "matching parent deterministic gate".
# A weak/syntax gate cannot satisfy a required deterministic parent gate.
_DETERMINISTIC_GATE_LEVELS = frozenset({"deterministic", "full"})


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class PublicationDecision:
    """Immutable publication decision.

    Attributes
    ----------
    automatic_publish : bool
        Whether the candidate may be published without human review.
    requires_review : bool
        Whether human review is required before publication.
    reason : str
        Human-readable explanation for the decision.
    candidate_validation_level : str
        The validation level attributed to the candidate.  Never claims
        behavioral qualification.
    """

    automatic_publish: bool
    requires_review: bool
    reason: str
    candidate_validation_level: str


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _validate_inputs(
    action_type: str,
    risk_class: str,
    evidence: Mapping[str, Any],
    validation_level: str,
    validation_failed: bool,
) -> None:
    """Raise ``ValueError`` on malformed input; otherwise return None."""
    if action_type not in _VALID_ACTION_TYPES:
        raise ValueError(
            f"unsupported action_type {action_type!r}; "
            f"expected one of {sorted(_VALID_ACTION_TYPES)}"
        )
    if risk_class not in _VALID_RISK_CLASSES:
        raise ValueError(
            f"unsupported risk_class {risk_class!r}; "
            f"expected one of {sorted(_VALID_RISK_CLASSES)}"
        )
    if validation_level not in _VALID_VALIDATION_LEVELS:
        raise ValueError(
            f"unsupported validation_level {validation_level!r}; "
            f"expected one of {sorted(_VALID_VALIDATION_LEVELS)}"
        )
    if type(validation_failed) is not bool:
        raise ValueError("validation_failed must be a boolean")
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence must be a mapping")
    for key in evidence:
        if key not in _VALID_EVIDENCE_KEYS:
            raise ValueError(
                f"unsupported evidence key {key!r}; "
                f"expected one of {sorted(_VALID_EVIDENCE_KEYS)}"
            )
        value = evidence[key]
        if not isinstance(value, bool):
            raise ValueError(
                f"evidence[{key!r}] must be a boolean, got {type(value).__name__}"
            )


# ---------------------------------------------------------------------------
# Policy decision function
# ---------------------------------------------------------------------------

def evaluate_publication_policy(
    action_type: str,
    risk_class: str,
    evidence: Mapping[str, bool],
    validation_level: str,
    validation_failed: bool,
) -> PublicationDecision:
    """Return a deterministic publication decision for a NEW candidate.

    Rules
    -----
    1. **Validation fail/blocked** — never publish, even with approval.
    2. **Patch + build-only + matching parent deterministic gate** —
       auto-publish a separate candidate.
    3. **Patch + interface/behavior/unknown + reviewer approval +
       matching gate pass** — separate candidate, requires review.
    4. **Preparation recipe + source-backed + isolated generation +
       verified digests + matching RTL validation** — auto-publish with
       limited RTL-validation uncertainty.
    5. **Tool advice, parameter selection, no_proposal** — do not
       auto-publish through this path.
    6. **Weak/syntax gate** cannot satisfy a required deterministic parent gate.
    7. **Fail-closed** for any unsupported combination.

    Parameters
    ----------
    action_type : str
        One of ``patch``, ``preparation_recipe``, ``tool_requirement``,
        ``parameter_selection``, ``no_proposal``.
    risk_class : str
        One of ``build-only``, ``interface``, ``behavior``, ``unknown``.
    evidence : Mapping[str, bool]
        Boolean evidence flags.
    validation_level : str
        One of ``none``, ``syntax``, ``deterministic``, ``full``.
    validation_failed : bool
        True when validation failed or was blocked.

    Returns
    -------
    PublicationDecision
        Immutable decision with ``automatic_publish``, ``requires_review``,
        ``reason``, and ``candidate_validation_level``.

    Raises
    ------
    ValueError
        On malformed input.
    """
    _validate_inputs(action_type, risk_class, evidence, validation_level, validation_failed)

    # Extract evidence booleans with safe defaults.
    parent_gate = evidence.get("matching_parent_deterministic_gate", False)
    source_backed = evidence.get("source_backed_recipe", False)
    isolated = evidence.get("isolated_generation", False)
    verified_digests = evidence.get("verified_artifact_digests", False)
    reviewer_approved = evidence.get("reviewer_approval", False)

    gate_passes_deterministic = (
        validation_level in _DETERMINISTIC_GATE_LEVELS and parent_gate
    )
    # This policy publishes only RTL-validated candidates. A broader input
    # gate never upgrades a candidate to behavioral qualification here.
    candidate_level = ("none" if validation_failed else
                       "deterministic" if validation_level == "full" else validation_level)

    # Rule 1: Failed/blocked validation never publishes.
    if validation_failed:
        return PublicationDecision(
            automatic_publish=False,
            requires_review=False,
            reason="validation failed or blocked; no publication",
            candidate_validation_level=candidate_level,
        )

    # Rule 6: Weak/syntax gate cannot satisfy a required deterministic parent gate.
    # --- Patch actions ---
    if action_type == "patch":
        if risk_class == "build-only":
            # Rule 2: build-only patch with matching parent deterministic gate
            # may auto-publish a separate candidate.
            if gate_passes_deterministic:
                return PublicationDecision(
                    automatic_publish=True,
                    requires_review=False,
                    reason=(
                        "build-only patch with matching parent deterministic "
                        "gate; auto-publishing separate candidate"
                    ),
                    candidate_validation_level=candidate_level,
                )
            # build-only without deterministic gate: fail-closed.
            return PublicationDecision(
                automatic_publish=False,
                requires_review=False,
                reason=(
                    "build-only patch without matching parent deterministic "
                    "gate; not eligible for auto-publish"
                ),
                candidate_validation_level=candidate_level,
            )

        # Rule 3: interface/behavior/unknown patch requires reviewer approval
        # and matching gate pass → separate candidate.
        if risk_class in ("interface", "behavior", "unknown"):
            if gate_passes_deterministic and reviewer_approved:
                return PublicationDecision(
                    automatic_publish=False,
                    requires_review=True,
                    reason=(
                        f"{risk_class} patch requires reviewer approval and "
                        "matching parent deterministic gate; separate candidate "
                        "pending review"
                    ),
                    candidate_validation_level=candidate_level,
                )
            # Fail-closed: missing approval or gate.
            reasons = []
            if not gate_passes_deterministic:
                reasons.append(
                    "missing matching parent deterministic gate"
                )
            if not reviewer_approved:
                reasons.append("missing reviewer approval")
            return PublicationDecision(
                automatic_publish=False,
                requires_review=False,
                reason=(
                    f"{risk_class} patch blocked: {'; '.join(reasons)}"
                ),
                candidate_validation_level=candidate_level,
            )

    # --- Preparation recipe ---
    if action_type == "preparation_recipe":
        # Rule 4: source-backed + isolated + verified digests + matching RTL
        # validation → auto-publish with limited RTL-validation uncertainty.
        if (source_backed and isolated and verified_digests
                and gate_passes_deterministic):
            return PublicationDecision(
                automatic_publish=True,
                requires_review=False,
                reason=(
                    "source-backed preparation recipe with isolated generation, "
                    "verified artifact digests, and matching RTL validation; "
                    "auto-publishing with limited RTL-validation uncertainty"
                ),
                candidate_validation_level=candidate_level,
            )
        # Fail-closed for recipe without full evidence chain.
        missing = []
        if not source_backed:
            missing.append("source-backed recipe")
        if not isolated:
            missing.append("isolated generation")
        if not verified_digests:
            missing.append("verified artifact digests")
        if not gate_passes_deterministic:
            missing.append("matching RTL validation")
        return PublicationDecision(
            automatic_publish=False,
            requires_review=False,
            reason=(
                "preparation recipe publication blocked: missing "
                + ", ".join(missing)
            ),
            candidate_validation_level=candidate_level,
        )

    # --- Tool advice, parameter selection, no_proposal ---
    # Rule 5: do not auto-publish through this path.
    if action_type in ("tool_requirement", "parameter_selection", "no_proposal"):
        return PublicationDecision(
            automatic_publish=False,
            requires_review=False,
            reason=(
                f"{action_type!r} does not auto-publish through the publication "
                "policy path"
            ),
            candidate_validation_level=candidate_level,
        )

    # Fail-closed for any unhandled combination.
    return PublicationDecision(
        automatic_publish=False,
        requires_review=False,
        reason=f"unsupported combination: action={action_type}, risk={risk_class}",
        candidate_validation_level=candidate_level,
    )


__all__ = [
    "PublicationDecision",
    "evaluate_publication_policy",
]
