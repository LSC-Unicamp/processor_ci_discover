"""Focused DIS-D non-writing preflight and blocked publication checkpoint."""
import json
from copy import deepcopy
from hashlib import sha256

import pytest

from processor_discover.core.api import CandidateResult, CandidateInvocationRecord, DiscoveryReport
from processor_discover.core.curated_publisher import preflight_curated_publication, publish_curated_core

neutral = pytest.importorskip("processor_ci_configuration_contracts")


def fixture(family):
    name = family.lower()
    files = [f"rtl/{name}.sv", f"rtl/{name}_pkg.sv"]
    catalog = {"parameters": [{"name": f"P{i}", "type": "int", "application":
               {"kind": "verilog_top_param", "target": f"P{i}"}} for i in range(49)]}
    candidate = CandidateResult(top_module=name, status="compilation_success", files=files,
                                include_dirs=["rtl"], build_context={"selected_binding": {
                                    "top_module": name, "verilog_params": {"P0": "2"},
                                    "vhdl_generics": {}, "generator_inputs": {}}})
    candidate.source_sets = {"status": "proposed", "errors": [], "files": files,
                             "source_files": [files[0]],
                             "simulation": {"include": [], "exclude": [files[1]],
                                            "effective_files": [files[0]]},
                             "vhdl": {"default_library": None, "library_overrides": {}}}
    report = DiscoveryReport(repo_name=name, repository_url=f"https://example.org/{name}",
                             candidates=[candidate], successful_candidate=candidate,
                             provenance={"repository_revision": "abc123"})
    values = {"config_key": name, "name": name.upper(), "folder": name,
              "repository": report.repository_url}
    attribution = {key: {"source": "reviewed manifest", "evidence": "review:1", "value": value}
                   for key, value in values.items()}
    catalog_digest = sha256(json.dumps(catalog, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False).encode()).hexdigest()
    args = dict(report_path="reports/report.json", saved_report_bytes=json.dumps(report.to_dict()).encode(),
                catalog_path=f"catalog/{family}.json", catalog=catalog, catalog_sha256=catalog_digest,
                **values, family=family, selected_values={"P0": 2}, attribution=attribution)
    return report, args


def test_two_core_roundtrip_and_blocked_publication():
    for family in ("ibex", "vexriscv"):
        report, args = fixture(family)
        before = deepcopy(report)
        plan = preflight_curated_publication(report, **args)
        core = plan["core_draft"]
        assert neutral.load_core(core, config_key=family).raw == core
        assert plan["source_projection"]["normal"]["rtl_files"] == report.successful_candidate.files
        assert plan["source_projection"]["simulation"]["rtl_files"] == [report.successful_candidate.files[0]]
        assert len(args["catalog"]["parameters"]) == 49
        assert core["design"]["selected_values"] == {"P0": 2}
        assert plan["report_reference"]["report_id"] == report.to_dict()["report_id"]
        assert plan["publication_allowed"] is False and report == before
        with pytest.raises(RuntimeError, match="CFG-02"):
            publish_curated_core(plan, approved=True)
        legacy = neutral.load_legacy({"files": ["old.sv"], "connections": {"reset": None}},
                                     config_key=family, adapter_version="rvbench-v1.3")
        assert legacy.field_state("parameters") == "omitted"
        assert legacy.raw["connections"]["reset"] is None


def test_failed_unreviewed_or_mismatched_evidence_rejected():
    report, args = fixture("ibex")
    bad = deepcopy(report)
    bad.successful_candidate = None
    with pytest.raises(ValueError, match="successful"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="saved report"):
        preflight_curated_publication(report, **(args | {"saved_report_bytes": b'{}'}))
    bad = deepcopy(report)
    bad.successful_candidate.build_context["selected_binding"]["verilog_params"] = {"P0": "3"}
    with pytest.raises(ValueError, match="selected binding"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="catalog digest"):
        preflight_curated_publication(report, **(args | {"catalog_sha256": "0" * 64}))
    bad = deepcopy(report)
    bad.successful_candidate.source_sets["source_files"] = ["rtl/a.scala", "rtl/a.scala"]
    with pytest.raises(Exception):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    bad = deepcopy(report)
    bad.preparation_invocations = [CandidateInvocationRecord(command="generator", outcome="success")]
    with pytest.raises(ValueError, match="unreviewed report preparation"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    with pytest.raises(ValueError, match="missing attribution"):
        preflight_curated_publication(report, **(args | {"attribution": {}}))
    bad = deepcopy(report)
    bad.successful_candidate.source_sets["simulation"]["effective_files"] = ["rtl/wrong.sv"]
    with pytest.raises(ValueError, match="simulation"):
        preflight_curated_publication(bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
