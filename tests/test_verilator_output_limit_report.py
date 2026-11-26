"""Integration test: Verilator _run wires output-limit tracking through to the
candidate invocation record, which is then validated in a DiscoveryReport
against the JSON schema.

The test uses a deterministic Python subprocess that writes >1 MiB of
ASCII bytes to stdout, so the output-limit byte-count tracking fires
in a reproducible way without any real Verilator dependency.
"""

import json
import sys
from pathlib import Path

import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord,
    CandidateResult,
    DiscoveryReport,
)
from processor_discover.runners import verilator_runner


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


# The byte threshold that triggers truncation in _read_with_timeout.
_EXPECTED_LIMIT = verilator_runner._MAX_OUTPUT_BYTES  # 1 MiB


# ---------------------------------------------------------------------------
# Helpers that build the subprocess command
# ---------------------------------------------------------------------------

def _make_spew_script(n_bytes: int) -> str:
    """Return a Python script that writes exactly *n_bytes* to stdout."""
    # Write in fixed-size chunks to avoid Python line buffering
    return (
        f"import sys, os\n"
        f"chunk = b'A' * 4096\n"
        f"written = 0\n"
        f"while written < {n_bytes}:\n"
        f"    size = min(len(chunk), {n_bytes} - written)\n"
        f"    sys.stdout.buffer.write(chunk[:size])\n"
        f"    sys.stdout.buffer.flush()\n"
        f"    written += size\n"
    )


def _make_python_cmd(script: str) -> list[str]:
    return [sys.executable, "-c", script]


# ---------------------------------------------------------------------------
# _run wiring — output-limit fields land on the record
# ---------------------------------------------------------------------------

class TestOutputLimitWiring:
    """Running _run on a process that exceeds the byte limit populates
    the output-limit fields on the invocation record."""

    def test_truncated_output_populates_fields(self, tmp_path):
        """A process writing >1 MiB triggers output_limit; the record
        has output_truncated=True, output_bytes_seen >= limit, and
        output_limit_bytes equal to the constant."""
        n = _EXPECTED_LIMIT + 200_000  # clearly over the limit
        script = _make_spew_script(n)
        cmd = _make_python_cmd(script)

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        # There should be exactly one record
        assert len(invocations) == 1
        rec = invocations[0]

        # Outcome and truncation
        assert rec.outcome == "output_limit"
        assert rec.output_truncated is True

        # Bytes seen — the subprocess wrote exactly n bytes
        assert rec.output_bytes_seen is not None
        assert rec.output_bytes_seen == n

        # The configured limit must be recorded
        assert rec.output_limit_bytes == _EXPECTED_LIMIT

        # The record must also contain all pre-existing fields
        assert rec.command == sys.executable
        assert rec.exit_code is not None

    def test_exact_at_limit(self, tmp_path):
        """A process writing exactly _MAX_OUTPUT_BYTES does NOT trigger
        truncation (only > limit triggers truncation)."""
        n = _EXPECTED_LIMIT
        script = _make_spew_script(n)
        cmd = _make_python_cmd(script)

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert len(invocations) == 1
        rec = invocations[0]

        # Exactly at limit → not truncated (threshold is strictly greater)
        assert rec.output_truncated is False
        assert rec.output_bytes_seen is not None
        assert rec.output_bytes_seen == n
        assert rec.output_limit_bytes == _EXPECTED_LIMIT

    def test_exact_zero_bytes(self, tmp_path):
        """A process writing zero bytes."""
        script = "import sys; pass\n"
        cmd = _make_python_cmd(script)

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert len(invocations) == 1
        rec = invocations[0]

        assert rec.outcome == "success"
        assert rec.output_truncated is False
        assert rec.output_bytes_seen is not None
        assert rec.output_bytes_seen == 0
        assert rec.output_limit_bytes == _EXPECTED_LIMIT

    def test_unlimited_output_no_truncation_fields(self, tmp_path):
        """A process writing <1 MiB does NOT set truncation fields
        to a limit value."""
        n = 1024  # 1 KiB — well under the limit
        script = _make_spew_script(n)
        cmd = _make_python_cmd(script)

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert len(invocations) == 1
        rec = invocations[0]

        # Should complete successfully (not be truncated)
        assert rec.outcome == "success"
        assert rec.output_truncated is False
        assert rec.output_bytes_seen is not None
        assert rec.output_bytes_seen == n

        assert rec.output_limit_bytes == _EXPECTED_LIMIT

    def test_file_not_found_records_zero_bytes(self, tmp_path):
        """When the executable is not found, the record has zero bytes."""
        cmd = ["/nonexistent/executable_that_does_not_exist_xyz"]

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert rc == 127
        assert len(invocations) == 1
        rec = invocations[0]
        assert rec.outcome == "unavailable"
        assert rec.output_bytes_seen is None or rec.output_bytes_seen == 0
        assert rec.output_truncated is False


# ---------------------------------------------------------------------------
# Distinct records per command
# ---------------------------------------------------------------------------

class TestMultipleRecords:
    """When _run is called multiple times with the same list, distinct
    records are appended."""

    def test_separate_records_for_separate_runs(self, tmp_path):
        cmd_a = _make_python_cmd(_make_spew_script(512))
        cmd_b = _make_python_cmd(_make_spew_script(256))

        invocations: list[CandidateInvocationRecord] = []

        verilator_runner._run(cmd_a, cwd=str(tmp_path), timeout=30, invocations=invocations)
        verilator_runner._run(cmd_b, cwd=str(tmp_path), timeout=30, invocations=invocations)

        assert len(invocations) == 2
        assert invocations[0].output_bytes_seen != invocations[1].output_bytes_seen


# ---------------------------------------------------------------------------
# DiscoveryReport → JSON schema round-trip
# ---------------------------------------------------------------------------

class TestDiscoveryReportSchemaValidation:
    """A full DiscoveryReport with real _run output-limit records
    validates against report-schema-v1.json."""

    @pytest.fixture
    def schema(self):
        return _get_schema()

    @pytest.fixture
    def jsonschema(self):
        return _import_jsonschema()

    def test_report_with_real_output_limit_records_validates(
        self, tmp_path, schema, jsonschema
    ):
        """Run _run on a subprocess writing >1 MiB, build a DiscoveryReport
        with the captured invocations, and validate .to_dict() against the
        schema."""
        # Create a process that outputs >1 MiB
        n = _EXPECTED_LIMIT + 100_000
        script = _make_spew_script(n)
        cmd = _make_python_cmd(script)

        invocations: list[CandidateInvocationRecord] = []
        rc, _ = verilator_runner._run(
            cmd, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert rc != 0  # output_limit forces rc=1
        assert len(invocations) == 1
        rec = invocations[0]
        assert rec.output_truncated is True
        assert rec.output_bytes_seen is not None
        assert rec.output_limit_bytes == _EXPECTED_LIMIT

        # Build a minimal but complete DiscoveryReport with this record
        candidate = CandidateResult(
            top_module="TestTop",
            top_file="test_top.v",
            status="failure",  # output_limit → treated as failure-ish
            files=["test_top.v"],
            invocations=invocations,
        )

        report = DiscoveryReport(
            repo_name="test_repo",
            repository_url="https://example.invalid/test",
            schema_version="2.0",
            candidates=[candidate],
            successful_candidate=None,
        )

        data = report.to_dict()

        # Validate against schema — should not raise
        jsonschema.validate(data, schema)

    def test_report_with_mixed_records_validates(self, tmp_path, schema, jsonschema):
        """A report containing both truncated and non-truncated records
        validates against the schema."""
        invocations: list[CandidateInvocationRecord] = []

        # Record 1: small output (not truncated)
        cmd_small = _make_python_cmd(_make_spew_script(512))
        verilator_runner._run(
            cmd_small, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        # Record 2: large output (truncated)
        cmd_large = _make_python_cmd(
            _make_spew_script(_EXPECTED_LIMIT + 50_000)
        )
        verilator_runner._run(
            cmd_large, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert len(invocations) == 2
        assert invocations[0].output_truncated is False
        assert invocations[1].output_truncated is True

        candidate = CandidateResult(
            top_module="TestTop",
            top_file="test_top.v",
            status="failure",
            files=["test_top.v"],
            invocations=invocations,
        )

        report = DiscoveryReport(
            repo_name="mixed_repo",
            repository_url="https://example.invalid/mixed",
            schema_version="2.0",
            candidates=[candidate],
            successful_candidate=None,
        )

        data = report.to_dict()
        jsonschema.validate(data, schema)

    def test_report_with_unavailable_record_validates(
        self, tmp_path, schema, jsonschema
    ):
        """A report containing an 'unavailable' record (executable not found)
        validates against the schema."""
        invocations: list[CandidateInvocationRecord] = []

        cmd_missing = ["/nonexistent/verilator_xyz"]
        verilator_runner._run(
            cmd_missing, cwd=str(tmp_path), timeout=30, invocations=invocations
        )

        assert len(invocations) == 1
        assert invocations[0].outcome == "unavailable"

        candidate = CandidateResult(
            top_module="TestTop",
            top_file="test_top.v",
            status="failure",
            files=["test_top.v"],
            invocations=invocations,
        )

        report = DiscoveryReport(
            repo_name="unavail_repo",
            repository_url="https://example.invalid/unavail",
            schema_version="2.0",
            candidates=[candidate],
            successful_candidate=None,
        )

        data = report.to_dict()
        jsonschema.validate(data, schema)
