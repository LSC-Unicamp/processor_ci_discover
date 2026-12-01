"""Read-only DIS-D checks over the accepted pinned report and catalog pairs."""
import json
from dataclasses import fields
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord, CandidateResult, DiagnosticRecord, DiscoveryReport,
)
from processor_discover.core.curated_publisher import preflight_curated_publication

pytest.importorskip("processor_ci_configuration_contracts")

ROOT = Path(__file__).resolve().parents[1]
RV = Path("/home/gabcro/Code/Processor_CI/RV-Bench/config/cores")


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
    assert report.to_dict() == {k: v for k, v in raw.items() if k != "wrapper_handoff"}
    return report


@pytest.mark.parametrize("key,report_name,flat_name,catalog_name", [
    ("ibex", "cfg02-ibex/profile-report.json", "ibex.json", "ibex.params.json"),
    ("VexRiscv", "cfg02-vexriscv/report.json", "vexriscv_minimal.json", "vexriscv.params.json"),
])
def test_pinned_preflight(key, report_name, flat_name, catalog_name):
    report_path = ROOT / "docs/evidence" / report_name
    saved = report_path.read_bytes()
    report = _report(json.loads(saved))
    flat = json.loads((RV / flat_name).read_bytes())
    catalog = json.loads((RV / "params" / catalog_name).read_bytes())
    selected = flat["parameters"]
    assert selected == {}
    values = {"config_key": key, "name": flat["name"], "folder": flat["folder"],
              "repository": flat["repository"]}
    attribution = {k: {"source": "pinned flat config", "evidence": str(RV / flat_name), "value": v}
                   for k, v in values.items()}
    options = {}
    if key == "VexRiscv":
        authored = report.output_json["source_files"]
        assert authored.count("src/main/scala/vexriscv/demo/MuraxUtiles.scala") == 2
        options["authored_source_override"] = {
            "source_files": authored, "reason": "Preserve reviewed legacy authored occurrence order",
            "evidence_ref": f"{report_name}#output_json/source_files",
            "review_target": "DIS-D VexRiscv authored sources"}
    digest = sha256(json.dumps(catalog, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode()).hexdigest()
    plan = preflight_curated_publication(
        report, report_path=str(report_path), saved_report_bytes=saved,
        catalog_path=str(RV / "params" / catalog_name), catalog=catalog,
        catalog_sha256=digest, **values, family=flat["param_family"],
        selected_values=selected, attribution=attribution, **options)
    assert plan["publication_allowed"] is False
    assert plan["source_projection"]["normal"]["rtl_files"] == report.successful_candidate.source_sets["files"]
    assert plan["selected_projection"]["selected_values"] == {}
    if key == "ibex":
        assert len(plan["source_projection"]["normal"]["rtl_files"]) == 58
        assert len(plan["source_projection"]["simulation"]["rtl_files"]) == 8
    else:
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
                authored_source_override=bad)
