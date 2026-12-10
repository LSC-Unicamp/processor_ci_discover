"""Host-owned checks for MCP tool and parameter proposals.

The proposal supplies a requested action, never a catalog, source closure, or
tool observation. Those inputs are rebuilt from the pinned failed report and
the selected clean checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace


def run_tool_requirement(parent: dict, proposal, root: Path) -> dict:
    from processor_discover.repair.tool_assessment import assess_tool_compatibility, invocation_digest

    action = proposal.raw["action"]
    tool, version, evidence_ref = action["tool"].lower(), action["version"], action["evidence_ref"]
    candidate = next(c for c in parent["candidates"] if c.get("candidate_id") == proposal.candidate_id)
    sources = parent["provenance"]["source_digests"]
    source_hashes = {evidence_ref: sources[evidence_ref]} if evidence_ref in sources else {}
    failed = [i for i in candidate.get("invocations", [])
              if isinstance(i, dict) and i.get("outcome") in {"failure", "blocked", "timeout"}]
    if len(failed) > 64:
        raise ValueError("too many failed invocations for bounded tool assessment")
    if not source_hashes and evidence_ref not in {i.get("invocation_id") for i in failed}:
        raise ValueError("tool evidence reference is not pinned to the selected candidate")
    # Source-only evidence still sees the failed command, but no unrelated
    # candidate or agent-supplied diagnostic is admitted.
    assessment = assess_tool_compatibility(
        str(root), source_hashes, failed,
        {i["invocation_id"]: invocation_digest(i) for i in failed},
        report_invocation_id=evidence_ref if not source_hashes else None,
    )
    rows = [r for r in assessment.compatibility.rows if r.tool_name == tool]
    cited_rows = [r for r in rows if r.source_path == evidence_ref
                  or r.invocation_id == evidence_ref]
    if not cited_rows:
        return {"status": "blocked", "reason": "requested tool has no pinned requirement evidence",
                "tool": tool, "requested_version": version}
    known = {r.version_constraint for r in rows if r.version_constraint is not None}
    cited_known = {r.version_constraint for r in cited_rows if r.version_constraint is not None}
    if version is not None and version not in cited_known:
        return {"status": "blocked", "reason": "requested version is not proved by pinned evidence",
                "tool": tool, "requested_version": version,
                "evidenced_versions": sorted(cited_known)}
    dispositions = {r.disposition for r in rows}
    status = ("matched" if dispositions == {"matched"} else
              "unknown" if dispositions <= {"matched", "probe_unknown", "version_unknown"} else
              "blocked")
    probe = next((p for p in assessment.probes.results if p.tool_name == tool), None)
    return {"status": status, "tool": tool, "requested_version": version,
            "evidenced_versions": sorted(known), "evidence_ref": evidence_ref,
            "rows": [r.to_dict() for r in rows],
            "host_probe": probe.to_dict() if probe else None,
            "config_path": None,
            "reason": "tool assessment only; no installation or repaired config"}


def run_parameter_selection(parent: dict, proposal, root: Path,
                            output_root: Path, state: Path) -> dict:
    from processor_discover.search.hdl_search import _source_domains, run_local_hdl_search
    from processor_discover.repair.parameter_advice import parameter_advice

    candidate = next(c for c in parent["candidates"] if c.get("candidate_id") == proposal.candidate_id)
    top, top_file = candidate.get("top_module"), candidate.get("top_file")
    pins = parent["provenance"]["source_digests"]
    if not isinstance(top, str) or not top or not isinstance(top_file, str) or top_file not in pins:
        raise ValueError("selected candidate needs a pinned top and top source")
    if not top_file.endswith((".v", ".sv", ".vhd", ".vhdl")):
        raise ValueError("selected top source is not supported HDL")
    source = root / top_file
    if (source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(root)
            or hashlib.sha256(source.read_bytes()).hexdigest() != pins[top_file]):
        raise ValueError("selected top source differs from its parent pin")
    parameters = proposal.raw["action"]["parameters"]
    if len(parameters) > 32:
        raise ValueError("MCP selection exceeds bounded parameter count")
    for item in parameters.values():
        origin = item["provenance"]
        if origin != {"kind": "source", "ref": top_file}:
            raise ValueError("parameter selection requires the pinned top-source declaration")
    family = parent.get("repo_name")
    url = parent.get("repository_url")
    if not isinstance(family, str) or not family or not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("parent lacks a usable core identity")
    request_view = SimpleNamespace(top_file=top_file, top_module=top, family=family,
                                   parameter_names=tuple(parameters))
    resolved_file, domains = _source_domains(root, request_view, 1)
    if resolved_file != top_file or len(domains) != len(parameters):
        raise ValueError("selected parameter declarations are unavailable")
    catalog = {"parameters": [
        {"name": d.name, "type": "int" if d.value_type == "range" else d.value_type,
         "application": dict(d.binding)}
        for d in domains if d.binding is not None]}
    if len(catalog["parameters"]) != len(parameters):
        raise ValueError("parameter has no supported top binding")
    values = {name: entry["value"] for name, entry in parameters.items()}
    advice = parameter_advice(domains, family, catalog, top,
                              explicit_selected_values=values,
                              expected_source_revision=parent["source_revision"])
    if advice.status != "proposed":
        return {"status": "blocked", "reason": advice.reason,
                "selected_values": values, "config_path": None}
    request = {"schema_version": "1.0", "search": {
        "family": family, "catalog": catalog, "top_module": top,
        "top_file": top_file, "parameter_names": list(parameters),
        "seed": {"kind": "explicit", "selected_values": values}}}
    args = argparse.Namespace(max_variants=1, run_timeout=60.0, local_repo=str(root),
                              config_path=str(output_root), processor_url=url,
                              max_candidates=4, plot_graph=False, core_name=family,
                              define_mode="strict", define=[])
    _, result = run_local_hdl_search(args, request)
    attempts, variants = result.get("attempts", []), result.get("variants", [])
    if len(attempts) != 1 or len(variants) != 1:
        return {"status": "blocked", "reason": "no single executed parameter attempt",
                "selected_values": values, "config_path": None}
    attempt, variant = attempts[0], variants[0]
    path = variant.get("report_path")
    if not isinstance(path, str) or not Path(path).is_file():
        return {"status": "blocked", "reason": "parameter attempt has no saved report",
                "selected_values": values, "config_path": None}
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    checked = parameter_advice(domains, family, catalog, top,
                               explicit_selected_values=values,
                               expected_source_revision=parent["source_revision"],
                               saved_report={parent["source_revision"]: report})
    status = checked.status
    config_path = variant.get("config_path") if status == "validated" else None
    if status == "validated" and (not isinstance(config_path, str) or not Path(config_path).is_file()):
        raise ValueError("validated attempt lacks a saved neutral config")
    # Keep the report and usable config with the private proposal state. The
    # caller may remove its disposable execution scratch after validation.
    def retain(source: Path, suffix: str) -> tuple[str, str]:
        data = source.read_bytes()
        if len(data) > 4 * 1024 * 1024:
            raise ValueError("parameter artifact exceeds saved evidence limit")
        target = state / (proposal.proposal_digest + suffix)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        return str(target), hashlib.sha256(data).hexdigest()

    retained_config = retain(Path(config_path), "-parameter-config.json") if config_path else None
    retained_report = retain(Path(path), "-parameter-report.json")
    return {"status": status, "reason": checked.reason,
            "selected_values": values, "report_id": checked.report_id,
            "invocation_ids": list(checked.invocation_ids),
            "report_path": retained_report[0],
            "report_sha256": retained_report[1],
            "config_path": retained_config[0] if retained_config else None,
            "config_sha256": retained_config[1] if retained_config else None}
