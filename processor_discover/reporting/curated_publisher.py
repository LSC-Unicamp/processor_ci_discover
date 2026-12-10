"""DIS-D detached preflight and gated atomic core-config/v1 publication.

The receipt has ``review_commit`` and ``review_path`` locating a committed JSON
blob, plus ``review_sha256`` and the blob's ``review`` object. The review object
contains gate="CFG-02-all-consumer", review_status="reviewed",
comparison_status="accepted", evidence_ref,
core_digest, report_reference,
effective_job_digest, source_revision, stage, consumer and profile. The profile
is the effective job's frontend and frontend_version. The locator is accepted
only when its commit is an ancestor of the supplied checkout's HEAD and the
exact commit/path/blob digest has been added to the reviewed receipt allowlist.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping

from processor_discover.core.api import DiscoveryReport
from processor_discover.reporting.curated_core_draft import build_curated_core_draft

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
# Main adds an exact tuple only after accepting the CFG-02 consumer review.
# An arbitrary caller-created Git commit is not a publication authorization.
_ACCEPTED_CFG02_REVIEWS: frozenset[tuple[str, str, str]] = frozenset()


def _reference(path: str, digest: str) -> dict[str, str]:
    if not isinstance(path, str) or not path or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("reference requires a path and SHA-256 digest")
    return {"path": path, "sha256": digest}


def preflight_curated_publication(
    report: DiscoveryReport, *, report_path: str, saved_report_bytes: bytes,
    catalog_path: str, catalog: Mapping[str, Any], catalog_sha256: str,
    legacy_input_bytes: bytes | None = None, legacy_input_sha256: str | None = None,
    **draft_options: Any,
) -> dict[str, Any]:
    """Return a detached non-writing plan for one validated core-config/v1 draft.

    The catalog digest is over compact sorted JSON of the existing catalog. The
    report digest is over the exact supplied saved bytes. Both references stay
    outside the authored core document. A plan never authorizes publication.
    """
    from processor_ci_configuration_contracts import (
        load_core, load_legacy, project_selected_values, resolve_core_sources,
    )

    if not isinstance(report, DiscoveryReport):
        raise ValueError("actual DiscoveryReport required")
    if not isinstance(saved_report_bytes, bytes):
        raise ValueError("saved report bytes required")
    snapshot = report.to_dict()
    try:
        saved = json.loads(saved_report_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid saved report") from exc
    # Saved handoff references are appended after the DiscoveryReport is
    # serialized. They are not part of its report identity.
    saved_core = dict(saved) if isinstance(saved, dict) else saved
    if isinstance(saved_core, dict):
        saved_core.pop("wrapper_handoff", None)
    # Older saved reports predate these additive fields. Their values are
    # derived from already compared provenance, or are absent optional facts.
    legacy_optional = {"source_pin_reusable", "generator_recipes",
                       "canonical_config_artifact"}
    if (not isinstance(saved_core, dict)
            or set(saved_core) - set(snapshot)
            or set(snapshot) - set(saved_core) - legacy_optional
            or {key: snapshot.get(key) for key in saved_core} != saved_core):
        raise ValueError("saved report differs from actual report")
    if not isinstance(catalog, Mapping):
        raise ValueError("existing family catalog required")
    catalog_copy = deepcopy(dict(catalog))
    catalog_digest = sha256(json.dumps(catalog_copy, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    catalog_ref = _reference(catalog_path, catalog_sha256)
    if catalog_digest != catalog_sha256:
        raise ValueError("catalog digest differs from supplied catalog")
    override = draft_options.get("authored_source_override")
    legacy_reference = None
    if legacy_input_bytes is not None:
        if not isinstance(legacy_input_bytes, bytes) or not isinstance(legacy_input_sha256, str) \
                or not _DIGEST.fullmatch(legacy_input_sha256) \
                or sha256(legacy_input_bytes).hexdigest() != legacy_input_sha256:
            raise ValueError("legacy input digest mismatch")
        try:
            legacy_raw = json.loads(legacy_input_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid legacy input") from exc
        legacy = load_legacy(legacy_raw, config_key=draft_options["config_key"],
                             adapter_version="rvbench-v1.3")
        legacy_data = legacy.raw
        if legacy_data.get("parameters") != draft_options.get("selected_values"):
            raise ValueError("selected values differ from pinned legacy input")
        if override is not None and (not isinstance(override, Mapping) or
                                     legacy_data.get("source_files") != override.get("source_files")):
            raise ValueError("authored source override differs from pinned legacy input")
        legacy_reference = {"sha256": legacy_input_sha256, "config_key": legacy.config_key}
    elif override is not None:
        raise ValueError("authored source override requires digest-pinned legacy input")
    report_ref = _reference(report_path, sha256(saved_report_bytes).hexdigest())
    result = build_curated_core_draft(report, catalog=catalog_copy, **draft_options)
    draft = result["draft"]
    candidate = snapshot["successful_candidate"]
    proposed = candidate["source_sets"]
    if legacy_input_bytes is not None:
        if legacy_data.get("files") != proposed["files"] or \
                legacy_data.get("top_module") != candidate["top_module"]:
            raise ValueError("pinned legacy source or top differs from candidate")
    normal = resolve_core_sources(draft, stage="normal")
    simulation = resolve_core_sources(draft, stage="simulation")
    expected_authored = draft["source_sets"]["source_files"]
    if override is None and expected_authored != proposed["source_files"]:
        raise ValueError("authored sources differ from report proposal")
    if normal["rtl_files"] != proposed["files"] or normal["source_files"] != expected_authored:
        raise ValueError("base or authored source roles differ from report")
    if simulation["rtl_files"] != proposed["simulation"]["effective_files"]:
        raise ValueError("simulation order differs from report")
    if normal["include_dirs"] != candidate["include_dirs"]:
        raise ValueError("include directories differ from report")
    selected = draft["design"]["selected_values"]
    projection = project_selected_values(family=draft["design"]["family"],
                                         selected_values=selected, catalog=catalog_copy,
                                         original_top=candidate["top_module"])
    observed = candidate.get("build_context", {}).get("selected_binding")
    if selected and isinstance(observed, dict) and any(observed.get(key) != projection[key]
            for key in ("top_module", "verilog_params", "vhdl_generics", "generator_inputs")):
        raise ValueError("selected binding differs from actual candidate")
    binding_evidence = ("candidate_selected_binding" if selected and isinstance(observed, dict)
                        else "declared_projection_only")
    # A generator command proves its entry point, not all private recipe inputs.
    execution_evidence = {}
    for name in selected:
        execution_evidence[name] = {"status": "unavailable", "evidence_ref": None}
    entry = selected.get("gen_entry_point")
    if entry is not None:
        invocations = [i for i in candidate.get("invocations", [])
                       if i.get("outcome") == "success" and i.get("command") == "sbt"
                       and any(arg == f"runMain vexriscv.demo.{entry}" for arg in i.get("argv", []))]
        if invocations:
            execution_evidence["gen_entry_point"] = {
                "status": "observed_invocation", "evidence_ref": invocations[0]["invocation_id"]}
    load_core(draft, config_key=draft["config_key"])
    return {
        "status": "preflight_only", "publication_allowed": False,
        "deferred_gate": "CFG-02 all-consumer comparison and publication review",
        "core_draft": deepcopy(draft), "attribution": deepcopy(result["attribution"]),
        "catalog_reference": {**catalog_ref, "family": draft["design"]["family"]},
        "report_reference": {**report_ref, "report_id": result["report_id"],
                             "candidate_id": result["candidate_id"]},
        "source_projection": {"normal": normal, "simulation": simulation},
        "selected_projection": projection,
        "selected_binding_evidence": binding_evidence,
        "selected_execution_evidence": execution_evidence,
        "source_proposal": deepcopy(proposed),
        "authored_source_override": deepcopy(override),
        "legacy_input_reference": legacy_reference,
    }


def publish_curated_core(
    plan: Mapping[str, Any], *, effective_job: Any = None,
    receipt: Mapping[str, Any] | None = None, checkout: Path | None = None,
    output_path: Path | None = None, **unsupported: Any,
) -> dict[str, Any]:
    """Write one authored JSON document after exact committed CFG-02 review."""
    from processor_ci_configuration_contracts import EffectiveJob, canonical_digest, load_core

    if unsupported or not isinstance(plan, Mapping) or plan.get("status") != "preflight_only" \
            or plan.get("publication_allowed") is not False:
        raise ValueError("CFG-02 preflight plan required")
    if not isinstance(effective_job, EffectiveJob):
        raise ValueError("CFG-02 approved neutral EffectiveJob required")
    if not isinstance(receipt, Mapping) or checkout is None or output_path is None:
        raise ValueError("CFG-02 committed review receipt and paths required")
    draft = plan["core_draft"]
    core = load_core(draft, config_key=draft["config_key"])
    job = effective_job.raw
    core_digest = canonical_digest(core.raw)
    stage = job.get("stage")
    expected_sources = plan["source_projection"].get(stage)
    if stage not in ("normal", "simulation") or expected_sources is None or \
            job.get("config_key") != draft["config_key"] or \
            job.get("core_digest") != core_digest or \
            job.get("source_revision") != draft["source_revision"] or \
            job.get("rtl_files") != expected_sources["rtl_files"] or \
            job.get("source_files") != expected_sources["source_files"] or \
            job.get("include_dirs") != expected_sources["include_dirs"] or \
            job.get("vhdl_libraries") != expected_sources["vhdl_libraries"] or \
            job.get("top") != plan["selected_projection"]["top_module"] or \
            job.get("design") != plan["selected_projection"]:
        raise ValueError("CFG-02 effective job differs from preflight")
    commit, path, digest = (receipt.get(key) for key in
                            ("review_commit", "review_path", "review_sha256"))
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit) or \
            not isinstance(path, str) or not path or path.startswith("/") or \
            ".." in Path(path).parts or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("CFG-02 invalid review locator")
    if (commit, path, digest) not in _ACCEPTED_CFG02_REVIEWS:
        raise ValueError("CFG-02 review receipt has not been accepted for publication")
    root = Path(checkout)
    def git(*args: str) -> bytes:
        try:
            return subprocess.run(["git", "-C", str(root), *args], check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError("CFG-02 review commit unavailable") from exc
    head = git("rev-parse", "HEAD").decode().strip()
    git("merge-base", "--is-ancestor", commit, head)
    blob = git("show", f"{commit}:{path}")
    try:
        reviewed = json.loads(blob)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("CFG-02 invalid committed review") from exc
    review = receipt.get("review")
    expected_review = {
        "gate": "CFG-02-all-consumer", "review_status": "reviewed",
        "comparison_status": "accepted",
        "evidence_ref": review.get("evidence_ref") if isinstance(review, Mapping) else None,
        "core_digest": core_digest, "report_reference": plan["report_reference"],
        "effective_job_digest": effective_job.digest,
        "source_revision": draft["source_revision"], "stage": stage,
        "consumer": job.get("consumer"),
        "profile": {"frontend": job.get("frontend"), "frontend_version": job.get("frontend_version")},
    }
    if sha256(blob).hexdigest() != digest or reviewed != review or \
            not isinstance(review, Mapping) or dict(review) != expected_review or \
            not isinstance(review.get("evidence_ref"), str) or not review["evidence_ref"] or \
            not isinstance(job.get("consumer"), str) or not job["consumer"] or \
            not isinstance(job.get("frontend"), str) or not job["frontend"]:
        raise ValueError("CFG-02 committed review does not accept exact plan and job")
    output = Path(output_path)
    if output.exists():
        raise FileExistsError(output)
    payload = (json.dumps(core.raw, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{output.name}.",
                                         suffix=".tmp", dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"core_path": str(output), "core_digest": core_digest,
            "catalog_reference": deepcopy(plan["catalog_reference"]),
            "report_reference": deepcopy(plan["report_reference"]),
            "review_reference": {"commit": commit, "path": path, "sha256": digest,
                                 "evidence_ref": review["evidence_ref"]}}


def project_curated_job(
    plan: Mapping[str, Any], *, stage: str, source_root: Path,
    catalog: Mapping[str, Any], defaults: dict[str, Any],
    request: dict[str, Any], consumer: str,
) -> Any:
    """Resolve detached preflight inputs with the approved neutral job API.

    The returned job is comparison evidence, never publication authority.
    Tool-specific final argv must still be captured by its consumer.
    """
    from processor_ci_configuration_contracts import load_core, resolve_job

    if plan.get("status") != "preflight_only" or plan.get("publication_allowed") is not False:
        raise ValueError("reviewed non-writing preflight required")
    draft = plan["core_draft"]
    core = load_core(draft, config_key=draft["config_key"])
    job = resolve_job(
        core, stage=stage, source_revision=draft["source_revision"],
        source_root=source_root, catalog=catalog, defaults=defaults,
        request=request, consumer=consumer,
    )
    expected = plan["source_projection"].get(stage)
    if expected is not None:
        actual = job.raw
        if actual["rtl_files"] != expected["rtl_files"] or actual.get("source_files") != expected["source_files"]:
            raise ValueError("neutral effective job differs from preflight sources")
    return job


# DIS-04 is a separate, ibex-only publication authority. Main populates this
# with the exact reviewed commit/path/blob tuple after accepting the receipt.
_ACCEPTED_DIS04_IBEX_REVIEWS: frozenset[tuple[str, str, str]] = frozenset({
    (
        "d87168d071357873c6e0b795ae1ef7698837c56f",
        "docs/evidence/cfg02-ibex/dis04-scoped-review.json",
        "228f615fb52cae309dded346f6876e6a391e99cdbb4031161546d71c0b756f8b",
    ),
})
_DIS04_LEGACY_SHA256 = "4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216"
_DIS04_REVISION = "19592a1fc7ba7e85427906cd4d86b8356b91a45d"
_DIS04_CORE_DIGEST = "da18666d3cb91be81a1d2502913d2b80470db0202eaf98adf0ec9eab0bf9099a"
_DIS04_JOB_DIGEST = "d6c1b6ba362c6d03f1339c2fc06dbec2c1d188a698f3b58ecb27ac060b7e633f"
_DIS04_REPORT = {"path": "docs/evidence/cfg02-ibex/profile-report.json",
                 "sha256": "2faf4aea573c0323f005c4fe094cad9bc9d1a4e8c0a0ba965245e917f0f824a4"}
_DIS04_COMPARISON = {"path": "docs/evidence/cfg02-ibex/profile-comparison.json",
                     "sha256": "2a224a1841482a22a1906b82159e142142f4105a0619a910f7fb288469131cce"}
_DIS04_UNAVAILABLE = {
    "Wrapper": "not_switched_frozen_main_job_unavailable",
    "Inspector": "not_switched_frontend_outcome_unavailable",
    "NTV": "not_switched_prepared_bundle_unavailable",
    "Perf": "not_switched_synthesis_outcome_unavailable",
    "other_rvbench_jobs": "not_switched",
}


def publish_scoped_ibex_core(
    plan: Mapping[str, Any], *, effective_job: Any, receipt: Mapping[str, Any],
    checkout: Path, output_path: Path,
) -> dict[str, Any]:
    """Publish only the reviewed DIS-04 RV-Bench RTL-validation lint profile."""
    from processor_ci_configuration_contracts import (
        EffectiveJob, canonical_digest, load_core, resolve_core_sources,
    )

    if not isinstance(plan, Mapping) or plan.get("status") != "preflight_only" or \
            plan.get("publication_allowed") is not False or not isinstance(effective_job, EffectiveJob) or \
            not isinstance(receipt, Mapping):
        raise ValueError("DIS-04 exact preflight, neutral job and scoped receipt required")
    draft = plan["core_draft"]
    core = load_core(draft, config_key="ibex")
    job = effective_job.raw
    sources = plan["source_projection"]["simulation"]
    report = plan.get("report_reference")
    legacy = plan.get("legacy_input_reference")
    if draft.get("config_key") != "ibex" or draft.get("source_revision") != _DIS04_REVISION or \
            legacy != {"sha256": _DIS04_LEGACY_SHA256, "config_key": "ibex"} or \
            not isinstance(report, Mapping) or \
            any(report.get(k) != v for k, v in _DIS04_REPORT.items()) or \
            job.get("stage") != "simulation" or job.get("consumer") != "rvbench" or \
            job.get("frontend") != "verilator" or job.get("frontend_version") != "5.054" or \
            job.get("config_key") != "ibex" or job.get("source_revision") != _DIS04_REVISION or \
            job.get("core_digest") != _DIS04_CORE_DIGEST or \
            canonical_digest(core.raw) != _DIS04_CORE_DIGEST or effective_job.digest != _DIS04_JOB_DIGEST or \
            any(job.get(k) != sources[k] for k in
                ("rtl_files", "source_files", "include_dirs", "vhdl_libraries")) or \
            job.get("top") != plan["selected_projection"]["top_module"] or \
            job.get("design") != plan["selected_projection"] or \
            resolve_core_sources(core.raw, stage="simulation") != sources or \
            len(sources["rtl_files"]) != 8:
        raise ValueError("DIS-04 plan or job is outside reviewed ibex lint profile")
    root = Path(checkout).resolve()
    output = Path(output_path)
    if output.resolve() != (root / "published/core-config/v1/ibex.json"):
        raise ValueError("DIS-04 output must be core-config/v1/ibex.json")
    for reference in (_DIS04_REPORT, _DIS04_COMPARISON):
        try:
            evidence = (root / reference["path"]).read_bytes()
        except OSError as exc:
            raise ValueError("DIS-04 pinned evidence unavailable") from exc
        if sha256(evidence).hexdigest() != reference["sha256"]:
            raise ValueError("DIS-04 pinned evidence digest mismatch")
    comparison = json.loads((root / _DIS04_COMPARISON["path"]).read_bytes())
    if comparison.get("config_sha256") != _DIS04_LEGACY_SHA256 or \
            comparison.get("source_revision") != _DIS04_REVISION or \
            comparison.get("source_stage") != "simulation" or \
            "5.054" not in comparison.get("verilator_version", "") or \
            not all(comparison.get("comparison", {}).get(field) is True for field in
                    ("source_order_equal", "argv_equal", "cwd_equal", "outcome_equal")):
        raise ValueError("DIS-04 pinned lint comparison is not accepted")
    commit, path, digest = (receipt.get(k) for k in ("review_commit", "review_path", "review_sha256"))
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit) or \
            not isinstance(path, str) or not path or path.startswith("/") or ".." in Path(path).parts or \
            not isinstance(digest, str) or not _DIGEST.fullmatch(digest) or \
            (commit, path, digest) not in _ACCEPTED_DIS04_IBEX_REVIEWS:
        raise ValueError("DIS-04 review receipt has not been accepted for publication")
    try:
        subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", commit, "HEAD"],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        blob = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"],
                              check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
        reviewed = json.loads(blob)
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("DIS-04 committed review unavailable") from exc
    review = receipt.get("review")
    expected = {
        "gate": "DIS-04-ibex-scoped", "scope": "rv_bench_rtl_validation",
        "review_status": "reviewed", "comparison_status": "accepted",
        "unavailable_consumers": _DIS04_UNAVAILABLE,
        "legacy_input_reference": legacy, "comparison_reference": _DIS04_COMPARISON,
        "core_digest": canonical_digest(core.raw), "report_reference": dict(report),
        "effective_job_digest": effective_job.digest, "source_revision": _DIS04_REVISION,
        "stage": "simulation", "consumer": "rvbench",
        "profile": {"frontend": "verilator", "frontend_version": "5.054"},
    }
    if sha256(blob).hexdigest() != digest or reviewed != review or review != expected:
        raise ValueError("DIS-04 committed review does not accept exact plan and job")
    if output.exists():
        raise FileExistsError(output)
    payload = (json.dumps(core.raw, ensure_ascii=False, indent=2) + "\n").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=f".{output.name}.",
                                         suffix=".tmp", dir=output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {"core_path": str(output), "core_digest": expected["core_digest"],
            "catalog_reference": deepcopy(plan["catalog_reference"]),
            "report_reference": deepcopy(report),
            "review_reference": {"commit": commit, "path": path, "sha256": digest,
                                 "comparison_reference": deepcopy(_DIS04_COMPARISON)}}
