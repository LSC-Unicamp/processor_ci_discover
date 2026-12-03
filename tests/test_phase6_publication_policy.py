"""Focused tests for Phase 6E deterministic publication policy.

Covers:
  - build-only patch with deterministic gate → auto-publish
  - build-only patch without deterministic gate → blocked
  - build-only patch with weak/syntax gate → blocked
  - interface patch with reviewer approval + deterministic gate → requires_review
  - interface patch without approval → blocked
  - behavior patch with reviewer approval + deterministic gate → requires_review
  - unknown patch with reviewer approval + deterministic gate → requires_review
  - preparation recipe with full evidence chain → auto-publish with uncertainty
  - preparation recipe missing evidence → blocked
  - weak/syntax gate cannot satisfy deterministic parent gate
  - failed validation never publishes even with approval
  - tool_requirement does not auto-publish
  - parameter_selection does not auto-publish
  - no_proposal does not auto-publish
  - malformed input raises ValueError
  - reset/tie-off source patch blocked
"""

import pytest

from processor_discover.core.phase6_publication_policy import (
    PublicationDecision,
    evaluate_publication_policy,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_evidence(**overrides: bool) -> dict[str, bool]:
    """Return a default evidence map with optional overrides."""
    return {
        "matching_parent_deterministic_gate": overrides.pop(
            "matching_parent_deterministic_gate", False
        ),
        "source_backed_recipe": overrides.pop("source_backed_recipe", False),
        "isolated_generation": overrides.pop("isolated_generation", False),
        "verified_artifact_digests": overrides.pop(
            "verified_artifact_digests", False
        ),
        "reviewer_approval": overrides.pop("reviewer_approval", False),
        **overrides,
    }


def _assert_decision(
    decision: PublicationDecision,
    *,
    automatic_publish: bool,
    requires_review: bool,
    reason_contains: str,
) -> None:
    """Assert key decision fields and that *reason_contains* is in reason."""
    assert decision.automatic_publish is automatic_publish
    assert decision.requires_review is requires_review
    assert reason_contains in decision.reason


# ---------------------------------------------------------------------------
# (a) build-only patch with deterministic gate → auto-publish
# ---------------------------------------------------------------------------


def test_build_only_patch_auto_publish_with_deterministic_gate():
    """A build-only patch with matching parent deterministic gate auto-publishes."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=True,
        requires_review=False,
        reason_contains="build-only patch with matching parent deterministic gate",
    )
    assert decision.candidate_validation_level == "deterministic"


def test_build_only_patch_auto_publish_with_full_gate():
    """A build-only patch with full validation gate also auto-publishes."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="full",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=True,
        requires_review=False,
        reason_contains="build-only patch with matching parent deterministic gate",
    )
    assert decision.candidate_validation_level == "deterministic"


def test_validation_failed_requires_boolean():
    with pytest.raises(ValueError, match="validation_failed must be a boolean"):
        evaluate_publication_policy(
            action_type="patch", risk_class="build-only",
            evidence=_base_evidence(matching_parent_deterministic_gate=True),
            validation_level="deterministic", validation_failed=0,
        )


# ---------------------------------------------------------------------------
# (b) build-only patch without deterministic gate → blocked (reset/tie-off)
# ---------------------------------------------------------------------------


def test_build_only_patch_blocked_without_gate():
    """A build-only patch without matching parent gate is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=False),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


def test_build_only_patch_reset_tieoff_blocked():
    """A reset or tie-off source patch cannot be promoted on lint alone."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=False),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


# ---------------------------------------------------------------------------
# (c) weak/syntax gate cannot satisfy deterministic parent gate
# ---------------------------------------------------------------------------


def test_weak_syntax_gate_cannot_satisfy_deterministic_parent_gate():
    """A weak/syntax gate cannot satisfy a required deterministic parent gate."""
    # Even with matching_parent_deterministic_gate=True, syntax-level gate
    # does not count as a deterministic parent gate.
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


def test_weak_gate_no_parent_gate():
    """A weak gate with no parent gate also fails."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=False),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )


# ---------------------------------------------------------------------------
# (d) interface patch with reviewer approval + deterministic gate
# ---------------------------------------------------------------------------


def test_interface_patch_requires_review():
    """An interface patch with reviewer approval and matching gate requires review."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="interface",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=True,
        reason_contains="interface patch requires reviewer approval",
    )


def test_interface_patch_blocked_without_approval():
    """An interface patch without reviewer approval is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="interface",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=False,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="interface patch blocked",
    )


def test_interface_patch_blocked_without_gate():
    """An interface patch without matching gate is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="interface",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=False,
            reviewer_approval=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="interface patch blocked",
    )


# ---------------------------------------------------------------------------
# (e) behavior patch with reviewer approval + deterministic gate
# ---------------------------------------------------------------------------


def test_behavior_patch_requires_review():
    """A behavior patch with reviewer approval and matching gate requires review."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="behavior",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=True,
        reason_contains="behavior patch requires reviewer approval",
    )


def test_behavior_patch_blocked_without_approval():
    """A behavior patch without reviewer approval is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="behavior",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=False,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="behavior patch blocked",
    )


# ---------------------------------------------------------------------------
# (f) unknown patch with reviewer approval + deterministic gate
# ---------------------------------------------------------------------------


def test_unknown_patch_requires_review():
    """An unknown patch with reviewer approval and matching gate requires review."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="unknown",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=True,
        reason_contains="unknown patch requires reviewer approval",
    )


# ---------------------------------------------------------------------------
# (g) preparation recipe with full evidence chain → auto-publish
# ---------------------------------------------------------------------------


def test_recipe_auto_publish_with_full_evidence():
    """A source-backed recipe with isolated generation and verified digests auto-publishes."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=True,
        requires_review=False,
        reason_contains="source-backed preparation recipe",
    )
    assert "limited RTL-validation uncertainty" in decision.reason


def test_recipe_auto_publish_with_full_validation():
    """A recipe with full validation also auto-publishes."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="interface",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="full",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=True,
        requires_review=False,
        reason_contains="source-backed preparation recipe",
    )


def test_recipe_blocked_missing_source_backed():
    """A recipe without source backing is blocked."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=False,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="missing source-backed recipe",
    )


def test_recipe_blocked_missing_isolated():
    """A recipe without isolated generation is blocked."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=False,
            verified_artifact_digests=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="missing isolated generation",
    )


def test_recipe_blocked_missing_digests():
    """A recipe without verified digests is blocked."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=False,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="missing verified artifact digests",
    )


def test_recipe_blocked_no_gate():
    """A recipe without matching gate is blocked."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=False,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="missing matching RTL validation",
    )


def test_recipe_blocked_with_syntax_gate():
    """A recipe with syntax-level gate cannot satisfy deterministic parent gate."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="missing matching RTL validation",
    )


# ---------------------------------------------------------------------------
# (h) validation_failed never publishes
# ---------------------------------------------------------------------------


def test_failed_validation_never_publishes_build_only():
    """A failed validation never publishes even with build-only + approval."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="deterministic",
        validation_failed=True,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="validation failed or blocked",
    )


def test_failed_validation_never_publishes_recipe():
    """A failed validation never publishes even with full recipe evidence."""
    decision = evaluate_publication_policy(
        action_type="preparation_recipe",
        risk_class="build-only",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            source_backed_recipe=True,
            isolated_generation=True,
            verified_artifact_digests=True,
        ),
        validation_level="deterministic",
        validation_failed=True,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="validation failed or blocked",
    )


def test_failed_validation_never_publishes_with_approval():
    """A failed validation never publishes even with reviewer approval."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="interface",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=True,
        ),
        validation_level="deterministic",
        validation_failed=True,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="validation failed or blocked",
    )


# ---------------------------------------------------------------------------
# (i) tool_requirement, parameter_selection, no_proposal do not auto-publish
# ---------------------------------------------------------------------------


def test_tool_requirement_does_not_auto_publish():
    """Tool requirement advice does not auto-publish through this path."""
    decision = evaluate_publication_policy(
        action_type="tool_requirement",
        risk_class="build-only",
        evidence=_base_evidence(),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="tool_requirement",
    )


def test_parameter_selection_does_not_auto_publish():
    """Parameter selection does not auto-publish through this path."""
    decision = evaluate_publication_policy(
        action_type="parameter_selection",
        risk_class="build-only",
        evidence=_base_evidence(),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="parameter_selection",
    )


def test_no_proposal_does_not_auto_publish():
    """no_proposal does not auto-publish through this path."""
    decision = evaluate_publication_policy(
        action_type="no_proposal",
        risk_class="build-only",
        evidence=_base_evidence(),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="no_proposal",
    )


# ---------------------------------------------------------------------------
# (j) malformed input raises ValueError
# ---------------------------------------------------------------------------


def test_invalid_action_type():
    """An unsupported action_type raises ValueError."""
    with pytest.raises(ValueError, match="unsupported action_type"):
        evaluate_publication_policy(
            action_type="invalid_type",
            risk_class="build-only",
            evidence=_base_evidence(),
            validation_level="deterministic",
            validation_failed=False,
        )


def test_invalid_risk_class():
    """An unsupported risk_class raises ValueError."""
    with pytest.raises(ValueError, match="unsupported risk_class"):
        evaluate_publication_policy(
            action_type="patch",
            risk_class="super-critical",
            evidence=_base_evidence(),
            validation_level="deterministic",
            validation_failed=False,
        )


def test_invalid_validation_level():
    """An unsupported validation_level raises ValueError."""
    with pytest.raises(ValueError, match="unsupported validation_level"):
        evaluate_publication_policy(
            action_type="patch",
            risk_class="build-only",
            evidence=_base_evidence(),
            validation_level="ultra",
            validation_failed=False,
        )


def test_evidence_non_mapping():
    """Evidence that is not a mapping raises ValueError."""
    with pytest.raises(ValueError, match="evidence must be a mapping"):
        evaluate_publication_policy(
            action_type="patch",
            risk_class="build-only",
            evidence="not a mapping",
            validation_level="deterministic",
            validation_failed=False,
        )


def test_evidence_non_boolean_value():
    """Evidence with a non-boolean value raises ValueError."""
    with pytest.raises(ValueError, match="evidence.*must be a boolean"):
        evaluate_publication_policy(
            action_type="patch",
            risk_class="build-only",
            evidence=_base_evidence(matching_parent_deterministic_gate="yes"),
            validation_level="deterministic",
            validation_failed=False,
        )


def test_evidence_unknown_key():
    """Evidence with an unknown key raises ValueError."""
    with pytest.raises(ValueError, match="unsupported evidence key"):
        evaluate_publication_policy(
            action_type="patch",
            risk_class="build-only",
            evidence={"unknown_flag": True},
            validation_level="deterministic",
            validation_failed=False,
        )


# ---------------------------------------------------------------------------
# (k) validation_level propagation
# ---------------------------------------------------------------------------


def test_validation_level_none_propagated():
    """validation_level 'none' is propagated to candidate_validation_level."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="none",
        validation_failed=False,
    )
    # Even with a build-only patch, 'none' gate does not satisfy deterministic gate.
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )
    assert decision.candidate_validation_level == "none"


def test_validation_level_syntax_propagated():
    """validation_level 'syntax' is propagated to candidate_validation_level."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )
    assert decision.candidate_validation_level == "syntax"


# ---------------------------------------------------------------------------
# (l) decision immutability
# ---------------------------------------------------------------------------


def test_decision_is_immutable():
    """PublicationDecision is frozen (immutable)."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="deterministic",
        validation_failed=False,
    )
    with pytest.raises(Exception):
        decision.automatic_publish = False


def test_decision_fields_present():
    """All required fields are present on the decision."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="deterministic",
        validation_failed=False,
    )
    assert decision.automatic_publish is True
    assert decision.requires_review is False
    assert isinstance(decision.reason, str)
    assert decision.reason
    assert isinstance(decision.candidate_validation_level, str)


# ---------------------------------------------------------------------------
# (m) fail-closed for unsupported combinations
# ---------------------------------------------------------------------------


def test_fail_closed_unknown_risk_patch():
    """An unsupported combination fails closed."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="unknown",
        evidence=_base_evidence(matching_parent_deterministic_gate=True, reviewer_approval=True),
        validation_level="deterministic",
        validation_failed=False,
    )
    # This should go through the unknown patch path, not fail-closed.
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=True,
        reason_contains="unknown patch requires reviewer approval",
    )


def test_fail_closed_interface_no_gate_no_review():
    """Interface patch with neither gate nor review fails closed."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="interface",
        evidence=_base_evidence(),
        validation_level="deterministic",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="interface patch blocked",
    )


# ---------------------------------------------------------------------------
# (n) tie-off / reset patch blocked
# ---------------------------------------------------------------------------


def test_reset_patch_blocked_lint_only():
    """A reset or tie-off source patch cannot be promoted on lint alone."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="behavior",
        evidence=_base_evidence(
            matching_parent_deterministic_gate=True,
            reviewer_approval=True,
        ),
        validation_level="syntax",
        validation_failed=False,
    )
    # Syntax gate cannot satisfy deterministic parent gate.
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="patch blocked",
    )


def test_build_only_patch_syntax_gate_blocked():
    """A build-only patch with only syntax gate is blocked."""
    decision = evaluate_publication_policy(
        action_type="patch",
        risk_class="build-only",
        evidence=_base_evidence(matching_parent_deterministic_gate=True),
        validation_level="syntax",
        validation_failed=False,
    )
    _assert_decision(
        decision,
        automatic_publish=False,
        requires_review=False,
        reason_contains="build-only patch without matching parent deterministic gate",
    )
