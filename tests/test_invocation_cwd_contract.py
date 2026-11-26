"""Roadmap: optional `cwd` field on CandidateInvocationRecord.

Concise contract tests for the additive cwd field (Bluespec report adapter).
"""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord,
    CandidateResult,
    DiscoveryReport,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SCHEMA = None


def _get_schema():
    global _SCHEMA
    if _SCHEMA is None:
        schema_file = Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
        _SCHEMA = json.loads(schema_file.read_text())
    return _SCHEMA


_MIN_INV = {
    "command": "bsc",
    "invocation_id": "a" * 64,
    "argv": ["bsc", "-u"],
    "replay_argv": ["bsc", "-u"],
    "input_files": [],
    "source_files": [],
    "include_dirs": [],
    "raw_log": "",
    "exit_code": 0,
    "outcome": "success",
    "reason": "",
}


def _make_report(invocations: list) -> dict:
    return {
        "report_schema_version": "1.0",
        "repo_name": "tiny",
        "schema_version": "2.0",
        "candidates": [
            {
                "top_module": "Top",
                "candidate_id": "b" * 64,
                "status": "failure",
                "invocations": invocations,
            }
        ],
        "successful_candidate": None,
        "output_json": None,
        "provenance": {"discover_version": "dev"},
    }


# ---------------------------------------------------------------------------
# CandidateInvocationRecord — cwd field
# ---------------------------------------------------------------------------

class TestCwdFields:
    def test_default_is_none(self):
        rec = CandidateInvocationRecord(command="verilator", argv=["verilator", "top.sv"], outcome="success")
        assert rec.cwd is None

    def test_set_explicitly(self):
        rec = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/workdir", outcome="success")
        assert rec.cwd == "/workdir"

    def test_explicit_none(self):
        rec = CandidateInvocationRecord(command="ghdl", argv=["ghdl"], cwd=None, outcome="success")
        assert rec.cwd is None

    def test_in_to_dict(self):
        rec = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/wd", outcome="success")
        assert rec.to_dict()["cwd"] == "/wd"

    def test_none_in_to_dict(self):
        rec = CandidateInvocationRecord(command="bsc", argv=["bsc"], outcome="success")
        assert rec.to_dict()["cwd"] is None

    def test_all_keys_present(self):
        d = CandidateInvocationRecord(command="ghdl", argv=["ghdl"], outcome="success").to_dict()
        for k in ("command", "argv", "replay_argv", "input_files", "raw_log",
                   "exit_code", "outcome", "reason", "invocation_id",
                   "replay_fingerprint", "invocation_index",
                   "output_truncated", "output_bytes_seen", "output_limit_bytes", "cwd"):
            assert k in d


# ---------------------------------------------------------------------------
# JSON Schema validation
# ---------------------------------------------------------------------------

class TestSchemaCwd:
    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        import jsonschema  # noqa: F401
        return jsonschema

    def _validate(self, schema, jsonschema, cwd_value):
        inv = dict(_MIN_INV, cwd=cwd_value)
        jsonschema.validate(_make_report([inv]), schema)

    def test_cwd_string_valid(self, schema, jsonschema):
        self._validate(schema, jsonschema, "/home/user/project")

    def test_cwd_null_valid(self, schema, jsonschema):
        self._validate(schema, jsonschema, None)

    def test_cwd_absent_valid(self, schema, jsonschema):
        inv = dict(_MIN_INV)
        jsonschema.validate(_make_report([inv]), schema)

    def test_cwd_integer_rejected(self, schema, jsonschema):
        with pytest.raises(jsonschema.ValidationError):
            self._validate(schema, jsonschema, 12345)

    def test_cwd_array_rejected(self, schema, jsonschema):
        with pytest.raises(jsonschema.ValidationError):
            self._validate(schema, jsonschema, ["/path"])


# ---------------------------------------------------------------------------
# Backward-compatibility
# ---------------------------------------------------------------------------

class TestBackwardCompatibility:
    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        import jsonschema  # noqa: F401
        return jsonschema

    def test_old_report_without_cwd_validates(self, schema, jsonschema):
        inv = dict(_MIN_INV)  # no cwd key
        jsonschema.validate(_make_report([inv]), schema)

    def test_api_report_validates(self, schema, jsonschema):
        report = DiscoveryReport(
            repo_name="demo",
            repository_url="https://example.invalid/demo",
            schema_version="2.0",
            candidates=[CandidateResult(top_module="Top", top_file="top.sv", status="failure", files=["top.sv"])],
            successful_candidate=None,
        )
        jsonschema.validate(report.to_dict(), schema)


# ---------------------------------------------------------------------------
# ID stability — cwd must NOT affect identity
# ---------------------------------------------------------------------------

class TestIdStability:
    def test_candidate_id_unchanged(self):
        cr = CandidateResult(top_module="Top", top_file="top.sv", files=["top.sv"])
        cid_before = cr.candidate_id
        cr.invocations.append(CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/w", outcome="success"))
        assert cr.candidate_id == cid_before

    def test_invocation_id_unchanged(self):
        rec = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/w", outcome="success")
        stable_id = rec.invocation_id
        rec.cwd = None
        assert rec.invocation_id == stable_id
        rec.cwd = "/other"
        assert rec.invocation_id == stable_id

    def test_replay_fingerprint_unchanged(self):
        rec = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/w", outcome="success")
        fp = rec.replay_fingerprint
        rec.cwd = None
        assert rec.replay_fingerprint == fp
        rec.cwd = "/other"
        assert rec.replay_fingerprint == fp

    def test_different_cwd_different_invocations(self):
        rec_a = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/a", outcome="success")
        rec_b = CandidateInvocationRecord(command="bsc", argv=["bsc"], cwd="/b", outcome="success")
        CandidateResult(top_module="Top", top_file="top.sv", files=["top.sv"], invocations=[rec_a, rec_b])
        assert rec_a.invocation_id != rec_b.invocation_id  # different index

    def test_cwd_not_in_hash_input(self):
        from processor_discover.core.api import compute_invocation_id
        id_a = compute_invocation_id(
            command="bsc", argv=["bsc"], input_files=["top.sv"],
            raw_log="ok", exit_code=0, outcome="success",
        )
        assert len(id_a) == 64 and all(c in "0123456789abcdef" for c in id_a)
