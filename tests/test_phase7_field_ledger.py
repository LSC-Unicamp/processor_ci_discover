"""Static integrity checks for the frozen 247-row Phase 7F disposition ledger."""

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs/phase7-field-ledger.json"
EXPECTED = {
    "parameter": (179, "60553b447290f837fea00bc9e02d866a0b0137289b801f448faeda976f21e66e"),
    "nonparameter": (68, "7b61fd4d4ad7717721397ade40a8046f7bc269d32d0d72dde4f2587ab5327918"),
}
STATUSES = {"emitted", "observed_report", "proposed", "explicit_required",
            "unsupported", "unknown", "not_applicable"}


def test_exact_source_bytes_and_one_entry_per_original_row():
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert ledger["denominator"] == {"parameter": 179, "nonparameter": 68, "total": 247}
    assert len(ledger["entries"]) == 247
    assert len(ledger["source_inventories"]) == 2
    ids = set()
    for source in ledger["source_inventories"]:
        kind = source["kind"]
        count, digest = EXPECTED[kind]
        path = Path(source["path"])
        assert source["data_rows"] == count
        assert source["sha256"] == digest
        original = None
        if path.is_file():
            # The approved audit CSVs live in the coordinating workspace.
            # A standalone Discover checkout can still check every embedded
            # row and the pinned digest without requiring that external tree.
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            with path.open(newline="", encoding="utf-8-sig") as stream:
                original = list(csv.DictReader(stream))
            assert len(original) == count
        entries = [entry for entry in ledger["entries"] if entry["source_kind"] == kind]
        assert len(entries) == count
        for index, entry in enumerate(entries, 1):
            assert entry["id"] == f"{kind}:{index:03d}"
            assert entry["data_row"] == index
            assert entry["csv_line"] == index + 1
            assert isinstance(entry["input"], dict) and entry["input"]
            if original is not None:
                assert entry["input"] == original[index - 1]
            assert entry["id"] not in ids
            ids.add(entry["id"])
    assert len(ids) == 247


def test_dispositions_are_single_evidenced_and_accounted_for():
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    counts = Counter()
    for entry in ledger["entries"]:
        assert entry["status"] in STATUSES
        assert len(entry["disposition_evidence"]) >= 2
        assert all(isinstance(ref, str) and ref.strip() for ref in entry["disposition_evidence"])
        assert entry["disposition_evidence"][0].endswith(f":{entry['csv_line']}")
        if entry["status"] == "emitted":
            assert entry["non_emission_reason"] is None
            assert entry["neutral_path"]
        else:
            assert isinstance(entry["non_emission_reason"], str)
            assert entry["non_emission_reason"].strip()
        counts[entry["status"]] += 1
    assert dict(counts) == ledger["status_counts"]
    assert sum(counts.values()) == 247


def test_catalog_defaults_never_become_selected_values():
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    parameters = [entry for entry in ledger["entries"] if entry["source_kind"] == "parameter"]
    assert len(parameters) == 179
    assert sum(e["input"]["binding_kind"] == "unbound" for e in parameters) == 48
    assert sum(e["input"]["binding_kind"] == "private_recipe" for e in parameters) == 40
    assert sum(e["input"]["default_status"] == "unknown_null" for e in parameters) == 4
    for entry in parameters:
        source = entry["input"]
        assert source["discover_default_promotion"] == "not_automatic"
        assert source["discover_source_autodetection"] == "not_implemented_for_this_catalog_row"
        assert entry["status"] not in {"emitted", "observed_report"}
        assert "selected_value" not in entry
        if source["binding_kind"] == "unbound":
            assert entry["status"] == "unsupported"
        if source["default_status"] == "unknown_null":
            assert source["catalog_default_json"] == "null"
            assert entry["status"] == "unknown"


def test_later_stage_targets_are_only_proposals():
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    rows = {entry["id"]: entry for entry in ledger["entries"]}
    for index in (65, 66, 67, 68):
        assert rows[f"nonparameter:{index:03d}"]["status"] == "proposed"
    for index in (2, 3, 4, 22, 23, 24, 25, 55, 56):
        assert rows[f"nonparameter:{index:03d}"]["status"] == "proposed"
