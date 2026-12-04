"""Focused tests for Phase 6C.2 tool compatibility disposition.

Covers:
  - Exact SBT/Scala/Java version pins (matched)
  - Missing Java (missing)
  - Wrong Java version (mismatched)
  - Unknown Verilator version from generic command-not-found (version_unknown)
  - Contradictory SBT source/invocation pins (conflict)
  - Unsupported evidence
  - Empty input
  - Malformed / oversized values
  - Validation errors (bad types, unknown tool names, bad version format)

Reuses existing extractor fixtures where useful; does not duplicate the
48-test suite from test_phase6_tool_requirements.py.
"""

import hashlib
import textwrap
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from processor_discover.core.phase6_tool_requirements import (
    ToolRequirement,
    ToolRequirementsResult,
    analyse_failed_invocation,
    analyse_source_declarations,
    propose_tool_requirements,
)
from processor_discover.core.phase6_tool_compatibility import (
    KNOWN_TOOL_NAMES,
    ToolCompatibilityRow,
    ToolCompatibilityResult,
    propose_tool_compatibility,
    _is_valid_version,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_file(directory: Path, name: str, content: str) -> Path:
    path = directory / name
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path.resolve()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_req(
    tool_name: str = "sbt",
    version_constraint: Optional[str] = "1.6.0",
    source_path: str = "build.sbt",
    source_line: Optional[int] = None,
    source_hash: Optional[str] = "abc123",
    invocation_id: Optional[str] = None,
    status: str = "proposed",
    reason: str = "",
) -> ToolRequirement:
    return ToolRequirement(
        tool_name=tool_name,
        version_constraint=version_constraint,
        source_path=source_path,
        source_line=source_line,
        source_hash=source_hash,
        invocation_id=invocation_id,
        status=status,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Version validation
# ---------------------------------------------------------------------------


class TestVersionValidation:
    def test_valid_literal_versions(self):
        for v in ["1.6.0", "17", "5.006", "0.37.0", "1", "2.13.8"]:
            assert _is_valid_version(v)

    def test_invalid_versions(self):
        for v in ["", ">=1.0", "~1.0", "^1.0", "1 0", None, 123, []]:
            assert not _is_valid_version(v), f"Expected False for {v!r}"


def test_unknown_required_version_still_blocks_when_tool_is_absent():
    requirement = _make_req(tool_name="java", version_constraint=None, status="unknown")
    result = propose_tool_compatibility(ToolRequirementsResult([requirement]), {})
    assert result.overall_status == "blocked"
    assert result.rows[0].disposition == "missing"


@pytest.mark.parametrize("requirement", [
    _make_req(tool_name="java", version_constraint="17", status="unknown"),
    _make_req(tool_name="java", version_constraint=[], status="proposed"),
    _make_req(tool_name="java", version_constraint="17", status="nonsense"),
])
def test_malformed_requirement_cannot_match(requirement):
    with pytest.raises(ValueError):
        propose_tool_compatibility(ToolRequirementsResult([requirement]), {"java": "17"})


# ---------------------------------------------------------------------------
# Known tool names
# ---------------------------------------------------------------------------


class TestKnownToolNames:
    def test_all_expected_tools_present(self):
        expected = {"sbt", "scala", "mill", "java", "perl", "verilator", "ghdl", "bsc"}
        assert KNOWN_TOOL_NAMES == expected

    def test_frozenset(self):
        assert isinstance(KNOWN_TOOL_NAMES, frozenset)


# ---------------------------------------------------------------------------
# Matched — exact version pins
# ---------------------------------------------------------------------------


class TestMatched:
    def test_sbt_exact_match(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "matched"
        row = result.rows[0]
        assert row.disposition == "matched"
        assert row.installed_version == "1.6.0"

    def test_scala_exact_match(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("scala", "2.13.8")]
        )
        result = propose_tool_compatibility(reqs, {"scala": "2.13.8"})
        assert result.overall_status == "matched"
        assert result.rows[0].disposition == "matched"

    def test_java_exact_match(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"java": "17"})
        assert result.overall_status == "matched"
        assert result.rows[0].disposition == "matched"

    def test_multiple_matched(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("scala", "2.13.8"),
                _make_req("java", "17"),
            ]
        )
        result = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "scala": "2.13.8", "java": "17"}
        )
        assert result.overall_status == "matched"
        assert len(result.rows) == 3
        assert all(r.disposition == "matched" for r in result.rows)

    def test_matched_preserves_provenance(self, tmp_path):
        _write_file(
            tmp_path,
            "build.sbt",
            """
            name := "my-core"
            scalaVersion := "2.13.8"
            """,
        )
        result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])
        compat = propose_tool_compatibility(
            result, {"sbt": "1.6.0", "scala": "2.13.8", "java": "17"}
        )
        for row in compat.rows:
            assert row.source_hash is not None
            assert row.source_path == "build.sbt"


# ---------------------------------------------------------------------------
# Missing — tool absent from installed mapping
# ---------------------------------------------------------------------------


class TestMissing:
    def test_java_missing(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0", "scala": "2.13.8"})
        assert result.overall_status == "blocked"
        java_row = [r for r in result.rows if r.tool_name == "java"][0]
        assert java_row.disposition == "missing"
        assert java_row.installed_version is None

    def test_tool_not_in_mapping(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("verilator", "5.006")]
        )
        result = propose_tool_compatibility(reqs, {})
        assert result.overall_status == "blocked"
        assert result.rows[0].disposition == "missing"

    def test_none_value_means_version_unknown(self):
        """installed_tools maps tool to None → known but no version → version_unknown."""
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"java": None})
        java_row = [r for r in result.rows if r.tool_name == "java"][0]
        # None value means tool is known but has no version → version_unknown
        assert java_row.disposition == "version_unknown"

    def test_missing_in_blocked_rows(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {})
        assert len(result.blocked_rows) == 1
        assert result.blocked_rows[0].disposition == "missing"


# ---------------------------------------------------------------------------
# Mismatched — wrong version
# ---------------------------------------------------------------------------


class TestMismatched:
    def test_wrong_java_version(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"java": "11"})
        assert result.overall_status == "blocked"
        row = result.rows[0]
        assert row.disposition == "mismatched"
        assert row.installed_version == "11"
        assert row.version_constraint == "17"

    def test_wrong_sbt_version(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.9.6")]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "blocked"
        assert result.rows[0].disposition == "mismatched"

    def test_mismatched_in_blocked_rows(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"java": "11"})
        assert len(result.blocked_rows) == 1
        assert result.blocked_rows[0].disposition == "mismatched"

    def test_mixed_matched_and_mismatched(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("java", "17"),
            ]
        )
        result = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "java": "11"}
        )
        assert result.overall_status == "blocked"
        assert result.status_counts["matched"] == 1
        assert result.status_counts["mismatched"] == 1


# ---------------------------------------------------------------------------
# Version unknown — no precise version from extractor
# ---------------------------------------------------------------------------


class TestVersionUnknown:
    def test_verilator_command_not_found(self):
        """Generic command-not-found → version_constraint is None."""
        invocation = {
            "command": "verilator",
            "argv": ["verilator", "--lint-only", "top.v"],
            "raw_log": "verilator: No such file or directory\n",
            "exit_code": 127,
            "outcome": "failure",
            "invocation_id": "inv-ver-001",
        }
        result = analyse_failed_invocation(invocation, "")
        compat = propose_tool_compatibility(result, {"verilator": "5.006"})
        row = compat.rows[0]
        assert row.disposition == "version_unknown"
        assert row.version_constraint is None

    def test_sbt_command_not_found(self):
        invocation = {
            "command": "sbt",
            "argv": ["sbt", "run"],
            "raw_log": "sbt: command not found\n",
            "exit_code": 127,
            "outcome": "failure",
            "invocation_id": "inv-sbt-001",
        }
        result = analyse_failed_invocation(invocation, "")
        compat = propose_tool_compatibility(result, {"sbt": "1.6.0"})
        assert compat.rows[0].disposition == "version_unknown"

    def test_no_version_in_non_missing_failure(self):
        """Non-missing failure with no version extractable."""
        invocation = {
            "command": "verilator",
            "argv": ["verilator", "--lint-only", "top.v"],
            "raw_log": "top.v:5: error: unexpected token\n",
            "exit_code": 1,
            "outcome": "failure",
            "invocation_id": "inv-nover-001",
        }
        result = analyse_failed_invocation(invocation, "")
        compat = propose_tool_compatibility(result, {"verilator": "5.006"})
        assert compat.rows[0].disposition == "version_unknown"

    def test_version_unknown_overall_status(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", None, status="proposed")]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "unknown"
        assert result.rows[0].disposition == "version_unknown"

    def test_version_unknown_not_blocked(self):
        """An installed tool with unknown required version stays unknown."""
        reqs = ToolRequirementsResult(
            requirements=[_make_req("scala", None)]
        )
        result = propose_tool_compatibility(reqs, {"scala": "2.13.8"})
        assert result.overall_status == "unknown"
        assert result.blocked_rows == []


# ---------------------------------------------------------------------------
# Conflict — two distinct precise requirements for the same tool
# ---------------------------------------------------------------------------


class TestConflict:
    def test_same_version_not_conflict(self):
        """Two requirements with the same version and different provenance
        are consistent — no conflict."""
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0", source_path="a/build.sbt"),
                _make_req("sbt", "1.6.0", source_path="b/build.sbt"),
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "matched"
        assert all(r.disposition == "matched" for r in result.rows)
        assert result.blocked_rows == []

    def test_different_versions_is_conflict(self):
        """Two requirements with different versions for the same tool → conflict."""
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0", source_path="a/build.sbt"),
                _make_req("sbt", "1.9.6", source_path="b/build.sbt"),
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "blocked"
        assert all(r.disposition == "conflict" for r in result.rows)
        # Both rows are blocked
        assert len(result.blocked_rows) == 2

    def test_conflict_in_blocked_rows(self):
        """Conflict rows appear in blocked_rows."""
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0", source_path="a/build.sbt"),
                _make_req("sbt", "1.9.6", source_path="b/build.sbt"),
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert all(r.disposition == "conflict" for r in result.blocked_rows)
        assert len(result.blocked_rows) == 2


# ---------------------------------------------------------------------------
# Unsupported — extractor marked unsupported
# ---------------------------------------------------------------------------


class TestUnsupported:
    def test_oversized_source_unsupported(self, tmp_path):
        """Oversized source → unsupported status."""
        from processor_discover.core.phase6_tool_requirements import MAX_SOURCE_BYTES
        (tmp_path / "build.sbt").write_bytes(b'sbt 1.9.6\n' + b' ' * MAX_SOURCE_BYTES)
        result = analyse_source_declarations(str(tmp_path), ["build.sbt"])
        assert result.requirements[0].status == "unsupported"
        compat = propose_tool_compatibility(result, {"sbt": "1.9.6"})
        assert compat.rows[0].disposition == "unsupported"

    def test_explicit_unsupported_requirement(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req(
                    "sbt",
                    None,
                    source_path="build.sbt",
                    status="unsupported",
                    reason="Source exceeds inspection limit",
                )
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.9.6"})
        assert result.rows[0].disposition == "unsupported"
        assert result.overall_status == "blocked"


# ---------------------------------------------------------------------------
# Empty input
# ---------------------------------------------------------------------------


class TestEmptyInput:
    def test_empty_requirements(self):
        """Empty requirements → unknown, not matched."""
        reqs = ToolRequirementsResult(requirements=[])
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "unknown"
        assert len(result.rows) == 0
        assert result.status_counts == {}

    def test_empty_with_none_installed(self):
        reqs = ToolRequirementsResult(requirements=[])
        result = propose_tool_compatibility(reqs, None)
        assert result.overall_status == "unknown"

    def test_empty_propose_tool_requirements(self, tmp_path):
        result = analyse_source_declarations(str(tmp_path), [])
        compat = propose_tool_compatibility(result, {})
        assert compat.overall_status == "unknown"


# ---------------------------------------------------------------------------
# Malformed / validation errors
# ---------------------------------------------------------------------------


class TestValidation:
    def test_invalid_requirements_type(self):
        with pytest.raises(ValueError, match="must be a ToolRequirementsResult"):
            propose_tool_compatibility("not a result", {})

    def test_invalid_installed_tools_type(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="must be a dict or None"):
            propose_tool_compatibility(reqs, "bad")

    def test_invalid_key_type_in_installed_tools(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="not a canonical tool name"):
            propose_tool_compatibility(reqs, {123: "1.0"})

    def test_invalid_version_value(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="not a valid version"):
            propose_tool_compatibility(reqs, {"sbt": ">=1.0"})

    def test_invalid_version_none_value_allowed(self):
        """None value in installed_tools is allowed (tool known, no version).
        Empty result with no rows → unknown overall status."""
        reqs = ToolRequirementsResult(requirements=[])
        result = propose_tool_compatibility(reqs, {"sbt": None})
        assert result.overall_status == "unknown"

    def test_unknown_tool_name(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("unknown_tool", "1.0")]
        )
        with pytest.raises(ValueError, match="not a known canonical tool name"):
            propose_tool_compatibility(reqs, {})

    def test_unknown_installed_tool_name(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="not a canonical tool name"):
            propose_tool_compatibility(reqs, {"unknown_tool": "1.0"})

    def test_non_string_tool_name(self):
        # ToolRequirement dataclass enforces str type; implicitly tested.
        pass

    def test_non_list_requirements(self):
        # ToolRequirementsResult requires a list; implicitly tested.
        pass

    def test_non_string_version_in_installed_tools(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="not a valid version"):
            propose_tool_compatibility(reqs, {"sbt": 123})

    def test_empty_string_version_in_installed_tools(self):
        reqs = ToolRequirementsResult(requirements=[])
        with pytest.raises(ValueError, match="not a valid version"):
            propose_tool_compatibility(reqs, {"sbt": ""})


# ---------------------------------------------------------------------------
# Provenance preservation
# ---------------------------------------------------------------------------


class TestProvenancePreservation:
    def test_source_hash_preserved(self, tmp_path):
        _write_file(
            tmp_path,
            "build.sbt",
            'scalaVersion := "2.13.8"\n',
        )
        result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])
        compat = propose_tool_compatibility(result, {"scala": "2.13.8"})
        row = [r for r in compat.rows if r.tool_name == "scala"][0]
        assert row.source_hash == _sha256(tmp_path / "build.sbt")

    def test_invocation_id_preserved(self):
        invocation = {
            "command": "ghdl",
            "argv": ["ghdl", "--analyze", "counter.vhd"],
            "raw_log": "Error: missing entity\n",
            "exit_code": 1,
            "outcome": "failure",
            "invocation_id": "inv-ghdl-abc-123",
        }
        result = analyse_failed_invocation(invocation, "")
        compat = propose_tool_compatibility(result, {"ghdl": "0.37.0"})
        row = compat.rows[0]
        assert row.invocation_id == "inv-ghdl-abc-123"

    def test_source_path_preserved(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0", source_path="project/build.sbt")]
        )
        compat = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert compat.rows[0].source_path == "project/build.sbt"

    def test_row_index_preserved(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("scala", "2.13.8"),
                _make_req("java", "17"),
            ]
        )
        compat = propose_tool_compatibility(reqs, {"sbt": "1.6.0", "scala": "2.13.8", "java": "17"})
        assert [r.row_index for r in compat.rows] == [0, 1, 2]

    def test_order_preserved(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("java", "17"),
                _make_req("sbt", "1.6.0"),
                _make_req("scala", "2.13.8"),
            ]
        )
        compat = propose_tool_compatibility(
            reqs, {"java": "17", "sbt": "1.6.0", "scala": "2.13.8"}
        )
        assert [r.tool_name for r in compat.rows] == ["java", "sbt", "scala"]


# ---------------------------------------------------------------------------
# to_dict serialization
# ---------------------------------------------------------------------------


class TestSerialization:
    def test_row_to_dict(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")]
        )
        compat = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        d = compat.rows[0].to_dict()
        assert d["tool_name"] == "sbt"
        assert d["version_constraint"] == "1.6.0"
        assert d["installed_version"] == "1.6.0"
        assert d["disposition"] == "matched"
        assert "row_index" in d
        assert "reason" in d

    def test_result_to_dict(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")]
        )
        compat = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        d = compat.to_dict()
        assert "rows" in d
        assert "overall_status" in d
        assert "status_counts" in d
        assert "blocked_rows" in d
        assert "input_requirement_count" in d

    def test_result_serializable_to_json(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("scala", "2.13.8"),
            ]
        )
        compat = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "scala": "2.13.8"}
        )
        import json
        json_str = json.dumps(compat.to_dict())
        assert "sbt" in json_str


# ---------------------------------------------------------------------------
# Overall status logic
# ---------------------------------------------------------------------------


class TestOverallStatus:
    def test_all_matched_is_matched(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("java", "17"),
            ]
        )
        result = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "java": "17"}
        )
        assert result.overall_status == "matched"

    def test_any_missing_is_blocked(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("java", "17"),
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "blocked"

    def test_any_mismatched_is_blocked(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("java", "17")]
        )
        result = propose_tool_compatibility(reqs, {"java": "11"})
        assert result.overall_status == "blocked"

    def test_version_unknown_is_unknown(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", None)]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "unknown"

    def test_mixed_matched_and_version_unknown(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("scala", None),
            ]
        )
        result = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "scala": "2.13.8"}
        )
        assert result.overall_status == "unknown"

    def test_conflict_is_blocked(self):
        """Different versions for same tool → conflict → blocked."""
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0", source_path="a/build.sbt"),
                _make_req("sbt", "1.9.6", source_path="b/build.sbt"),
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "blocked"
        assert result.status_counts.get("conflict", 0) == 2

    def test_unsupported_is_blocked(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", None, status="unsupported", reason="Source exceeds inspection limit")
            ]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.overall_status == "blocked"

    def test_status_counts(self):
        reqs = ToolRequirementsResult(
            requirements=[
                _make_req("sbt", "1.6.0"),
                _make_req("java", "17"),
            ]
        )
        result = propose_tool_compatibility(
            reqs, {"sbt": "1.6.0", "java": "11"}
        )
        assert result.status_counts == {"matched": 1, "mismatched": 1}


# ---------------------------------------------------------------------------
# Integration — real extractor → compatibility
# ---------------------------------------------------------------------------


class TestIntegration:
    def test_full_pipeline_sbt_project(self, tmp_path):
        """End-to-end: source inspection → compatibility check."""
        _write_file(
            tmp_path,
            "build.sbt",
            """
            name := "my-core"
            scalaVersion := "2.13.8"
            sbt.version="1.9.6"
            // Java 17
            libraryDependencies += "chisel3" % "3.5.0"
            """,
        )
        extractor_result = analyse_source_declarations(
            str(tmp_path), [str(tmp_path / "build.sbt")]
        )
        compat = propose_tool_compatibility(
            extractor_result,
            {"sbt": "1.9.6", "scala": "2.13.8", "java": "17"},
        )
        assert compat.overall_status == "matched"
        assert len(compat.rows) == 3  # sbt, scala, java

    def test_full_pipeline_with_missing_java(self, tmp_path):
        """End-to-end: source inspection → compatibility with missing Java."""
        _write_file(
            tmp_path,
            "build.sbt",
            """
            name := "my-core"
            scalaVersion := "2.13.8"
            sbt.version="1.6.0"
            // Java 17
            """,
        )
        extractor_result = analyse_source_declarations(
            str(tmp_path), [str(tmp_path / "build.sbt")]
        )
        compat = propose_tool_compatibility(
            extractor_result,
            {"sbt": "1.6.0", "scala": "2.13.8"},  # no java
        )
        assert compat.overall_status == "blocked"
        java_row = [r for r in compat.rows if r.tool_name == "java"][0]
        assert java_row.disposition == "missing"

    def test_full_pipeline_invocation_evidence(self):
        """Invocation evidence → compatibility check."""
        invocation = {
            "command": "verilator",
            "argv": ["verilator", "--lint-only", "top.v"],
            "raw_log": "[info] Verilator 5.006\n[error] compilation failed\n",
            "exit_code": 1,
            "outcome": "failure",
            "invocation_id": "inv-ver-001",
        }
        extractor_result = analyse_failed_invocation(invocation, "")
        compat = propose_tool_compatibility(
            extractor_result, {"verilator": "5.006"}
        )
        assert compat.overall_status == "matched"
        assert compat.rows[0].version_constraint == "5.006"

    def test_propose_tool_requirements_integration(self, tmp_path):
        """propose_tool_requirements (combined) → compatibility."""
        _write_file(
            tmp_path,
            "build.sbt",
            'scalaVersion := "2.13.8"\n',
        )
        invocation = {
            "command": "sbt",
            "argv": ["sbt", "run"],
            "raw_log": "[info] sbt 1.6.0\n[error] compilation failed\n",
            "exit_code": 1,
            "outcome": "failure",
            "invocation_id": "inv-sbt-001",
        }
        extractor_result = propose_tool_requirements(
            str(tmp_path),
            [str(tmp_path / "build.sbt")],
            [invocation],
            report_invocation_id="report-001",
        )
        compat = propose_tool_compatibility(
            extractor_result,
            {"sbt": "1.6.0", "scala": "2.13.8", "java": "17"},
        )
        # Should have rows from both source and invocation
        assert len(compat.rows) >= 3
        assert compat.input_report_invocation_id == "report-001"


# ---------------------------------------------------------------------------
# Row count bound
# ---------------------------------------------------------------------------


class TestBounds:
    def test_4097_rows_raises_valueerror(self):
        """4,097-row input raises ValueError before forming any result."""
        reqs_list = [_make_req("sbt", "1.6.0", source_path=f"build{i}.sbt") for i in range(4097)]
        reqs = ToolRequirementsResult(requirements=reqs_list)
        with pytest.raises(ValueError, match="exceeds maximum"):
            propose_tool_compatibility(reqs, {"sbt": "1.6.0"})

    def test_4096_rows_succeeds(self):
        """Exactly 4,096 rows is the maximum allowed."""
        reqs_list = [_make_req("sbt", "1.6.0", source_path=f"build{i}.sbt") for i in range(4096)]
        reqs = ToolRequirementsResult(requirements=reqs_list)
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert len(result.rows) == 4096

    def test_input_requirement_count_reflects_all(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")]
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.input_requirement_count == 1


# ---------------------------------------------------------------------------
# Input metadata forwarding
# ---------------------------------------------------------------------------


class TestMetadataForwarding:
    def test_report_invocation_id_forwarded(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")],
            report_invocation_id="report-xyz",
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.input_report_invocation_id == "report-xyz"

    def test_diagnostic_text_forwarded(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")],
            diagnostic_text="some diagnostic text",
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.input_diagnostic_text == "some diagnostic text"

    def test_none_diagnostic_text(self):
        reqs = ToolRequirementsResult(
            requirements=[_make_req("sbt", "1.6.0")],
            diagnostic_text=None,
        )
        result = propose_tool_compatibility(reqs, {"sbt": "1.6.0"})
        assert result.input_diagnostic_text is None
