"""The Phase 8 search evidence remains separate from selected config facts."""

import json

import pytest

from processor_discover.core.api import DiscoveryReport
from processor_discover.core.output import save_discovery_report
from processor_discover.core.phase7_catalog_parameters import adapt_ledger
from processor_discover.core.phase8_domain import (
    DomainEvidence, SearchAttemptEvidence, validate_catalog_dispositions,
)


def test_domain_and_attempt_save_without_changing_report_identity(tmp_path):
    domain = DomainEvidence(
        family="ibex", name="RV32E", value_type="bool",
        domain_kind="declared", disposition="searchable",
        evidence_refs=("rtl/ibex_core.sv:RV32E",),
        candidates=(False, True),
        source_sha256="a" * 64,
        binding={"kind": "verilog_top_param", "target": "RV32E"},
        seed=False, seed_evidence_ref="rtl/ibex_core.sv:RV32E",
    )
    attempt = SearchAttemptEvidence(
        index=0, selected_values={"RV32E": False}, stage_defines=(),
        outcome="rejected", variant_id="rv32e-false",
        invocation_ids=("invocation:0",), reason="frontend rejected exact vector",
    )
    report = DiscoveryReport(repo_name="tiny")
    before = report.to_dict()["report_id"]
    report.parameter_search = {
        "request_id": "b" * 64, "domains": [domain.to_dict()],
        "attempt": attempt.to_dict(),
    }
    path = save_discovery_report(report, str(tmp_path), "tiny")
    saved = json.loads(open(path, encoding="utf-8").read())
    assert saved["report_id"] == before
    assert saved["parameter_search"]["domains"][0]["seed"] is False
    assert saved["parameter_search"]["attempt"]["outcome"] == "rejected"
    assert saved["output_json"] is None


def test_frozen_ledger_and_untried_attempt_require_honest_evidence():
    ledger = adapt_ledger()
    ids = {row.id for row in ledger.parameters}
    assert len(ids) == 179
    validate_catalog_dispositions({key: "unknown" for key in ids}, expected_ids=ids)
    with pytest.raises(ValueError, match="179"):
        validate_catalog_dispositions({key: "unknown" for key in list(ids)[:-1]}, expected_ids=ids)
    with pytest.raises(ValueError, match="invocation"):
        SearchAttemptEvidence(0, {}, (), "untried", "v0", ("made-up",), "budget").to_dict()
    with pytest.raises(ValueError, match="source or reviewed preset"):
        DomainEvidence("ibex", "RV32E", "bool", "declared", "searchable",
                       ("rtl/ibex_core.sv:RV32E",), (False, True),
                       binding={"kind": "verilog_top_param", "target": "RV32E"},
                       seed=False).to_dict()


def test_documented_integer_bounds_survive_report_evidence(tmp_path):
    domain = DomainEvidence(
        "ibex", "ICacheSize", "range", "catalog_correlated", "searchable",
        ("doc:ICacheSize",), (0, 4096), binding={"kind": "verilog_top_param", "target": "ICacheSize"},
        range_min=0, range_max=4096, range_step=1024,
    )
    report = DiscoveryReport(repo_name="tiny", parameter_search={
        "request_id": "c" * 64, "domains": [domain.to_dict()],
        "attempt": SearchAttemptEvidence(0, {}, (), "untried", "v0", (), "budget").to_dict(),
    })
    saved = json.loads(open(save_discovery_report(report, str(tmp_path), "tiny"), encoding="utf-8").read())
    assert saved["parameter_search"]["domains"][0]["range_step"] == 1024
