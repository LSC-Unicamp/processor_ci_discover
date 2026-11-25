"""Phase 2A: deterministic candidate_id, report schema version, and schema validation."""

import json
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.api import (
    CandidateResult,
    DiscoveryReport,
    compute_candidate_id,
)
from processor_discover.core.output import save_discovery_report


class TestComputeCandidateId:
    """Unit tests for compute_candidate_id determinism and sensitivity."""

    def test_deterministic_same_input(self):
        id_a = compute_candidate_id(
            top_module="CpuCore",
            top_file="core.sv",
            files=["core.sv", "alu.sv"],
            include_dirs=["include"],
            extra_flags=["--lint-only"],
            parameters={"W": 32},
            build_context={"target": "sim"},
        )
        id_b = compute_candidate_id(
            top_module="CpuCore",
            top_file="core.sv",
            files=["core.sv", "alu.sv"],
            include_dirs=["include"],
            extra_flags=["--lint-only"],
            parameters={"W": 32},
            build_context={"target": "sim"},
        )
        assert id_a == id_b
        assert len(id_a) == 64
        assert all(c in "0123456789abcdef" for c in id_a)

    def test_different_top_module_different_id(self):
        id_a = compute_candidate_id("CpuCore", "core.sv", ["core.sv"], [], [], {}, {})
        id_b = compute_candidate_id("CpuA", "core.sv", ["core.sv"], [], [], {}, {})
        assert id_a != id_b

    def test_different_top_file_different_id(self):
        id_a = compute_candidate_id("CpuCore", "core.sv", ["core.sv"], [], [], {}, {})
        id_b = compute_candidate_id("CpuCore", "other.sv", ["core.sv"], [], [], {}, {})
        assert id_a != id_b

    def test_files_order_independent(self):
        id_a = compute_candidate_id(
            "Top", "t.sv", ["a.sv", "b.sv"], [], [], {}, {}
        )
        id_b = compute_candidate_id(
            "Top", "t.sv", ["b.sv", "a.sv"], [], [], {}, {}
        )
        assert id_a == id_b

    def test_include_dirs_order_independent(self):
        id_a = compute_candidate_id(
            "Top", "t.sv", [], ["a", "b"], [], {}, {}
        )
        id_b = compute_candidate_id(
            "Top", "t.sv", [], ["b", "a"], [], {}, {}
        )
        assert id_a == id_b

    def test_different_extra_flags_different_id(self):
        id_a = compute_candidate_id("Top", "t.sv", [], [], ["--lint-only"], {}, {})
        id_b = compute_candidate_id("Top", "t.sv", [], [], ["--coverage"], {}, {})
        assert id_a != id_b

    def test_different_build_context_different_id(self):
        id_a = compute_candidate_id("Top", "t.sv", [], [], [], {}, {"target": "sim"})
        id_b = compute_candidate_id("Top", "t.sv", [], [], [], {}, {"target": "synth"})
        assert id_a != id_b

    def test_none_top_file_distinct_from_missing(self):
        id_none = compute_candidate_id("Top", None, [], [], [], {}, {})
        # A file list containing a non-existent file is not the same as top_file=None
        id_present = compute_candidate_id("Top", "missing.sv", [], [], [], {}, {})
        assert id_none != id_present

    def test_no_trailing_newline_in_hash(self):
        """The hash should be pure hex with no newlines or whitespace."""
        cid = compute_candidate_id("Top", "t.sv", [], [], [], {}, {})
        assert cid == cid.strip()
        assert "\n" not in cid
        assert "\r" not in cid


class TestCandidateResultCandidateId:
    """CandidateResult automatically computes candidate_id in __post_init__."""

    def test_candidate_result_autocomputes_id(self):
        cr = CandidateResult(
            top_module="CpuCore", top_file="core.sv", status="compilation_success"
        )
        assert cr.candidate_id
        assert len(cr.candidate_id) == 64

    def test_candidate_result_explicit_id_preserved(self):
        cr = CandidateResult(
            top_module="CpuCore",
            top_file="core.sv",
            status="compilation_success",
            candidate_id="abcdef" * 8,
        )
        assert cr.candidate_id == "abcdef" * 8

    def test_candidate_result_to_dict_includes_candidate_id(self):
        cr = CandidateResult(top_module="Top", top_file="t.sv", files=["t.sv"])
        d = cr.to_dict()
        assert "candidate_id" in d
        assert len(d["candidate_id"]) == 64


class TestDiscoveryReportSchemaVersion:
    """DiscoveryReport carries report_schema_version independent of config schema_version."""

    def test_default_schema_versions(self):
        report = DiscoveryReport(repo_name="demo")
        assert report.report_schema_version == "1.0"
        assert report.schema_version == "2.0"

    def test_to_dict_contains_report_schema_version(self):
        report = DiscoveryReport(repo_name="demo")
        d = report.to_dict()
        assert d["report_schema_version"] == "1.0"
        assert d["schema_version"] == "2.0"


class TestReportSerialization:
    """Report serialization includes candidate_id and successful_candidate links."""

    def test_candidate_id_in_candidate_list(self):
        report = DiscoveryReport(repo_name="demo")
        report.candidates.append(
            CandidateResult(top_module="Top", top_file="t.sv", status="failure", files=["t.sv"])
        )
        d = report.to_dict()
        assert len(d["candidates"]) == 1
        assert "candidate_id" in d["candidates"][0]

    def test_successful_candidate_includes_id(self):
        report = DiscoveryReport(repo_name="demo")
        success = CandidateResult(
            top_module="Top", top_file="t.sv", status="compilation_success", files=["t.sv"]
        )
        report.successful_candidate = success
        report.candidates.append(success)
        d = report.to_dict()
        sc = d["successful_candidate"]
        assert sc is not None
        assert sc["candidate_id"] == success.candidate_id
        # successful_candidate.id must match one in candidates list
        candidate_ids = {c["candidate_id"] for c in d["candidates"]}
        assert sc["candidate_id"] in candidate_ids

    def test_no_successful_candidate_is_null(self):
        report = DiscoveryReport(repo_name="demo")
        d = report.to_dict()
        assert d["successful_candidate"] is None

    def test_to_dict_preserves_existing_canonical_keys(self):
        """Ensure no existing canonical config keys were accidentally removed."""
        report = DiscoveryReport(repo_name="demo")
        d = report.to_dict()
        for key in ("report_schema_version", "repo_name", "repository_url", "schema_version",
                     "candidates", "successful_candidate", "output_json", "provenance"):
            assert key in d, f"Missing canonical key: {key}"


class TestDiscoverVersionInProvenance:
    """Provenance records discover_version with fallback for source checkouts."""

    def test_provenance_has_discover_version(self, tmp_path):
        report = DiscoveryReport(repo_name="demo")
        report.provenance["discover_version"] = "test-version"
        report_path = save_discovery_report(report, str(tmp_path), "demo")
        data = json.loads(Path(report_path).read_text())
        assert "discover_version" in data["provenance"]
        assert data["provenance"]["discover_version"] == "test-version"

    def test_discover_version_fallback(self, tmp_path):
        """When importlib.metadata fails, fallback to 'dev'."""
        with patch("importlib.metadata.version", side_effect=ImportError("not installed")):
            from processor_discover.core.output import collect_provenance
            prov = collect_provenance(str(tmp_path))
        assert prov["discover_version"] == "dev"


class TestJsonSchemaValidation:
    """Validate that a minimal report conforms to the JSON Schema draft-07 definition."""

    @pytest.fixture
    def schema(self):
        schema_file = Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
        if not schema_file.exists():
            pytest.skip("schemas/report-schema-v1.json not found")
        return json.loads(schema_file.read_text())

    def test_minimal_report_validates(self, schema):
        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [
                {
                    "top_module": "Top",
                    "top_file": "top.sv",
                    "roles": ["first_heuristic"],
                    "heuristic_rank": 1,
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
                    "candidate_id": sha256(b"minimal").hexdigest(),
                }
            ],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {
                "discover_version": "dev",
                "repository_revision": None,
                "repository_dirty": None,
                "tool_versions": {},
            },
        }
        jsonschema.validate(report, schema)

    def test_missing_report_schema_version_fails(self, schema):
        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")
        report = {
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)

    def test_invalid_candidate_schema_version_fails(self, schema):
        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")
        report = {
            "report_schema_version": "99.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [
                {
                    "top_module": "Top",
                    "candidate_id": sha256(b"minimal").hexdigest(),
                    "status": "failure",
                }
            ],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)

    def test_candidate_missing_candidate_id_fails(self, schema):
        try:
            import jsonschema
        except ImportError:
            pytest.skip("jsonschema not installed")
        report = {
            "report_schema_version": "1.0",
            "repo_name": "tiny",
            "schema_version": "2.0",
            "candidates": [
                {"top_module": "Top", "status": "failure"}
            ],
            "successful_candidate": None,
            "output_json": None,
            "provenance": {"discover_version": "dev"},
        }
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(report, schema)
