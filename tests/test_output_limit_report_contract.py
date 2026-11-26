"""Roadmap 2C: output_limit contract for CandidateInvocationRecord and report schema."""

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
        schema_file = (
            Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
        )
        _SCHEMA = json.loads(schema_file.read_text())
    return _SCHEMA


def _import_jsonschema():
    import jsonschema  # noqa: F401
    return jsonschema


# ---------------------------------------------------------------------------
# CandidateInvocationRecord — new fields
# ---------------------------------------------------------------------------

class TestOutputLimitFields:
    """CandidateInvocationRecord gains additive output-limit fields."""

    def test_default_values(self):
        rec = CandidateInvocationRecord(
            command="verilator", argv=["verilator", "top.sv"], outcome="success",
        )
        assert rec.output_truncated is False
        assert rec.output_bytes_seen is None
        assert rec.output_limit_bytes is None

    def test_fields_set(self):
        rec = CandidateInvocationRecord(
            command="verilator",
            argv=["verilator", "top.sv"],
            outcome="output_limit",
            output_truncated=True,
            output_bytes_seen=1048577,
            output_limit_bytes=1048576,
        )
        assert rec.output_truncated is True
        assert rec.output_bytes_seen == 1048577
        assert rec.output_limit_bytes == 1048576

    def test_fields_in_to_dict(self):
        rec = CandidateInvocationRecord(
            command="verilator",
            argv=["verilator", "top.sv"],
            outcome="output_limit",
            output_truncated=True,
            output_bytes_seen=1048577,
            output_limit_bytes=1048576,
        )
        d = rec.to_dict()
        assert d["output_truncated"] is True
        assert d["output_bytes_seen"] == 1048577
        assert d["output_limit_bytes"] == 1048576

    def test_to_dict_old_behavior(self):
        """to_dict still contains all pre-existing keys."""
        rec = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "top.vhd"],
            input_files=["top.vhd"],
            raw_log="ok",
            exit_code=0,
            outcome="success",
        )
        d = rec.to_dict()
        for key in ("command", "argv", "replay_argv", "input_files",
                     "raw_log", "exit_code", "outcome", "reason",
                     "invocation_id", "replay_fingerprint", "invocation_index"):
            assert key in d

    def test_optional_none(self):
        """Leaving the new fields off produces None / default in to_dict."""
        rec = CandidateInvocationRecord(
            command="verilator", argv=["verilator", "top.sv"], outcome="success",
        )
        d = rec.to_dict()
        assert d["output_truncated"] is False
        assert d["output_bytes_seen"] is None
        assert d["output_limit_bytes"] is None


# ---------------------------------------------------------------------------
# JSON Schema validation — with new fields
# ---------------------------------------------------------------------------

class TestSchemaOutputLimit:
    """A report with output_limit fields validates against the schema."""

    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        return _import_jsonschema()

    def test_output_limit_outcome_valid(self, schema, jsonschema):
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [
                {
                    "top_module": "Top",
                    "top_file": "top.sv",
                    "status": "failure",
                    "files": ["top.sv"],
                    "include_dirs": [],
                    "extra_flags": [],
                    "parameters": {},
                    "build_context": {},
                    "compile_command": "",
                    "exit_code": 1,
                    "errors": ["error"],
                    "log_file": None,
                    "candidate_id": sha256(b"test").hexdigest(),
                    "invocations": [
                        {
                            "command": "verilator",
                            "invocation_id": sha256(b"inv").hexdigest(),
                            "argv": ["verilator", "top.sv"],
                            "replay_argv": ["verilator", "top.sv"],
                            "input_files": ["top.sv"],
                            "source_files": [],
                            "include_dirs": [],
                            "raw_log": "",
                            "exit_code": 2,
                            "outcome": "output_limit",
                            "reason": "Output truncated at 1 MB limit",
                            "invocation_index": 1,
                            "replay_fingerprint": sha256(b"fp").hexdigest(),
                            "output_truncated": True,
                            "output_bytes_seen": 1048577,
                            "output_limit_bytes": 1048576,
                        }
                    ],
                }
            ],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        jsonschema.validate(report, schema)

    def test_all_invocation_outcomes_valid(self, schema, jsonschema):
        """Every value in the outcome enum must validate."""
        for outcome in ("success", "failure", "timeout", "skipped",
                        "unavailable", "interrupted", "output_limit"):
            report = {
                "report_schema_version": "1.0",
                "repo_name": "tiny",
                "schema_version": "2.0",
                "candidates": [{
                    "top_module": "Top",
                    "candidate_id": sha256(b"x").hexdigest(),
                    "status": "failure",
                    "invocations": [{
                        "command": "v",
                        "invocation_id": sha256(b"i").hexdigest(),
                        "exit_code": 0,
                        "outcome": outcome,
                        "reason": "",
                    }],
                }],
                "successful_candidate": None,
                "output_json": None,
                "provenance": {"discover_version": "dev"},
            }
            # Should not raise
            jsonschema.validate(report, schema)

    def test_valid_invocation_with_optional_fields(self, schema, jsonschema):
        """Invocations with new optional fields present still validate."""
        inv = {
            "command": "v",
            "invocation_id": sha256(b"i").hexdigest(),
            "exit_code": 0,
            "outcome": "success",
            "reason": "",
            "output_truncated": False,
            "output_bytes_seen": 4096,
            "output_limit_bytes": 65536,
        }
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [{
                "top_module": "Top",
                "candidate_id": sha256(b"x").hexdigest(),
                "status": "failure",
                "invocations": [inv],
            }],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        jsonschema.validate(report, schema)


# ---------------------------------------------------------------------------
# Backward-compatibility — old reports still validate
# ---------------------------------------------------------------------------

class TestBackwardCompatibility:
    """Old reports that lack the new fields must still validate."""

    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        return _import_jsonschema()

    def test_old_report_without_output_limit_fields_validates(self, schema, jsonschema):
        """A report generated by the pre-2C code (no output_limit keys) still
        validates against the updated schema."""
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [
                {
                    "top_module": "Top",
                    "top_file": "top.sv",
                    "status": "failure",
                    "files": ["top.sv"],
                    "include_dirs": [],
                    "extra_flags": [],
                    "parameters": {},
                    "build_context": {},
                    "compile_command": "",
                    "exit_code": 1,
                    "errors": ["error"],
                    "log_file": None,
                    "candidate_id": sha256(b"old_report").hexdigest(),
                    "invocations": [
                        {
                            "command": "verilator",
                            "invocation_id": sha256(b"old_inv").hexdigest(),
                            "argv": ["verilator", "top.sv"],
                            "replay_argv": ["verilator", "top.sv"],
                            "input_files": ["top.sv"],
                            "source_files": [],
                            "include_dirs": [],
                            "raw_log": "old log",
                            "exit_code": 1,
                            "outcome": "failure",
                            "reason": "lint error",
                            "invocation_index": 1,
                            "replay_fingerprint": sha256(b"old_fp").hexdigest(),
                            # No output_truncated / output_bytes_seen / output_limit_bytes
                        }
                    ],
                }
            ],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        jsonschema.validate(report, schema)

    def test_old_report_serialised_via_api_validates(self, schema, jsonschema):
        """A DiscoveryReport built via the API (no output_limit fields set)
        serialises to JSON that validates against the schema."""
        report = DiscoveryReport(
            repo_name="demo",
            repository_url="https://example.invalid/demo",
            schema_version="2.0",
            candidates=[
                CandidateResult(
                    top_module="Top",
                    top_file="top.sv",
                    status="failure",
                    files=["top.sv"],
                )
            ],
            successful_candidate=None,
        )
        data = report.to_dict()
        jsonschema.validate(data, schema)


# ---------------------------------------------------------------------------
# Schema validation — reject invalid values
# ---------------------------------------------------------------------------

class TestSchemaRejection:
    """The schema must reject invalid new field values."""

    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        return _import_jsonschema()

    def test_negative_bytes_seen_rejected(self, schema, jsonschema):
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [{
                "top_module": "Top",
                "candidate_id": sha256(b"x").hexdigest(),
                "status": "failure",
                "invocations": [{
                    "command": "v",
                    "invocation_id": sha256(b"i").hexdigest(),
                    "exit_code": 0,
                    "outcome": "output_limit",
                    "reason": "",
                    "output_bytes_seen": -1,
                }],
            }],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)

    def test_negative_limit_bytes_rejected(self, schema, jsonschema):
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [{
                "top_module": "Top",
                "candidate_id": sha256(b"x").hexdigest(),
                "status": "failure",
                "invocations": [{
                    "command": "v",
                    "invocation_id": sha256(b"i").hexdigest(),
                    "exit_code": 0,
                    "outcome": "output_limit",
                    "reason": "",
                    "output_limit_bytes": -100,
                }],
            }],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)

    def test_non_boolean_truncation_rejected(self, schema, jsonschema):
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [{
                "top_module": "Top",
                "candidate_id": sha256(b"x").hexdigest(),
                "status": "failure",
                "invocations": [{
                    "command": "v",
                    "invocation_id": sha256(b"i").hexdigest(),
                    "exit_code": 0,
                    "outcome": "output_limit",
                    "reason": "",
                    "output_truncated": "yes",
                }],
            }],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)

    def test_invalid_outcome_rejected(self, schema, jsonschema):
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [{
                "top_module": "Top",
                "candidate_id": sha256(b"x").hexdigest(),
                "status": "failure",
                "invocations": [{
                    "command": "v",
                    "invocation_id": sha256(b"i").hexdigest(),
                    "exit_code": 0,
                    "outcome": "bogus_outcome",
                    "reason": "",
                }],
            }],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)


# ---------------------------------------------------------------------------
# Invocation-ID stability
# ---------------------------------------------------------------------------

class TestInvocationIdStability:
    """Adding output-limit metadata must not affect invocation IDs."""

    def test_invocation_id_unchanged(self):
        """The invocation_id is derived from the candidate_id and
        invocation_index — adding metadata-only fields must not change it."""
        base = CandidateInvocationRecord(
            command="verilator",
            argv=["verilator", "top.sv"],
            input_files=["top.sv"],
            outcome="success",
        )
        cr = CandidateResult(
            top_module="Top",
            top_file="top.sv",
            files=["top.sv"],
            invocations=[base],
        )
        stable_id = base.invocation_id

        # Now add output-limit fields and re-check the ID
        base.output_truncated = True
        base.output_bytes_seen = 1048577
        base.output_limit_bytes = 1048576
        # The invocation_id is set in __post_init__ of CandidateResult;
        # after the fact it should not have changed.
        assert base.invocation_id == stable_id

    def test_candidate_id_unchanged(self):
        """Adding output-limit fields must not affect candidate_id."""
        cr = CandidateResult(
            top_module="Top",
            top_file="top.sv",
            files=["top.sv"],
        )
        cid = cr.candidate_id

        cr.invocations.append(
            CandidateInvocationRecord(
                command="verilator",
                argv=["verilator", "top.sv"],
                input_files=["top.sv"],
                outcome="output_limit",
                output_truncated=True,
                output_bytes_seen=1048577,
                output_limit_bytes=1048576,
            )
        )
        assert cr.candidate_id == cid
