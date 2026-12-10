"""Pure, provisional reference from a saved Discover report to Wrapper.

The reference contains selected build inputs and their report identity. It
does not describe validated ISA, bus protocol, or memory topology.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


HANDOFF_VERSION = "1.0"


def _state(document: Mapping[str, Any], field: str) -> dict[str, Any]:
    if field not in document:
        return {"state": "omitted"}
    value = document[field]
    return {"state": "null" if value is None else "present", "value": value}


def _encode(value: Any, *, sorted_keys: bool) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=sorted_keys,
                      separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class HandoffReference:
    """An immutable JSON snapshot; ``to_dict`` returns a detached copy."""

    _payload_json: str
    digest: str

    def to_dict(self) -> dict[str, Any]:
        value = json.loads(self._payload_json)
        value["digest"] = self.digest
        return value


def verify_handoff_reference(value: Mapping[str, Any]) -> bool:
    """Verify an untrusted, serialized reference without mutating it."""
    if value.get("handoff_version") != HANDOFF_VERSION or not isinstance(value.get("digest"), str):
        return False
    payload = {key: item for key, item in value.items() if key != "digest"}
    try:
        expected = hashlib.sha256(_encode(payload, sorted_keys=True).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(expected, value["digest"])


def build_handoff_reference(report: Mapping[str, Any]) -> HandoffReference:
    """Snapshot only explicit saved-report facts and one validated selection."""
    if not isinstance(report, Mapping):
        raise TypeError("a saved DiscoveryReport mapping is required")

    selected = report.get("successful_candidate")
    candidates = report.get("candidates")
    selected_ok = (
        report.get("final_status") == "success"
        and isinstance(selected, Mapping)
        and selected.get("status") == "compilation_success"
        and isinstance(selected.get("candidate_id"), str) and bool(selected["candidate_id"])
        and isinstance(selected.get("top_module"), str) and bool(selected["top_module"])
        and isinstance(selected.get("files"), list) and bool(selected["files"])
        and all(isinstance(path, str) for path in selected["files"])
        and isinstance(candidates, list)
        and any(isinstance(candidate, Mapping)
                and candidate.get("candidate_id") == selected["candidate_id"]
                and candidate.get("status") == "compilation_success"
                for candidate in candidates)
        and isinstance(report.get("report_id"), str) and bool(report["report_id"])
    )
    status = ("available" if selected_ok else
              "blocked" if report.get("final_status") == "blocked" else "unavailable")
    records = report.get("provenance_records")
    records = records if isinstance(records, list) else []
    split_refs = [record.get("evidence_reference") for record in records
                  if isinstance(record, Mapping)
                  and record.get("property") == "split_instruction_data"
                  and record.get("status") in ("declared", "conflicting")
                  and isinstance(record.get("evidence_reference"), str)
                  and bool(record["evidence_reference"])]
    two_memory = next((record for record in records if isinstance(record, Mapping)
                       and record.get("property") == "two_memory"), None)
    ambiguity = ({"kind": "bootstrap_two_memory_vs_split_ports", "evidence_refs": split_refs}
                 if split_refs and two_memory is not None
                 and two_memory.get("origin") == "bootstrap_assumption"
                 and two_memory.get("value") is False else None)

    selected_inputs = None
    if selected_ok:
        parameters = selected.get("parameters", {})
        if not isinstance(parameters, Mapping):
            raise ValueError("selected parameters must be a mapping")
        selected_inputs = {
            "candidate_id": selected["candidate_id"],
            "top_module": selected["top_module"],
            "top_file": _state(selected, "top_file"),
            "effective_files": list(selected["files"]),
            "include_dirs": list(selected.get("include_dirs") or []),
            "extra_flags": list(selected.get("extra_flags") or []),
            # Binding order can affect argv; represent it as an ordered list.
            "parameters": [{"name": name, "value": value}
                           for name, value in parameters.items()],
        }

    payload = {
        "handoff_version": HANDOFF_VERSION,
        "status": status,
        "report_id": _state(report, "report_id"),
        "selected_candidate": selected_inputs,
        "source_revision": _state(report, "source_revision"),
        "source_dirty": _state(report, "source_dirty"),
        "property_records": _state(report, "provenance_records"),
        # A null connection candidate is carried only when explicitly present.
        "connection_candidates": _state(report, "connection_candidates"),
        "ambiguity": ambiguity,
    }
    if isinstance(report.get("interface_clues"), Mapping):
        clue_digest = hashlib.sha256(
            _encode(report["interface_clues"], sorted_keys=True).encode("utf-8")
        ).hexdigest()
        payload["interface_clue_ref"] = {
            "report_id": report.get("report_id"),
            "json_pointer": "/interface_clues",
            "candidate_id": report["interface_clues"].get("candidate_id"),
            "sha256": clue_digest,
        }
    digest = hashlib.sha256(_encode(payload, sorted_keys=True).encode("utf-8")).hexdigest()
    return HandoffReference(_encode(payload, sorted_keys=False), digest)
