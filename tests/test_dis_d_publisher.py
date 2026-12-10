"""Focused DIS-D non-writing preflight and blocked publication checkpoint."""
import json
import subprocess
from copy import deepcopy
from hashlib import sha256

import pytest

from processor_discover.core.api import CandidateResult, CandidateInvocationRecord, DiscoveryReport
from processor_discover.reporting.curated_publisher import (
    preflight_curated_publication, project_curated_job, publish_curated_core,
)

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
        with pytest.raises(ValueError, match="CFG-02"):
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
    duplicate_plan = preflight_curated_publication(
        bad, **(args | {"saved_report_bytes": json.dumps(bad.to_dict()).encode()}))
    assert duplicate_plan["source_projection"]["normal"]["source_files"] == [
        "rtl/a.scala", "rtl/a.scala"]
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


def test_approved_neutral_job_projection_remains_non_writing(tmp_path):
    report, args = fixture("ibex")
    plan = preflight_curated_publication(report, **args)
    rtl = tmp_path / "rtl"
    rtl.mkdir()
    for path in report.successful_candidate.files:
        (tmp_path / path).write_text("module ibex; endmodule\n")
    job = project_curated_job(
        plan, stage="simulation", source_root=tmp_path,
        catalog=args["catalog"], defaults={},
        request={"frontend": "verilator", "frontend_version": "5.054"},
        consumer="rvbench",
    )
    assert job.raw["rtl_files"] == [report.successful_candidate.files[0]]
    assert job.raw["source_files"] == [report.successful_candidate.files[0]]
    assert job.raw["top"] == "ibex"
    assert job.raw["design"]["verilog_params"] == {"P0": "2"}
    assert plan["publication_allowed"] is False
    assert not list(tmp_path.glob("*.json"))


def test_selected_without_observed_binding_is_declared_only():
    report, args = fixture("vexriscv")
    report.successful_candidate.build_context.clear()
    args["saved_report_bytes"] = json.dumps(report.to_dict()).encode()
    plan = preflight_curated_publication(report, **args)
    assert plan["selected_binding_evidence"] == "declared_projection_only"
    assert plan["selected_execution_evidence"]["P0"]["status"] == "unavailable"


def test_committed_receipt_exact_publish_and_refusals(tmp_path, monkeypatch):
    report, args = fixture("vexriscv")
    report.successful_candidate.source_sets["source_files"] = ["rtl/a.scala", "rtl/a.scala"]
    args["saved_report_bytes"] = json.dumps(report.to_dict()).encode()
    plan = preflight_curated_publication(report, **args)
    (tmp_path / "rtl").mkdir()
    for name in report.successful_candidate.files:
        (tmp_path / name).write_text("module vexriscv; endmodule\n")
    job = project_curated_job(plan, stage="normal", source_root=tmp_path,
                              catalog=args["catalog"], defaults={},
                              request={"frontend": "verilator", "frontend_version": "5.054"},
                              consumer="rvbench")
    repo = tmp_path / "review_repo"
    repo.mkdir()
    def git(*parts):
        return subprocess.check_output(["git", "-C", str(repo), *parts], stderr=subprocess.DEVNULL).decode().strip()
    git("init", "-q")
    git("config", "user.email", "review@example.org")
    git("config", "user.name", "Review")
    review = {"gate": "CFG-02-all-consumer", "review_status": "reviewed",
              "comparison_status": "accepted",
              "evidence_ref": "cfg02:comparison:1",
              "core_digest": job.raw["core_digest"],
              "report_reference": plan["report_reference"],
              "effective_job_digest": job.digest, "source_revision": job.raw["source_revision"],
              "stage": job.raw["stage"], "consumer": job.raw["consumer"],
              "profile": {"frontend": job.raw["frontend"],
                          "frontend_version": job.raw["frontend_version"]}}
    blob = json.dumps(review, sort_keys=True).encode()
    (repo / "review.json").write_bytes(blob)
    git("add", "review.json")
    git("commit", "-qm", "review")
    receipt = {"review_commit": git("rev-parse", "HEAD"), "review_path": "review.json",
               "review_sha256": sha256(blob).hexdigest(), "review": review}
    output = tmp_path / "published" / "core.json"
    kwargs = {"effective_job": job, "receipt": receipt, "checkout": repo, "output_path": output}
    with pytest.raises(ValueError, match="not been accepted"):
        publish_curated_core(plan, **kwargs)
    assert not output.exists()
    monkeypatch.setattr("processor_discover.reporting.curated_publisher._ACCEPTED_CFG02_REVIEWS",
                        frozenset({(receipt["review_commit"], receipt["review_path"],
                                    receipt["review_sha256"])}))
    for changed in (
        {"receipt": None}, {"approved": True},
        {"receipt": receipt | {"review_commit": "0" * 40}},
        {"receipt": receipt | {"review": review | {"review_status": "unreviewed"}}},
        {"receipt": receipt | {"review": review | {"comparison_status": "failed"}}},
        {"receipt": receipt | {"review": review | {"gate": "CFG-02-one-consumer"}}},
        {"receipt": receipt | {"review": review | {"core_digest": "0" * 64}}},
        {"receipt": receipt | {"review": review | {"report_reference": {}}}},
        {"receipt": receipt | {"review": review | {"effective_job_digest": "0" * 64}}},
        {"receipt": receipt | {"review": review | {"consumer": "other"}}},
        {"receipt": receipt | {"review": review | {"profile": {}}}},
        {"effective_job": neutral.EffectiveJob(json.dumps(job.raw | {"consumer": "other"}))},
        {"effective_job": neutral.EffectiveJob(json.dumps(job.raw | {"source_revision": "other"}))},
    ):
        with pytest.raises((ValueError, RuntimeError)):
            publish_curated_core(plan, **(kwargs | changed))
        assert not output.exists()
    result = publish_curated_core(plan, **kwargs)
    assert result["report_reference"] == plan["report_reference"]
    assert neutral.load_core(json.loads(output.read_bytes()), config_key="vexriscv").raw == plan["core_draft"]
    assert json.loads(output.read_bytes())["source_sets"]["source_files"] == ["rtl/a.scala", "rtl/a.scala"]
    assert "report_reference" not in json.loads(output.read_bytes())
    output.unlink()
    def fail_replace(*_args):
        raise OSError("rename failed")
    monkeypatch.setattr("processor_discover.reporting.curated_publisher.os.replace", fail_replace)
    with pytest.raises(OSError, match="rename failed"):
        publish_curated_core(plan, **kwargs)
    assert not output.exists() and not list(output.parent.glob("*.tmp"))


def test_dis04_scoped_ibex_receipt_and_atomic_roundtrip(tmp_path, monkeypatch):
    from pathlib import Path
    from test_dis_d_pinned import _report
    from processor_discover.reporting import curated_publisher as publisher

    root = Path(__file__).resolve().parents[1]
    rv = Path('/home/gabcro/Code/Processor_CI/RV-Bench/config/cores')
    saved = (root / 'docs/evidence/cfg02-ibex/profile-report.json').read_bytes()
    flat_bytes = (rv / 'ibex.json').read_bytes()
    flat = json.loads(flat_bytes)
    catalog = json.loads((rv / 'params/ibex.params.json').read_bytes())
    report = _report(json.loads(saved))
    values = {k: flat[k] for k in ('name', 'folder', 'repository')}
    values['config_key'] = 'ibex'
    attribution = {k: {'source': 'pinned flat config', 'evidence': 'ibex.json', 'value': v}
                   for k, v in values.items()}
    plan = preflight_curated_publication(
        report, report_path='docs/evidence/cfg02-ibex/profile-report.json',
        saved_report_bytes=saved, catalog_path='config/cores/params/ibex.params.json',
        catalog=catalog, catalog_sha256=sha256(json.dumps(catalog, sort_keys=True,
        separators=(',', ':'), ensure_ascii=False).encode()).hexdigest(),
        **values, family=flat['param_family'], selected_values=flat['parameters'],
        attribution=attribution, legacy_input_bytes=flat_bytes,
        legacy_input_sha256=sha256(flat_bytes).hexdigest())
    for name in plan['source_projection']['simulation']['rtl_files']:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('module ibex_top; endmodule\n')
    for name in plan['source_projection']['simulation']['include_dirs']:
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    job = project_curated_job(plan, stage='simulation', source_root=tmp_path,
                              catalog=catalog, defaults={}, request={
                                  'frontend': 'verilator', 'frontend_version': '5.054'},
                              consumer='rvbench')
    assert job.digest == publisher._DIS04_JOB_DIGEST
    repo = tmp_path / 'review_repo'
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
    git('init', '-q')
    git('config', 'user.email', 'review@example.org')
    git('config', 'user.name', 'Review')
    review = {'gate': 'DIS-04-ibex-scoped', 'scope': 'rv_bench_rtl_validation',
              'review_status': 'reviewed', 'comparison_status': 'accepted',
              'unavailable_consumers': publisher._DIS04_UNAVAILABLE,
              'legacy_input_reference': plan['legacy_input_reference'],
              'comparison_reference': publisher._DIS04_COMPARISON,
              'core_digest': job.raw['core_digest'], 'report_reference': plan['report_reference'],
              'effective_job_digest': job.digest, 'source_revision': job.raw['source_revision'],
              'stage': 'simulation', 'consumer': 'rvbench',
              'profile': {'frontend': 'verilator', 'frontend_version': '5.054'}}
    blob = json.dumps(review, sort_keys=True).encode()
    (repo / 'review.json').write_bytes(blob)
    for name in ('profile-report.json', 'profile-comparison.json'):
        evidence = repo / 'docs/evidence/cfg02-ibex' / name
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_bytes((root / 'docs/evidence/cfg02-ibex' / name).read_bytes())
    git('add', 'review.json', 'docs/evidence/cfg02-ibex')
    git('commit', '-qm', 'review')
    receipt = {'review_commit': git('rev-parse', 'HEAD'), 'review_path': 'review.json',
               'review_sha256': sha256(blob).hexdigest(), 'review': review}
    output = repo / 'published/core-config/v1/ibex.json'
    kwargs = {'effective_job': job, 'receipt': receipt, 'checkout': repo, 'output_path': output}
    with pytest.raises(ValueError, match='not been accepted'):
        publisher.publish_scoped_ibex_core(plan, **kwargs)
    monkeypatch.setattr(publisher, '_ACCEPTED_DIS04_IBEX_REVIEWS',
                        frozenset({(receipt['review_commit'], receipt['review_path'], receipt['review_sha256'])}))
    with pytest.raises(ValueError, match='output must be'):
        publisher.publish_scoped_ibex_core(plan, **(kwargs | {
            'output_path': tmp_path / 'published/core-config/v1/ibex.json'}))
    comparison_path = repo / 'docs/evidence/cfg02-ibex/profile-comparison.json'
    comparison_bytes = comparison_path.read_bytes()
    comparison_path.write_bytes(comparison_bytes + b' ')
    with pytest.raises(ValueError, match='evidence digest mismatch'):
        publisher.publish_scoped_ibex_core(plan, **kwargs)
    comparison_path.write_bytes(comparison_bytes)
    assert not output.exists()
    for changed in (
        {'review_status': 'unreviewed'}, {'comparison_status': 'unavailable'},
        {'core_digest': '0' * 64}, {'stage': 'normal'}, {'consumer': 'other'},
        {'profile': {}}, {'report_reference': {}}, {'legacy_input_reference': {}},
        {'effective_job_digest': '0' * 64}, {'comparison_reference': {}},
        {'unavailable_consumers': {}},
    ):
        with pytest.raises(ValueError):
            publisher.publish_scoped_ibex_core(plan, **(kwargs | {'receipt': receipt | {'review': review | changed}}))
        assert not output.exists()
    for key, value in [('core_draft', plan['core_draft'] | {'config_key': 'other'}),
                       ('legacy_input_reference', {}), ('report_reference', {}),
                       ('source_projection', plan['source_projection'] | {'simulation':
                        plan['source_projection']['simulation'] | {'rtl_files': []}})]:
        with pytest.raises(ValueError):
            publisher.publish_scoped_ibex_core(plan | {key: value}, **kwargs)
    for field, value in [('stage', 'normal'), ('consumer', 'other'),
                         ('frontend', 'other'), ('frontend_version', '0')]:
        with pytest.raises(ValueError):
            publisher.publish_scoped_ibex_core(plan, **(kwargs | {'effective_job':
                neutral.EffectiveJob(json.dumps(job.raw | {field: value}))}))
    result = publisher.publish_scoped_ibex_core(plan, **kwargs)
    authored = json.loads(output.read_bytes())
    assert neutral.load_core(authored, config_key='ibex').raw == plan['core_draft']
    assert neutral.resolve_core_sources(authored, stage='simulation') == plan['source_projection']['simulation']
    assert authored['source_sets'] == plan['core_draft']['source_sets']
    assert all(k not in authored for k in ('report_reference', 'catalog_reference', 'review_reference'))
    assert all(k in result for k in ('report_reference', 'catalog_reference', 'review_reference'))
    assert sha256((rv / 'ibex.json').read_bytes()).hexdigest() == publisher._DIS04_LEGACY_SHA256
