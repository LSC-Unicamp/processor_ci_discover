"""Deterministic candidate_id, report schema version, and schema validation."""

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
from processor_discover.reporting.output import save_discovery_report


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

    def test_files_order_sensitive(self):
        """Reordered source files must produce different candidate IDs —
        preserving source order matches the semantics of ``candidate_identity``
        in :func:`candidate_export.candidate_identity`."""
        id_a = compute_candidate_id(
            "Top", "t.sv", ["a.sv", "b.sv"], [], [], {}, {}
        )
        id_b = compute_candidate_id(
            "Top", "t.sv", ["b.sv", "a.sv"], [], [], {}, {}
        )
        assert id_a != id_b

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
            from processor_discover.reporting.output import collect_provenance
            prov = collect_provenance(str(tmp_path))
        assert prov["discover_version"] == "dev"


class TestComputeCandidateIdPathNormalization:
    """When ``repo_root`` is provided, paths are normalised so that the same
    candidate checked out at different roots produces one ID."""

    def test_checkout_root_normalization(self):
        """Absolute paths at two different checkout roots produce the same ID."""
        common = ["src/core.sv", "src/alu.sv"]
        id_root1 = compute_candidate_id(
            "Top", "src/core.sv", common, ["src"], [], {}, {},
            repo_root="/checkout/root1",
        )
        id_root2 = compute_candidate_id(
            "Top", "src/core.sv", common, ["src"], [], {}, {},
            repo_root="/checkout/root2",
        )
        assert id_root1 == id_root2

    def test_without_repo_root_different_absolute(self):
        """Without repo_root, absolute paths are hashed as-is."""
        id_a = compute_candidate_id(
            "Top", "/a/top.sv", ["/a/file.sv"], [], [], {}, {},
        )
        id_b = compute_candidate_id(
            "Top", "/b/top.sv", ["/b/file.sv"], [], [], {}, {},
        )
        assert id_a != id_b

    def test_relative_paths_ignored_by_repo_root(self):
        """Relative file paths are unchanged even when repo_root is provided."""
        id_with_root = compute_candidate_id(
            "Top", "top.sv", ["file.sv"], [], [], {}, {},
            repo_root="/some/root",
        )
        id_without_root = compute_candidate_id(
            "Top", "top.sv", ["file.sv"], [], [], {}, {},
        )
        assert id_with_root == id_without_root

    def test_cross_root_candidate_result(self, tmp_path):
        """Equivalent candidates checked out under different temp roots
        produce the same candidate_id — this is the 2A1 regression test."""
        root_a = tmp_path / "checkout_a" / "repo"
        root_b = tmp_path / "checkout_b" / "repo"
        root_a.mkdir(parents=True)
        root_b.mkdir(parents=True)

        # Both have the same relative structure
        for root in (root_a, root_b):
            (root / "src").mkdir()
            (root / "src" / "core.sv").write_text("module core; endmodule")
            (root / "src" / "alu.sv").write_text("module alu; endmodule")
            (root / "include").mkdir()

        abs_files_a = [
            str(root_a / "src" / "core.sv"),
            str(root_a / "src" / "alu.sv"),
        ]
        abs_files_b = [
            str(root_b / "src" / "core.sv"),
            str(root_b / "src" / "alu.sv"),
        ]

        id_a = compute_candidate_id(
            "CpuCore", str(root_a / "src" / "core.sv"),
            abs_files_a, [str(root_a / "include")],
            [], {}, {},
            repo_root=str(root_a),
        )
        id_b = compute_candidate_id(
            "CpuCore", str(root_b / "src" / "core.sv"),
            abs_files_b, [str(root_b / "include")],
            [], {}, {},
            repo_root=str(root_b),
        )
        assert id_a == id_b

    def test_cross_root_candidate_result_via_construction(self, tmp_path):
        """Verify that constructing CandidateResult with repo_root at two
        distinct roots yields matching candidate_id — the production path."""
        root_a = tmp_path / "root_alpha" / "proj"
        root_b = tmp_path / "root_beta" / "proj"
        root_a.mkdir(parents=True)
        root_b.mkdir(parents=True)
        for root in (root_a, root_b):
            (root / "src").mkdir()
            (root / "src" / "main.sv").write_text("module main; endmodule")

        cr_a = CandidateResult(
            top_module="Main",
            top_file=str(root_a / "src" / "main.sv"),
            files=[str(root_a / "src" / "main.sv")],
            status="compilation_success",
            repo_root=str(root_a),
        )
        cr_b = CandidateResult(
            top_module="Main",
            top_file=str(root_b / "src" / "main.sv"),
            files=[str(root_b / "src" / "main.sv")],
            status="compilation_success",
            repo_root=str(root_b),
        )
        assert cr_a.candidate_id == cr_b.candidate_id

    def test_build_context_change_different_id(self):
        """Changing build_context (e.g. target or flags) must produce a
        different candidate_id — negative regression for build-context stability."""
        id_sim = compute_candidate_id(
            "CpuCore", "core.sv", ["core.sv"], [], [],
            {}, {"target": "sim", "speed": "fast"},
        )
        id_synth = compute_candidate_id(
            "CpuCore", "core.sv", ["core.sv"], [], [],
            {}, {"target": "synth", "speed": "fast"},
        )
        assert id_sim != id_synth
        # Same context → same ID
        id_sim2 = compute_candidate_id(
            "CpuCore", "core.sv", ["core.sv"], [], [],
            {}, {"target": "sim", "speed": "fast"},
        )
        assert id_sim == id_sim2


class TestJsonSchemaValidation:
    """Validate that a minimal report conforms to the JSON Schema draft-07 definition."""

    @pytest.fixture
    def schema(self):
        schema_file = Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
        return json.loads(schema_file.read_text())

    @pytest.fixture
    def jsonschema(self):
        import jsonschema  # noqa: F401 — required at call-site via fixture
        return jsonschema

    def test_minimal_report_validates(self, schema, jsonschema):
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

    def test_missing_report_schema_version_fails(self, schema, jsonschema):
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

    def test_invalid_candidate_schema_version_fails(self, schema, jsonschema):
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

    def test_candidate_missing_candidate_id_fails(self, schema, jsonschema):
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


class TestGeneratedReportValidation:
    """Validate a real (generated) DiscoveryReport against the JSON Schema."""

    @pytest.fixture
    def schema(self):
        schema_file = Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
        return json.loads(schema_file.read_text())

    @pytest.fixture
    def jsonschema(self):
        import jsonschema  # noqa: F401
        return jsonschema

    def test_generated_report_validates(self, tmp_path, schema, jsonschema):
        """Create a minimal DiscoveryReport, serialise it, and validate the
        resulting JSON file against report-schema-v1.json."""
        report = DiscoveryReport(
            repo_name="tiny",
            repository_url="https://example.invalid/tiny",
            schema_version="2.0",
            candidates=[
                CandidateResult(
                    top_module="Top",
                    top_file="top.sv",
                    status="compilation_success",
                    files=["top.sv", "sub.sv"],
                    include_dirs=["include"],
                )
            ],
            successful_candidate=CandidateResult(
                top_module="Top",
                top_file="top.sv",
                status="compilation_success",
                files=["top.sv", "sub.sv"],
                include_dirs=["include"],
            ),
        )
        report.provenance["discover_version"] = "dev"
        report_path = save_discovery_report(report, str(tmp_path), "tiny")

        # Verify the file was written
        assert Path(report_path).exists()

        # Validate against schema
        data = json.loads(Path(report_path).read_text())
        jsonschema.validate(data, schema)

    def test_canonical_config_keys_and_defaults_unchanged(self):
        """Ensure known canonical keys and default values remain present."""
        report = DiscoveryReport(repo_name="demo")
        d = report.to_dict()
        # Canonical top-level keys
        for key in ("report_schema_version", "repo_name", "repository_url",
                     "schema_version", "candidates", "successful_candidate",
                     "output_json", "provenance"):
            assert key in d, f"Missing canonical key: {key}"
        # Default values
        assert d["report_schema_version"] == "1.0"
        assert d["schema_version"] == "2.0"
        assert d["candidates"] == []
        assert d["successful_candidate"] is None


class TestReplayArgv:
    """Tests for the new replay_argv field and _normalize_argv helper."""

    def test_exact_argv_preserved_for_ghdl(self, tmp_path):
        """The exact argv must include the --workdir path — evidence of what
        was actually run."""
        from processor_discover.core.api import CandidateInvocationRecord

        workdir_path = "/tmp/ghdl_work_abc123"
        cmd = ["ghdl", "-a", "--std=08", f"--workdir={workdir_path}", "top.vhd"]
        rec = CandidateInvocationRecord(
            command="ghdl",
            argv=list(cmd),
            input_files=["top.vhd"],
            raw_log="analysis succeeded",
            exit_code=0,
            outcome="success",
        )
        assert f"--workdir={workdir_path}" in rec.argv

    def test_replay_argv_has_placeholder(self):
        """replay_argv must replace the real workdir path with __WORKDIR__."""
        from processor_discover.core.api import CandidateInvocationRecord

        rec = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "--workdir=/tmp/ghdl_work_x", "top.vhd"],
            input_files=["top.vhd"],
            raw_log="",
            exit_code=0,
            outcome="success",
        )
        assert rec.replay_argv == ["ghdl", "--workdir=__WORKDIR__", "top.vhd"]

    def test_replay_argv_auto_derived_when_empty(self):
        """When replay_argv is not supplied, __post_init__ derives it."""
        from processor_discover.core.api import CandidateInvocationRecord

        rec = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "--workdir=/tmp/ghdl_work_x", "top.vhd"],
            input_files=["top.vhd"],
        )
        assert rec.replay_argv == ["ghdl", "--workdir=__WORKDIR__", "top.vhd"]

    def test_replay_argv_noop_for_verilator(self):
        """Verilator does not use --workdir so replay_argv == argv."""
        from processor_discover.core.api import CandidateInvocationRecord

        cmd = ["verilator", "--lint-only", "--top-module", "Top", "top.sv"]
        rec = CandidateInvocationRecord(
            command="verilator",
            argv=list(cmd),
            input_files=["top.sv"],
        )
        assert rec.replay_argv == list(cmd)

    def test_replay_argv_in_to_dict(self):
        """replay_argv must be present in the serialised dict."""
        from processor_discover.core.api import CandidateInvocationRecord

        rec = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "--workdir=/tmp/ghdl_work_x", "top.vhd"],
            input_files=["top.vhd"],
        )
        d = rec.to_dict()
        assert "replay_argv" in d
        assert d["replay_argv"] == ["ghdl", "--workdir=__WORKDIR__", "top.vhd"]

    def test_invocation_id_uses_replay_argv(self):
        """invocation_id is based on replay_argv so different temp paths
        with the same logical command produce the same ID."""
        from processor_discover.core.api import CandidateInvocationRecord

        rec_a = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "--workdir=/tmp/ghdl_work_aaa", "top.vhd"],
            input_files=["top.vhd"],
            raw_log="ok",
            exit_code=0,
            outcome="success",
        )
        rec_b = CandidateInvocationRecord(
            command="ghdl",
            argv=["ghdl", "--workdir=/tmp/ghdl_work_bbb", "top.vhd"],
            input_files=["top.vhd"],
            raw_log="ok",
            exit_code=0,
            outcome="success",
        )
        # Same logical command → same ID
        assert rec_a.invocation_id == rec_b.invocation_id
        # Different exact argv
        assert rec_a.argv != rec_b.argv
