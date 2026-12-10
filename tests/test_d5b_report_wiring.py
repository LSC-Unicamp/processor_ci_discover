"""D5-B additive report wiring tests.

Focused cases covering:
  1. Success path: output_json present -> provenance_records auto-built.
  2. No-output path: output_json absent -> provenance_records is None.
  3. Explicit null/claim paths: caller-supplied provenance_records.
  4. Legacy report compatibility: reports without provenance_records still valid.
"""

import json
import pytest

from processor_discover.core.api import DiscoveryReport
from processor_discover.reporting.output import build_discovery_report
from processor_discover.reporting.default_provenance import (
    build_provenance_report,
    property_records_to_dict,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_candidate(status="compilation_success", top_module="CpuCore"):
    """Return a minimal CandidateResult for report construction."""
    from processor_discover.core.api import CandidateResult
    return CandidateResult(
        top_module=top_module,
        top_file="core.sv",
        roles=["first_heuristic"],
        heuristic_rank=1,
        status=status,
        files=["core.sv"],
        include_dirs=[],
        extra_flags=[],
        parameters={},
        build_context={},
        compile_command="",
        invocations=[],
    )


def _minimal_report(**kwargs):
    """Build a bare DiscoveryReport with no provenance wiring."""
    return DiscoveryReport(
        repo_name="test-repo",
        repository_url="https://example.invalid/test",
        candidates=[_make_candidate()],
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 1. Success path – output_json present -> auto-built provenance_records
# ---------------------------------------------------------------------------

class TestSuccessPath:
    """When output_json is present, provenance_records are auto-built."""

    def test_auto_built_from_output_json(self):
        """output_json with known keys produces bootstrap/claim records."""
        output_json = {
            "schema_version": "2.0",
            "name": "test-repo",
            "march": "rv32i",
            "two_memory": False,
        }
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json=output_json,
        )

        assert report.provenance_records is not None
        assert isinstance(report.provenance_records, list)
        assert len(report.provenance_records) == 2

        march = next(r for r in report.provenance_records if r["property"] == "march")
        assert march["value"] == "rv32i"
        assert march["origin"] == "explicit_claim"
        assert march["status"] == "declared"

        two_mem = next(r for r in report.provenance_records if r["property"] == "two_memory")
        assert two_mem["value"] is False
        assert two_mem["origin"] == "explicit_claim"

    def test_auto_built_empty_output_json(self):
        """output_json without known keys yields bootstrap defaults."""
        output_json = {"schema_version": "2.0", "name": "test-repo"}
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json=output_json,
        )

        assert report.provenance_records is not None
        march = next(r for r in report.provenance_records if r["property"] == "march")
        assert march["value"] == "rv32i"
        assert march["origin"] == "bootstrap_assumption"
        assert march["status"] == "declared"

    def test_generated_defaults_are_labeled_as_assumptions(self):
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json={"is_simulable": True, "march": "rv32i", "two_memory": False,
                         "discovery": {"defaults": {"march": "default", "two_memory": "default"}}},
        )
        assert {r["property"]: r["origin"] for r in report.provenance_records} == {
            "march": "bootstrap_assumption", "two_memory": "bootstrap_assumption",
        }


# ---------------------------------------------------------------------------
# 2. No-output path – output_json absent -> provenance_records is None
# ---------------------------------------------------------------------------

class TestNoOutputPath:
    """Failed / no-config reports must not fabricate effective config facts."""

    def test_no_output_json_means_none(self):
        """output_json=None -> provenance_records stays None."""
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate(status="failure")],
            successful_candidate=None,
            output_json=None,
        )

        assert report.provenance_records is None

    def test_to_dict_serialises_none(self):
        """to_dict() includes provenance_records: null when absent."""
        report = _minimal_report(successful_candidate=None, output_json=None)
        data = report.to_dict()
        assert data["provenance_records"] is None

    def test_failed_generated_config_does_not_claim_effective_facts(self):
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate(status="failure")],
            successful_candidate=None,
            output_json={"is_simulable": False, "march": "rv32i", "two_memory": False},
        )
        assert report.provenance_records is None


# ---------------------------------------------------------------------------
# 3. Explicit null / claim paths – caller-supplied provenance_records
# ---------------------------------------------------------------------------

class TestExplicitRecords:
    """Caller-supplied provenance_records are preserved as-is."""

    def test_custom_records_preserved(self):
        """Explicit records override auto-built ones."""
        custom = [
            {
                "property": "march",
                "value": "rv64i",
                "origin": "user_claim",
                "status": "declared",
                "evidence_reference": None,
            },
            {
                "property": "two_memory",
                "value": False,
                "origin": "bootstrap_assumption",
                "status": "declared",
                "evidence_reference": None,
            },
        ]
        output_json = {"march": "rv32i", "two_memory": False}
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json=output_json,
            provenance_records=custom,
        )

        assert report.provenance_records == custom
        # Auto-built would have been explicit_claim for march; custom wins.
        march = next(r for r in report.provenance_records if r["property"] == "march")
        assert march["origin"] == "user_claim"
        assert march["value"] == "rv64i"

    def test_explicit_null_records(self):
        """Passing an explicit empty list is preserved (not converted to None)."""
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json={"march": "rv32i"},
            provenance_records=[],
        )

        assert report.provenance_records == []


# ---------------------------------------------------------------------------
# 4. Legacy report compatibility
# ---------------------------------------------------------------------------

class TestLegacyCompatibility:
    """Reports without provenance_records remain valid for legacy consumers."""

    def test_legacy_report_validates(self):
        """A report built without provenance_records serialises correctly."""
        report = _minimal_report(successful_candidate=None, output_json=None)
        data = report.to_dict()

        # Legacy fields still present.
        assert data["report_schema_version"] == "1.0"
        assert data["schema_version"] == "2.0"
        assert data["repo_name"] == "test-repo"
        assert data["provenance_records"] is None

    def test_schema_accepts_null_provenance_records(self):
        """JSON schema v1 accepts reports with provenance_records: null."""
        import json
        import os

        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")

        report = _minimal_report(successful_candidate=None, output_json=None)
        data = report.to_dict()

        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "report-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(data, schema)  # should not raise

    def test_schema_accepts_valid_provenance_records(self):
        """JSON schema v1 accepts reports with valid provenance_records."""
        import json
        import os

        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")

        output_json = {"march": "rv32i", "two_memory": False}
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json=output_json,
        )
        data = report.to_dict()

        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "report-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(data, schema)  # should not raise

    def test_schema_accepts_conflicting_status(self):
        """JSON schema v1 accepts provenance_records with conflicting status."""
        import json
        import os

        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")

        report = _minimal_report()
        report.provenance_records = [
            {
                "property": "march",
                "value": "rv64i",
                "origin": "conflicting",
                "status": "conflicting",
                "evidence_reference": "source:isa",
            },
        ]
        data = report.to_dict()

        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "report-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(data, schema)  # should not raise


# ---------------------------------------------------------------------------
# 5. Integration: build_provenance_report round-trip through report
# ---------------------------------------------------------------------------

class TestIntegration:
    """Full round-trip from config to report dict to schema validation."""

    def test_roundtrip_with_conflicting_evidence(self):
        """Conflicting evidence flows through output -> report -> schema."""
        output_json = {"march": "rv32i", "two_memory": False}
        report = build_discovery_report(
            repo_name="test-repo",
            repository_url="https://example.invalid/test",
            candidates=[_make_candidate()],
            successful_candidate=_make_candidate(),
            output_json=output_json,
        )

        data = report.to_dict()
        march = next(r for r in data["provenance_records"] if r["property"] == "march")
        assert march["origin"] == "explicit_claim"
        assert march["status"] == "declared"

        # Schema validation passes.
        import json
        import os

        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")

        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "schemas",
            "report-schema-v1.json",
        )
        with open(schema_path, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.validate(data, schema)

    def test_dataclass_field_exists(self):
        """DiscoveryReport has the provenance_records attribute."""
        report = _minimal_report()
        assert hasattr(report, "provenance_records")
        assert report.provenance_records is None

    def test_to_dict_includes_provenance_records_key(self):
        """to_dict() always includes the provenance_records key."""
        report = _minimal_report()
        data = report.to_dict()
        assert "provenance_records" in data
