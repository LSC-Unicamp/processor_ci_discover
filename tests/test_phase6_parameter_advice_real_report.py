"""Phase 6C advice against the saved, real Phase 8 VexRiscv attempt."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from processor_discover.core.phase6_parameter_advice import parameter_advice
from processor_discover.core.phase8_domain import DomainEvidence


REPORT_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs/evidence/phase8c-generator-search/report.json"
)


def _inputs():
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    record = report["parameter_search"]["domains"][0]
    domain = DomainEvidence(
        family=record["family"],
        name=record["name"],
        value_type=record["value_type"],
        domain_kind=record["domain_kind"],
        disposition=record["disposition"],
        evidence_refs=tuple(record["evidence_refs"]),
        candidates=tuple(record["candidates"]),
        source_sha256=record["source_sha256"],
        binding=dict(record["binding"]),
        seed=record["seed"],
        seed_evidence_ref=record["seed_evidence_ref"],
    )
    catalog = {"parameters": [{
        "name": record["name"],
        "type": record["value_type"],
        "values": list(record["candidates"]),
        "application": dict(record["binding"]),
    }]}
    return report, domain, catalog


def _advice(report, domain, catalog, saved=None):
    return parameter_advice(
        domains=[domain], family="vexriscv", catalog=catalog,
        original_top="VexRiscv",
        explicit_selected_values=None,
        expected_source_revision=report["source_revision"],
        saved_report={report["source_revision"]: saved or report},
    )


def test_real_phase8_attempt_is_linked_to_successful_candidate():
    report, domain, catalog = _inputs()
    result = _advice(report, domain, catalog)
    attempt = report["parameter_search"]["attempt"]
    successful_id = report["successful_candidate"]["candidate_id"]
    candidate = next(c for c in report["candidates"] if c["candidate_id"] == successful_id)
    invocations = {i["invocation_id"]: i for i in candidate["invocations"]}

    assert result.status == "validated"
    assert result.report_id == report["report_id"]
    assert result.invocation_ids == tuple(attempt["invocation_ids"])
    assert all(invocations[i]["outcome"] == "success" and invocations[i]["exit_code"] == 0
               for i in result.invocation_ids)
    assert result.provenance["branch_prediction"] == domain.seed_evidence_ref


def test_unsupported_binding_blocks_before_saved_result_is_used():
    report, domain, catalog = _inputs()
    catalog["parameters"][0].pop("application")
    result = _advice(report, domain, catalog)
    assert result.status == "blocked"
    assert result.report_id is None
    assert not result.invocation_ids


@pytest.mark.parametrize("field,value", [
    ("source_revision", "0" * 40),
    ("selected_values", {"branch_prediction": "DYNAMIC"}),
])
def test_stale_saved_attempt_cannot_be_validated(field, value):
    report, domain, catalog = _inputs()
    changed = deepcopy(report)
    if field == "selected_values":
        changed["parameter_search"]["attempt"][field] = value
    else:
        changed[field] = value
    with pytest.raises(ValueError):
        _advice(report, domain, catalog, saved=changed)
