"""Read-only DIS-D checks over the accepted pinned report and catalog pairs."""
import json
from dataclasses import fields
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord, CandidateResult, DiagnosticRecord, DiscoveryReport,
)
from processor_discover.reporting.curated_publisher import preflight_curated_publication

pytest.importorskip("processor_ci_configuration_contracts")

ROOT = Path(__file__).resolve().parents[1]
RV = Path("/home/gabcro/Code/Processor_CI/RV-Bench/config/cores")
PINS = {
    "ibex": (
        "2faf4aea573c0323f005c4fe094cad9bc9d1a4e8c0a0ba965245e917f0f824a4",
        "4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216",
        "7d5095c873b938d269ad545a8fdf37bcb6b06f21528a5dc8b108c8c4767aa3fe",
    ),
    "VexRiscv": (
        "5cc0e0194c4c86f90f002472fa98648fd9dd103568f37dffbe0ca9b259a7fb12",
        "0b93b78d9e513a3dc690a4b1ab4616cf1e240725966b4d42f13a3f72b9c05ce6",
        "d97061fc75e9c71a36f9952dfb4d4867006762ec3d89f9e6a051644e08d300ac",
    ),
}


def _report(raw):
    c = raw["successful_candidate"]
    aliases = {"log_file": "log_path"}
    values = {aliases.get(k, k): v for k, v in c.items()}
    values["invocations"] = [CandidateInvocationRecord(**{k: v for k, v in item.items()
                            if k in {f.name for f in fields(CandidateInvocationRecord)}})
                             for item in c["invocations"]]
    values["diagnostics"] = [DiagnosticRecord(**item) for item in c["diagnostics"]]
    candidate = CandidateResult(**{k: v for k, v in values.items()
                                    if k in {f.name for f in fields(CandidateResult)}})
    report = DiscoveryReport(**{k: v for k, v in raw.items()
                                if k in {f.name for f in fields(DiscoveryReport)}})
    report.candidates = [candidate]
    report.successful_candidate = candidate
    report.repo_root = c["repo_root"]
    saved = report.to_dict()
    assert {k: saved[k] for k in raw if k != "wrapper_handoff"} == {
        k: v for k, v in raw.items() if k != "wrapper_handoff"
    }
    assert set(saved) - set(raw) == {
        "canonical_config_artifact", "generator_recipes", "source_pin_reusable"
    }
    return report


@pytest.mark.parametrize("key,report_name,flat_name,catalog_name", [
    ("ibex", "cfg02-ibex/profile-report.json", "ibex.json", "ibex.params.json"),
    ("VexRiscv", "cfg02-vexriscv/report.json", "VexRiscv.json", "vexriscv.params.json"),
])
def test_pinned_preflight(key, report_name, flat_name, catalog_name):
    report_path = ROOT / "docs/evidence" / report_name
    saved = report_path.read_bytes()
    assert sha256(saved).hexdigest() == PINS[key][0]
    report = _report(json.loads(saved))
    flat_bytes = (RV / flat_name).read_bytes()
    assert sha256(flat_bytes).hexdigest() == PINS[key][1]
    flat = json.loads(flat_bytes)
    catalog_bytes = (RV / "params" / catalog_name).read_bytes()
    assert sha256(catalog_bytes).hexdigest() == PINS[key][2]
    catalog = json.loads(catalog_bytes)
    selected = flat["parameters"]
    values = {"config_key": key, "name": flat["name"], "folder": flat["folder"],
              "repository": flat["repository"]}
    attribution = {k: {"source": "pinned flat config", "evidence": str(RV / flat_name), "value": v}
                   for k, v in values.items()}
    options = {}
    if key == "VexRiscv":
        authored = flat["source_files"]
        assert authored.count("src/main/scala/vexriscv/demo/MuraxUtiles.scala") == 2
        options["authored_source_override"] = {
            "source_files": authored, "reason": "Preserve reviewed legacy authored occurrence order",
            "evidence_ref": f"{flat_name}#source_files",
            "review_target": "DIS-D VexRiscv authored sources"}
    digest = sha256(json.dumps(catalog, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode()).hexdigest()
    plan = preflight_curated_publication(
        report, report_path=str(report_path), saved_report_bytes=saved,
        catalog_path=str(RV / "params" / catalog_name), catalog=catalog,
        catalog_sha256=digest, **values, family=flat["param_family"],
        selected_values=selected, attribution=attribution,
        legacy_input_bytes=flat_bytes,
        legacy_input_sha256=sha256(flat_bytes).hexdigest(), **options)
    assert plan["publication_allowed"] is False
    assert plan["source_projection"]["normal"]["rtl_files"] == report.successful_candidate.source_sets["files"]
    assert plan["selected_projection"]["selected_values"] == selected
    if key == "ibex":
        assert len(plan["source_projection"]["normal"]["rtl_files"]) == 58
        assert len(plan["source_projection"]["simulation"]["rtl_files"]) == 8
        assert selected == {}
    else:
        assert len(selected) == 12
        assert len(plan["selected_projection"]["selected_names_order"]) == 12
        assert plan["selected_binding_evidence"] == "declared_projection_only"
        assert plan["selected_execution_evidence"]["gen_entry_point"]["status"] == "observed_invocation"
        assert all(item["status"] == "unavailable" for name, item in
                   plan["selected_execution_evidence"].items() if name != "gen_entry_point")
        assert plan["source_proposal"]["source_files"] != authored
        assert plan["source_projection"]["normal"]["source_files"] == authored
        assert plan["source_projection"]["normal"]["rtl_files"] == ["VexRiscv.v"]
        bad = dict(options["authored_source_override"], source_files=authored[:-1])
        with pytest.raises(ValueError, match="authored source override differs"):
            preflight_curated_publication(
                report, report_path=str(report_path), saved_report_bytes=saved,
                catalog_path=str(RV / "params" / catalog_name), catalog=catalog,
                catalog_sha256=digest, **values, family=flat["param_family"],
                selected_values=selected, attribution=attribution,
                legacy_input_bytes=flat_bytes,
                legacy_input_sha256=sha256(flat_bytes).hexdigest(),
                authored_source_override=bad)
        with pytest.raises(ValueError, match="selected values differ from pinned legacy input"):
            preflight_curated_publication(
                report, report_path=str(report_path), saved_report_bytes=saved,
                catalog_path=str(RV / "params" / catalog_name), catalog=catalog,
                catalog_sha256=digest, **values, family=flat["param_family"],
                selected_values={}, attribution=attribution,
                legacy_input_bytes=flat_bytes,
                legacy_input_sha256=sha256(flat_bytes).hexdigest(),
                **options)
