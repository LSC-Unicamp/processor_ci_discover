"""Focused checks for the Phase 6C parameter-advice adapter.

Tests cover preflight blocking, proposed state, validated/rejected report
cross-checks, and structural validation of saved reports.  Synthetic minimal
records are used that are compatible with the existing Phase 8 report shape.
"""

from copy import deepcopy

import pytest

from processor_discover.core.phase6_parameter_advice import (
    ParameterAdviceResult, parameter_advice,
)
from processor_discover.core.phase8_domain import DomainEvidence


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------

def _domain(
    name: str = "WIDTH",
    *,
    value_type: str = "range",
    seed=8,
    range_min: int | None = 0,
    range_max: int | None = 16,
    range_step: int | None = 2,
) -> DomainEvidence:
    return DomainEvidence(
        family="cpu",
        name=name,
        value_type=value_type,
        domain_kind="declared",
        disposition="searchable",
        evidence_refs=(f"rtl:{name}",),
        binding={"kind": "verilog_top_param", "target": name},
        seed=seed,
        seed_evidence_ref=f"rtl:{name}",
        range_min=range_min,
        range_max=range_max,
        range_step=range_step,
    )


def _catalog(*specs) -> dict:
    return {"parameters": list(specs) or [{
        "name": "WIDTH", "type": "range", "min": 0, "max": 16, "step": 2,
        "default": 8,
        "application": {"kind": "verilog_top_param", "target": "WIDTH"},
    }]}


def _make_report(
    *,
    source_revision: str = "aaa" * 21,
    report_id: str = "b" * 64,
    final_status: str = "success",
    selected_values: dict | None = None,
    outcome: str = "validated",
    invocation_ids: tuple[str, ...] | None = None,
) -> dict:
    if invocation_ids is None:
        invocation_ids = ("inv-001",)
    values = selected_values or {"WIDTH": 8}
    return {
        "report_id": report_id,
        "source_revision": source_revision,
        "final_status": final_status,
        "parameter_search": {
            "request_id": "c" * 64,
            "domains": [],
            "attempt": {
                "index": 0,
                "selected_values": dict(values),
                "stage_defines": [],
                "outcome": outcome,
                "variant_id": "test-variant",
                "invocation_ids": list(invocation_ids),
                **({"reason": "compile failed"} if outcome == "rejected" else {}),
            },
        },
        "candidates": [
            {
                "candidate_id": "cand-0",
                "status": "success" if final_status == "success" else "failure",
                "invocations": [
                    {"invocation_id": inv_id, "command": "verilator", "outcome": "success"}
                    for inv_id in invocation_ids
                ],
            }
        ],
    }


def _run(
    explicit_selected_values: dict | None = None,
    report: dict | None = None,
    expected_source_revision: str = "aaa" * 21,
    domains: list | None = None,
    cat: dict | None = None,
) -> ParameterAdviceResult:
    kwargs: dict = {}
    if explicit_selected_values is not None:
        kwargs["explicit_selected_values"] = explicit_selected_values
    return parameter_advice(
        domains=domains if domains is not None else [_domain()],
        family="cpu",
        catalog=cat if cat is not None else _catalog(),
        original_top="Cpu",
        expected_source_revision=expected_source_revision,
        saved_report={"aaa" * 21: report} if report is not None else None,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_unsupported_binding_blocks_preflight():
    """An unsupported parameter blocks preflight; no invocation IDs returned."""
    domain_unsupported = DomainEvidence(
        family="cpu", name="WIDTH", value_type="range",
        domain_kind="declared", disposition="unsupported",
        evidence_refs=("rtl:WIDTH",),
        reason="no supported binding",
    )
    result = _run(explicit_selected_values={"WIDTH": 8}, domains=[domain_unsupported])
    assert result.status == "blocked"
    assert result.selected_values is None
    assert result.provenance == {}
    assert result.report_id is None
    assert result.invocation_ids == ()
    assert "unsupported_binding" in (result.reason or "")


def test_wrong_family_blocks_preflight():
    """A domain from a different family blocks preflight."""
    domain_wrong = DomainEvidence(
        family="gpu", name="WIDTH", value_type="range",
        domain_kind="declared", disposition="searchable",
        evidence_refs=("rtl:WIDTH",),
        binding={"kind": "verilog_top_param", "target": "WIDTH"},
        seed=8, seed_evidence_ref="rtl:WIDTH",
    )
    result = _run(explicit_selected_values={"WIDTH": 8}, domains=[domain_wrong])
    assert result.status == "blocked"
    assert "wrong_family" in (result.reason or "")


def test_type_conflict_blocks_preflight():
    """Wrong type for an int domain blocks preflight."""
    result = _run(explicit_selected_values={"WIDTH": "8"})
    assert result.status == "blocked"
    assert result.selected_values is None
    assert "type_conflict" in (result.reason or "")


def test_range_conflict_blocks_preflight():
    """Value outside documented range blocks preflight."""
    result = _run(explicit_selected_values={"WIDTH": 17})
    assert result.status == "blocked"
    assert "range_conflict" in (result.reason or "")


def test_source_backed_explicit_typed_choice_proposed():
    """Preflight ready with no saved report returns proposed."""
    result = _run(explicit_selected_values={"WIDTH": 4})
    assert result.status == "proposed"
    assert result.selected_values == {"WIDTH": 4}
    assert result.provenance == {"WIDTH": "explicit_request"}
    assert result.report_id is None
    assert result.invocation_ids == ()
    assert result.reason == "ready, no saved report"


def test_source_backed_seed_proposed():
    """Source-declared seed with no saved report returns proposed."""
    result = _run()
    assert result.status == "proposed"
    assert result.selected_values == {"WIDTH": 8}
    assert result.provenance == {"WIDTH": "rtl:WIDTH"}
    assert result.report_id is None


def test_saved_report_empty_mapping_proposed():
    """Empty saved_report mapping returns proposed."""
    result = _run(report=_make_report(), expected_source_revision="zzz" * 21)
    assert result.status == "proposed"


def test_saved_report_source_revision_mismatch_proposed():
    """Saved report keyed by different revision returns proposed."""
    result = _run(
        report=_make_report(),
        expected_source_revision="zzz" * 21,
    )
    assert result.status == "proposed"


def test_matching_saved_validated_attempt_with_invocation_ids():
    """A validated attempt with actual invocation IDs returns validated."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="d" * 64,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
        invocation_ids=("inv-001", "inv-002"),
    )
    result = _run(
        explicit_selected_values={"WIDTH": 4},
        report=report,
        expected_source_revision="aaa" * 21,
    )
    assert result.status == "validated"
    assert result.selected_values == {"WIDTH": 4}
    assert result.provenance == {"WIDTH": "explicit_request"}
    assert result.report_id == "d" * 64
    assert result.invocation_ids == ("inv-001", "inv-002")
    assert "validated" in (result.reason or "")


def test_matching_saved_rejected_attempt():
    """A rejected attempt with actual invocation IDs returns rejected."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="e" * 64,
        final_status="no_success",
        selected_values={"WIDTH": 4},
        outcome="rejected",
        invocation_ids=("inv-003",),
    )
    result = _run(
        explicit_selected_values={"WIDTH": 4},
        report=report,
        expected_source_revision="aaa" * 21,
    )
    assert result.status == "rejected"
    assert result.selected_values == {"WIDTH": 4}
    assert result.report_id == "e" * 64
    assert result.invocation_ids == ("inv-003",)
    assert "rejected" in (result.reason or "")


def test_empty_invocation_ids_raises_value_error():
    """Empty invocation_ids in report raises ValueError."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="f" * 64,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
        invocation_ids=(),
    )
    with pytest.raises(ValueError, match="invocation_id"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_forged_invocation_ids_raises_value_error():
    """Invocation ID not found in report candidates raises ValueError."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="a0" * 32,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
        invocation_ids=("inv-fake",),
    )
    # Replace the candidate invocations with a different ID
    report["candidates"][0]["invocations"] = [
        {"invocation_id": "inv-real", "command": "verilator", "outcome": "success"}
    ]
    with pytest.raises(ValueError, match="invocation_id"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_stale_source_revision_raises_value_error():
    """Report source_revision differs from expected raises ValueError."""
    report = _make_report(
        source_revision="zzz" * 21,  # different from expected
        report_id="a1" * 32,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
    )
    with pytest.raises(ValueError, match="source_revision"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_selected_value_mismatch_raises_value_error():
    """Report selected_values differ from preflight raises ValueError."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="a2" * 32,
        final_status="success",
        selected_values={"WIDTH": 8},  # different from explicit
        outcome="validated",
    )
    with pytest.raises(ValueError, match="selected_values"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_report_id_malformed_raises_value_error():
    """Non-64-hex report_id raises ValueError."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="short",  # too short
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
    )
    with pytest.raises(ValueError, match="report_id"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_report_id_uppercase_raises_value_error():
    """report_id with uppercase hex chars raises ValueError."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="A" * 64,  # uppercase
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
    )
    with pytest.raises(ValueError, match="report_id"):
        _run(
            explicit_selected_values={"WIDTH": 4},
            report=report,
            expected_source_revision="aaa" * 21,
        )


def test_incomplete_attempt_stays_blocked_with_invocation_ids():
    """An untried attempt stays blocked; invocation IDs preserved from report."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="a3" * 32,
        final_status="no_success",
        selected_values={"WIDTH": 4},
        outcome="untried",
        invocation_ids=("inv-004",),
    )
    result = _run(
        explicit_selected_values={"WIDTH": 4},
        report=report,
        expected_source_revision="aaa" * 21,
    )
    assert result.status == "blocked"
    assert result.selected_values == {"WIDTH": 4}
    assert result.provenance == {"WIDTH": "explicit_request"}


def test_inputs_unchanged():
    """Verify that inputs are not mutated by parameter_advice."""
    domain = _domain()
    cat = _catalog()
    explicit = {"WIDTH": 4}
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="a4" * 32,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
    )
    before = deepcopy((domain, cat, explicit, report))
    _run(
        explicit_selected_values=explicit,
        report=report,
        expected_source_revision="aaa" * 21,
    )
    assert (domain, cat, explicit, report) == before


def test_empty_explicit_selected_values_proposed():
    """Empty explicit_selected_values is an intentional empty selection."""
    result = _run(explicit_selected_values={})
    assert result.status == "proposed"
    assert result.selected_values == {}
    assert result.provenance == {}
    assert result.report_id is None


def test_multiple_domains_proposed():
    """Multiple domains with explicit selection returns proposed."""
    domains = [
        _domain("WIDTH"),
        DomainEvidence(
            family="cpu", name="DEPTH", value_type="int",
            domain_kind="declared", disposition="searchable",
            evidence_refs=("rtl:DEPTH",),
            binding={"kind": "verilog_top_param", "target": "DEPTH"},
            seed=32, seed_evidence_ref="rtl:DEPTH",
        ),
    ]
    result = _run(
        explicit_selected_values={"WIDTH": 4, "DEPTH": 64},
        domains=domains,
        cat=_catalog(
            {"name": "WIDTH", "type": "range", "min": 0, "max": 16, "step": 2,
             "default": 8, "application": {"kind": "verilog_top_param", "target": "WIDTH"}},
            {"name": "DEPTH", "type": "int", "default": 32,
             "application": {"kind": "verilog_top_param", "target": "DEPTH"}},
        ),
    )
    assert result.status == "proposed"
    assert result.selected_values == {"WIDTH": 4, "DEPTH": 64}
    assert result.provenance == {"WIDTH": "explicit_request", "DEPTH": "explicit_request"}


def test_validated_report_preserves_provenance_from_preflight():
    """Provenance comes from preflight, not from report commentary."""
    report = _make_report(
        source_revision="aaa" * 21,
        report_id="a5" * 32,
        final_status="success",
        selected_values={"WIDTH": 4},
        outcome="validated",
    )
    result = _run(
        explicit_selected_values={"WIDTH": 4},
        report=report,
        expected_source_revision="aaa" * 21,
    )
    assert result.provenance == {"WIDTH": "explicit_request"}
    assert result.report_id == "a5" * 32
    assert result.status == "validated"
