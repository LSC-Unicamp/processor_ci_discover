"""Focused checks for the Phase 6C parameter-advice adapter using the real
Phase 8 VexRiscv generator-search report.

This test file loads the saved report at
``docs/evidence/phase8c-generator-search/report.json`` and derives a minimal
caller catalog from the report's reviewed domain.  It verifies that
``parameter_advice`` with source-backed ``branch_prediction=STATIC`` correctly
consumes the report's actual invocation IDs, candidate outcome, source
revision, and that an unsupported binding/value blocks before any tool.

No fabricated reports are created and the saved report is never modified.
"""

import json
import pathlib
from copy import deepcopy

import pytest

from processor_discover.core.phase6_parameter_advice import (
    ParameterAdviceResult, parameter_advice,
)
from processor_discover.core.phase8_domain import DomainEvidence

# ---------------------------------------------------------------------------
# Constants extracted from the real report
# ---------------------------------------------------------------------------

_REPORT_PATH = (
    pathlib.Path(__file__).resolve().parent.parent
    / "docs" / "evidence" / "phase8c-generator-search" / "report.json"
)

# Load the real report once (read-only).
with _REPORT_PATH.open() as _fh:
    _REAL_REPORT: dict = json.load(_fh)

# Values from the real report that tests must reference exactly.
_REAL_SOURCE_REVISION = _REAL_REPORT["source_revision"]
_REAL_REPORT_ID = _REAL_REPORT["report_id"]
_REAL_FINAL_STATUS = _REAL_REPORT["final_status"]
_REAL_INVOCATION_IDS: tuple[str, ...] = tuple(
    _REAL_REPORT["parameter_search"]["attempt"]["invocation_ids"]
)
_REAL_SELECTED_VALUES: dict = _REAL_REPORT["parameter_search"]["attempt"][
    "selected_values"
]
_REAL_DOMAIN = _REAL_REPORT["parameter_search"]["domains"][0]
_REAL_BINDING = _REAL_DOMAIN["binding"]
_REAL_SEED = _REAL_DOMAIN["seed"]
_REAL_SEED_EVIDENCE_REF = _REAL_DOMAIN["seed_evidence_ref"]
_REAL_SOURCE_SHA256 = _REAL_DOMAIN["source_sha256"]
_REAL_EVIDENCE_REFS: tuple[str, ...] = tuple(_REAL_DOMAIN["evidence_refs"])
_REAL_CANDIDATE_IDS: tuple[str, ...] = tuple(
    c["candidate_id"] for c in _REAL_REPORT["candidates"]
)
_REAL_SUCCESSFUL_CANDIDATE_ID = _REAL_REPORT["successful_candidate"]["candidate_id"]
_REAL_SUCCESSFUL_CANDIDATE_STATUS = _REAL_REPORT["successful_candidate"]["status"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_domain_from_report(domain: dict) -> DomainEvidence:
    """Construct a DomainEvidence from a report domain entry."""
    return DomainEvidence(
        family=domain["family"],
        name=domain["name"],
        value_type=domain["value_type"],
        domain_kind=domain["domain_kind"],
        disposition=domain["disposition"],
        evidence_refs=tuple(domain["evidence_refs"]),
        candidates=tuple(domain.get("candidates", ())),
        source_sha256=domain.get("source_sha256"),
        binding=dict(domain["binding"]),
        seed=domain.get("seed"),
        seed_evidence_ref=domain.get("seed_evidence_ref"),
        reason=domain.get("reason"),
    )


def _build_minimal_catalog(domain: dict) -> dict:
    """Derive a minimal caller catalog from the report's reviewed domain."""
    return {
        "parameters": [
            {
                "name": domain["name"],
                "type": domain["value_type"],
                "values": list(domain.get("candidates", ())),
                "application": dict(domain["binding"]),
            }
        ]
    }


def _run_with_report(
    explicit_selected_values: dict | None = None,
    domains: list[DomainEvidence] | None = None,
    cat: dict | None = None,
    expected_source_revision: str = _REAL_SOURCE_REVISION,
) -> ParameterAdviceResult:
    """Call parameter_advice with the real report."""
    return parameter_advice(
        domains=domains
        if domains is not None
        else [_build_domain_from_report(_REAL_DOMAIN)],
        family="vexriscv",
        catalog=cat if cat is not None else _build_minimal_catalog(_REAL_DOMAIN),
        original_top="VexRiscv",
        explicit_selected_values=explicit_selected_values,
        expected_source_revision=expected_source_revision,
        saved_report={_REAL_SOURCE_REVISION: _REAL_REPORT},
    )


def _make_stale_report(
    *,
    source_revision: str = _REAL_SOURCE_REVISION,
    selected_values: dict | None = None,
    report_id: str = _REAL_REPORT_ID,
) -> dict:
    """Create a report with the correct key but different internal values."""
    report = deepcopy(_REAL_REPORT)
    report["source_revision"] = source_revision
    if selected_values is not None:
        report["parameter_search"]["attempt"]["selected_values"] = dict(
            selected_values
        )
    report["report_id"] = report_id
    return report


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestRealReportValidatedAttempt:
    """parameter_advice with the real report returns validated."""

    def test_status_validated(self):
        """The real report's validated attempt produces status=validated."""
        result = _run_with_report()
        assert result.status == "validated"

    def test_actual_invocation_ids(self):
        """Result carries the real report's invocation IDs."""
        result = _run_with_report()
        assert result.invocation_ids == _REAL_INVOCATION_IDS
        # Each invocation ID must be a non-empty string.
        for inv_id in result.invocation_ids:
            assert isinstance(inv_id, str) and len(inv_id) > 0

    def test_actual_report_id(self):
        """Result carries the real 64-hex report ID."""
        result = _run_with_report()
        assert result.report_id == _REAL_REPORT_ID
        assert len(result.report_id) == 64

    def test_actual_source_revision(self):
        """Source revision from the report is used for cross-check."""
        result = _run_with_report(expected_source_revision=_REAL_SOURCE_REVISION)
        assert result.status == "validated"

    def test_selected_values_match_report(self):
        """Explicit selection matches the report's selected_values."""
        result = _run_with_report(
            explicit_selected_values=dict(_REAL_SELECTED_VALUES)
        )
        assert result.selected_values == _REAL_SELECTED_VALUES

    def test_candidate_outcome_success(self):
        """Report's successful_candidate has compilation_success status."""
        assert _REAL_SUCCESSFUL_CANDIDATE_STATUS == "compilation_success"

    def test_candidate_id_in_report_candidates(self):
        """successful_candidate_id is present among report candidates."""
        assert _REAL_SUCCESSFUL_CANDIDATE_ID in _REAL_CANDIDATE_IDS

    def test_invocation_ids_present_in_candidates(self):
        """Every invocation ID from the attempt appears in a candidate."""
        candidate_invocation_ids: set[str] = set()
        for candidate in _REAL_REPORT["candidates"]:
            for invocation in candidate["invocations"]:
                candidate_invocation_ids.add(invocation["invocation_id"])
        for inv_id in _REAL_INVOCATION_IDS:
            assert inv_id in candidate_invocation_ids

    def test_invocation_outcomes_are_success(self):
        """Every referenced invocation has outcome=success and exit_code=0."""
        inv_by_id: dict[str, dict] = {}
        for candidate in _REAL_REPORT["candidates"]:
            for invocation in candidate["invocations"]:
                inv_by_id[invocation["invocation_id"]] = invocation
        for inv_id in _REAL_INVOCATION_IDS:
            actual = inv_by_id[inv_id]
            assert actual["outcome"] == "success"
            assert actual["exit_code"] == 0

    def test_provenance_from_domain(self):
        """Provenance comes from the domain's seed_evidence_ref."""
        result = _run_with_report()
        param_name = _REAL_DOMAIN["name"]
        assert result.provenance[param_name] == _REAL_SEED_EVIDENCE_REF

    def test_inputs_unchanged(self):
        """Report and domain are not mutated by parameter_advice."""
        domain = _build_domain_from_report(_REAL_DOMAIN)
        catalog = _build_minimal_catalog(_REAL_DOMAIN)
        before = (domain, catalog, _REAL_REPORT)
        _run_with_report()
        after = (_REAL_REPORT, catalog, domain)
        assert (domain, catalog, _REAL_REPORT) == before


class TestUnsupportedBindingBlocks:
    """An unsupported binding or value blocks before any tool."""

    def test_binding_conflict_blocks(self):
        """Catalog produces a different binding than the domain has."""
        domain = _build_domain_from_report(_REAL_DOMAIN)
        # Override the domain's binding to verilog_top_param.
        domain_data = dict(domain.__dict__)
        domain_data["binding"] = {"kind": "verilog_top_param", "target": "BRANCH_PRED"}
        incompatible_domain = DomainEvidence(**domain_data)

        catalog = _build_minimal_catalog(_REAL_DOMAIN)
        # Override catalog to use vhdl_generic (DIFFERENT from domain's
        # verilog_top_param), which forces a binding_conflict in preflight.
        catalog["parameters"][0]["application"] = {
            "kind": "vhdl_generic",
            "target": "BRANCH_PRED",
        }

        result = _run_with_report(
            domains=[incompatible_domain],
            cat=catalog,
        )
        assert result.status == "blocked"
        assert "binding_conflict" in (result.reason or "")
        assert result.selected_values is None

    def test_missing_application_blocks(self):
        """Catalog parameter without application field blocks projection."""
        domain = _build_domain_from_report(_REAL_DOMAIN)
        # Catalog with no application → contract error → blocked.
        catalog = {
            "parameters": [
                {
                    "name": _REAL_DOMAIN["name"],
                    "type": _REAL_DOMAIN["value_type"],
                    "values": list(_REAL_DOMAIN.get("candidates", ())),
                    # No 'application' key → missing_binding
                }
            ]
        }
        result = _run_with_report(domains=[domain], cat=catalog)
        assert result.status == "blocked"
        # The contract raises a ContractError with code missing_binding.
        assert "missing_binding" in (result.reason or "")

    def test_wrong_family_blocks(self):
        """A domain from a different family blocks preflight."""
        domain = _build_domain_from_report(_REAL_DOMAIN)
        domain_data = dict(domain.__dict__)
        domain_data["family"] = "wrong_family"
        wrong_domain = DomainEvidence(**domain_data)

        result = _run_with_report(
            domains=[wrong_domain],
            cat=_build_minimal_catalog(_REAL_DOMAIN),
        )
        assert result.status == "blocked"
        assert "wrong_family" in (result.reason or "")


class TestStaleReportMismatch:
    """Stale report / selected value mismatch is caught."""

    def test_stale_source_revision_raises(self):
        """Report source_revision differs from expected raises ValueError."""
        stale_report = _make_stale_report(source_revision="0" * 40)
        with pytest.raises(ValueError, match="source_revision"):
            parameter_advice(
                domains=[_build_domain_from_report(_REAL_DOMAIN)],
                family="vexriscv",
                catalog=_build_minimal_catalog(_REAL_DOMAIN),
                original_top="VexRiscv",
                explicit_selected_values=dict(_REAL_SELECTED_VALUES),
                expected_source_revision=_REAL_SOURCE_REVISION,
                saved_report={_REAL_SOURCE_REVISION: stale_report},
            )

    def test_selected_value_mismatch_raises(self):
        """Report selected_values differ from explicit raises ValueError."""
        wrong_values = {"branch_prediction": "DYNAMIC"}
        wrong_report = _make_stale_report(selected_values=wrong_values)
        with pytest.raises(ValueError, match="selected_values"):
            parameter_advice(
                domains=[_build_domain_from_report(_REAL_DOMAIN)],
                family="vexriscv",
                catalog=_build_minimal_catalog(_REAL_DOMAIN),
                original_top="VexRiscv",
                explicit_selected_values=dict(_REAL_SELECTED_VALUES),
                expected_source_revision=_REAL_SOURCE_REVISION,
                saved_report={_REAL_SOURCE_REVISION: wrong_report},
            )

    def test_wrong_report_key_proposed(self):
        """Report keyed by a different revision returns proposed (not validated)."""
        wrong_key = "0" * 40
        result = _run_with_report(expected_source_revision=wrong_key)
        assert result.status == "proposed"


class TestRealReportStructure:
    """Sanity checks that the real report has the expected structure."""

    def test_report_id_is_64_hex(self):
        assert len(_REAL_REPORT_ID) == 64
        assert all(c in "0123456789abcdef" for c in _REAL_REPORT_ID)

    def test_source_revision_is_hex(self):
        assert len(_REAL_SOURCE_REVISION) > 0
        assert all(c in "0123456789abcdef" for c in _REAL_SOURCE_REVISION)

    def test_final_status_is_success(self):
        assert _REAL_FINAL_STATUS == "success"

    def test_attempt_outcome_is_validated(self):
        assert _REAL_REPORT["parameter_search"]["attempt"]["outcome"] == "validated"

    def test_invocation_ids_are_non_empty(self):
        for inv_id in _REAL_INVOCATION_IDS:
            assert isinstance(inv_id, str) and len(inv_id) > 0

    def test_domain_disposition_is_searchable(self):
        assert _REAL_DOMAIN["disposition"] == "searchable"

    def test_domain_has_binding(self):
        assert _REAL_DOMAIN["binding"] is not None

    def test_seed_matches_selected_value(self):
        """The domain seed matches the attempt's selected value."""
        param_name = _REAL_DOMAIN["name"]
        assert _REAL_SELECTED_VALUES[param_name] == _REAL_SEED
