"""Pure, detached DIS-D authored core draft; publication remains a separate gate.

The neutral CFG-01 package must be importable (for example with its ``src``
 directory on PYTHONPATH). No fallback validator or private schema is used.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .api import DiscoveryReport

_MISSING = object()
_KINDS = {"generator", "environment", "submodule", "reviewed_patch"}
_REQUIRED_METADATA = {"config_key", "name", "folder", "repository"}
_OPTIONAL_METADATA = {"description", "license", "notes"}
_ALL_METADATA = _REQUIRED_METADATA | _OPTIONAL_METADATA


def _validate_metadata_attribution(
    draft: dict[str, Any], attribution: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and return a detached copy of *attribution* for the draft.

    Every identity/metadata field present in the draft must have an
    attribution entry; every attribution entry must correspond to a known
    metadata field.  Required fields are checked explicitly so that an
    empty dict is always rejected.  Each attribution entry must contain
    ``source``, ``evidence`` and ``value`` as non-empty strings (except
    ``value`` which must match the draft field).  Unknown field names or
    mismatched values raise ``ValueError``.
    """
    if not isinstance(attribution, Mapping):
        raise ValueError("attribution must be a mapping")
    for field in _REQUIRED_METADATA:
        if field not in attribution:
            raise ValueError(f"missing attribution for required field: {field}")
    # Attribution keys must only contain known metadata field names.
    for field in attribution:
        if field not in _ALL_METADATA:
            raise ValueError(f"unknown attribution field: {field}")
        if field not in draft:
            raise ValueError(f"attribution for omitted draft field: {field}")
    # Every draft metadata field must have attribution.
    for field in _ALL_METADATA:
        if field in draft and field not in attribution:
            raise ValueError(f"missing attribution for draft field: {field}")
    for field, entry in attribution.items():
        if not isinstance(entry, Mapping):
            raise ValueError(f"attribution entry for {field} must be a mapping")
        if "source" not in entry or "evidence" not in entry or "value" not in entry:
            raise ValueError(
                f"attribution entry for {field} must have source, evidence, value"
            )
        if not isinstance(entry["source"], str) or not entry["source"]:
            raise ValueError(f"attribution source for {field} must be a non-empty string")
        if not isinstance(entry["evidence"], str) or not entry["evidence"]:
            raise ValueError(f"attribution evidence for {field} must be a non-empty string")
        if not _values_match(entry["value"], draft[field]):
            raise ValueError(
                f"attribution value for {field} does not match draft value"
            )
    return deepcopy(dict(attribution))


def _values_match(a: Any, b: Any) -> bool:
    """Deep equality for attribution value vs draft field value."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if set(a) != set(b):
            return False
        return all(_values_match(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(_values_match(x, y) for x, y in zip(a, b))
    return a == b


def build_curated_core_draft(
    report: DiscoveryReport, *, config_key: str, name: str, folder: str,
    repository: str, family: str, catalog: Mapping[str, Any],
    selected_values: Mapping[str, Any], description: Any = _MISSING,
    license: Any = _MISSING, notes: Any = _MISSING,
    preparation_records: tuple[Mapping[str, Any], ...] = (),
    attribution: Mapping[str, Any] | None = None,
    authored_source_override: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``{'draft': ..., 'report_id': ..., 'candidate_id': ..., 'attribution': ...}``.

    Preparation records have ``kind``, ``value``, ``reason``, ``evidence_ref``
    and ``review_target``; records for executed preparations also carry their
    actual ``invocation_id``. Their value is the reviewed neutral payload.

    Attribution maps each draft identity/metadata field name to a mapping with
    ``source``, ``evidence`` and ``value``.  Required fields (config_key, name,
    folder, repository) must always have attribution entries.  Optional fields
    (description, license, notes) only need attribution when present in the
    draft.  Unknown field names, mismatched values, or missing attribution for
    a required field raise ``ValueError`` before any draft is returned.
    """
    try:
        from processor_ci_configuration_contracts import (
            load_core, project_selected_values, resolve_core_sources,
        )
    except ImportError as exc:
        raise RuntimeError("neutral processor_ci_configuration_contracts dependency required") from exc

    if not isinstance(report, DiscoveryReport):
        raise ValueError("actual DiscoveryReport required")
    snapshot = deepcopy(report).to_dict()  # to_dict assigns invocation identifiers
    candidate = snapshot.get("successful_candidate")
    if snapshot["final_status"] != "success" or not candidate or candidate.get("status") != "compilation_success":
        raise ValueError("final successful candidate required")
    matches = [c for c in snapshot["candidates"] if c["candidate_id"] == candidate["candidate_id"]
               and c["status"] == "compilation_success"]
    if len(matches) != 1 or matches[0] != candidate:
        raise ValueError("successful candidate must match one report candidate")
    if config_key != snapshot["repo_name"] or repository != snapshot["repository_url"]:
        raise ValueError("reviewed config key and repository must match report")
    revision = report.provenance.get("repository_revision")
    if not isinstance(revision, str) or not revision or revision == "unavailable":
        raise ValueError("actual source revision required")
    proposed = candidate.get("source_sets")
    if not isinstance(proposed, dict) or proposed.get("status") != "proposed" or proposed.get("errors"):
        raise ValueError("proposed valid candidate source set required")
    if not isinstance(proposed.get("files"), list) or not isinstance(proposed.get("source_files"), list):
        raise ValueError("ordered base and authored source lists required")
    if not isinstance(proposed.get("simulation"), dict) or not isinstance(
            proposed["simulation"].get("effective_files"), list):
        raise ValueError("effective simulation selection required")
    if not isinstance(candidate.get("top_module"), str) or not candidate["top_module"]:
        raise ValueError("validated top required")
    if not isinstance(selected_values, dict):
        raise ValueError("selected values must be a mapping")
    projection = project_selected_values(
        family=family, selected_values=selected_values,
        catalog=dict(catalog), original_top=candidate["top_module"],
    )
    if projection["top_module"] != candidate["top_module"]:
        raise ValueError("selected top differs from validated candidate")

    authored_sources = proposed["source_files"]
    if authored_source_override is not None:
        if set(authored_source_override) != {"source_files", "reason", "evidence_ref", "review_target"}:
            raise ValueError("reviewed authored source override fields required")
        if any(not isinstance(authored_source_override[key], str) or not authored_source_override[key]
               for key in ("reason", "evidence_ref", "review_target")):
            raise ValueError("reviewed authored source attribution required")
        authored_sources = authored_source_override["source_files"]
        if not isinstance(authored_sources, list) or not all(isinstance(p, str) and p for p in authored_sources):
            raise ValueError("ordered authored source override required")
        if report.output_json is None or authored_sources != report.output_json.get("source_files"):
            raise ValueError("authored source override differs from saved output")
        if authored_sources == proposed["source_files"]:
            raise ValueError("redundant authored source override")
    source_sets: dict[str, Any] = {
        "files": deepcopy(proposed["files"]),
        "source_files": deepcopy(authored_sources),
        "include_dirs": deepcopy(candidate["include_dirs"]),
    }
    vhdl = proposed.get("vhdl", {})
    if vhdl.get("default_library") is not None or vhdl.get("library_overrides"):
        source_sets["vhdl"] = {}
        if vhdl.get("default_library") is not None:
            source_sets["vhdl"]["default_library"] = vhdl["default_library"]
        if vhdl.get("library_overrides"):
            source_sets["vhdl"]["library_overrides"] = deepcopy(vhdl["library_overrides"])
    simulation = proposed.get("simulation", {})
    stage = {key: deepcopy(simulation[key]) for key in ("include", "exclude", "ordered_override")
             if key in simulation}
    if stage:
        source_sets["stages"] = {"simulation": stage}

    draft: dict[str, Any] = {
        "kind": "core-config", "schema_version": "1.0.0",
        "config_key": config_key, "name": name, "folder": folder,
        "repository": repository, "source_revision": revision,
        "source_sets": source_sets,
        "elaboration": {"top": candidate["top_module"]},
        "design": {"family": family, "selected_values": deepcopy(selected_values)},
    }
    for key, value in (("description", description), ("license", license), ("notes", notes)):
        if value is not _MISSING:
            draft[key] = deepcopy(value)

    if attribution is None:
        attribution = {}
    validated_attribution = _validate_metadata_attribution(draft, attribution)

    expected = {item["invocation_id"] for item in snapshot["preparation_invocations"]}
    covered: set[str] = set()
    preparation: dict[str, Any] = {}
    for record in preparation_records:
        if not isinstance(record, Mapping) or set(record) - {
            "kind", "value", "reason", "evidence_ref", "review_target", "invocation_id"
        }:
            raise ValueError("unknown preparation record fields")
        kind = record.get("kind")
        if kind not in _KINDS or not isinstance(record.get("value"), dict):
            raise ValueError("unknown preparation kind or payload")
        if any(not isinstance(record.get(key), str) or not record[key]
               for key in ("reason", "evidence_ref", "review_target")):
            raise ValueError("explicit preparation review required")
        invocation_id = record.get("invocation_id")
        if invocation_id is not None:
            if invocation_id not in expected or invocation_id in covered:
                raise ValueError("unmatched preparation invocation")
            covered.add(invocation_id)
        value = deepcopy(record["value"])
        value.update({key: record[key] for key in ("reason", "evidence_ref", "review_target")})
        if invocation_id is not None:
            value["invocation_id"] = invocation_id
        destination = {"submodule": "submodules", "reviewed_patch": "reviewed_patches"}.get(kind, kind)
        if destination in ("generator", "environment"):
            if destination in preparation:
                raise ValueError("duplicate preparation singleton")
            preparation[destination] = value
        else:
            preparation.setdefault(destination, []).append(value)
    if covered != expected:
        raise ValueError("unreviewed report preparation invocation")
    if preparation:
        draft["preparation"] = preparation
    load_core(draft, config_key=config_key)
    if resolve_core_sources(draft, stage="normal")["rtl_files"] != proposed["files"]:
        raise ValueError("neutral base source resolution differs from candidate")
    resolved = resolve_core_sources(draft, stage="simulation")
    if resolved["rtl_files"] != simulation["effective_files"]:
        raise ValueError("neutral simulation resolution differs from candidate")
    # An absent VHDL library in a report is unknown evidence. The neutral
    # resolver's default `work` must not silently turn it into a reviewed job.
    language_evidence = {item["path"]: item for item in proposed.get("file_languages", [])
                         if isinstance(item, dict) and isinstance(item.get("path"), str)}
    for path in proposed["files"]:
        if path.lower().endswith((".vhd", ".vhdl")):
            item = language_evidence.get(path, {})
            library = item.get("library")
            if item.get("language") != "vhdl" or not library or \
                    resolved["vhdl_libraries"].get(path) != library:
                raise ValueError("unreviewed or mismatched VHDL library")
    return {"draft": draft, "report_id": snapshot["report_id"],
            "candidate_id": candidate["candidate_id"],
            "attribution": validated_attribution}
