"""Focused tests for Phase 6C tool requirement proposals.

Covers:
  - Known source declarations (build.sbt, build.sc, .scala, .v, .vhdl, .bsv)
  - Missing runtime (generic failure, version not inferred)
  - Conflicting evidence (source says one version, invocation says another)
  - Unknown version (evidence present but no version extractable)
"""

import hashlib
import json
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.phase6_tool_requirements import (
    MAX_DIAGNOSTIC_CHARS,
    MAX_LOG_CHARS,
    MAX_SOURCE_BYTES,
    ToolRequirement,
    ToolRequirementsResult,
    analyse_failed_invocation,
    analyse_failed_invocations,
    analyse_source_declarations,
    propose_tool_requirements,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _write_file(directory: Path, name: str, content: str) -> Path:
    """Write *content* to *directory/name* and return the absolute path."""
    path = directory / name
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path.resolve()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# (a) Known source declarations
# ---------------------------------------------------------------------------


def test_build_sbt_proposes_sbt_scala_java(tmp_path):
    """A build.sbt file should propose sbt, scala, and java requirements."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        name := "my-core"
        version := "1.0"
        scalaVersion := "2.13.8"
        libraryDependencies += "chisel3" % "3.5.0"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    names = {r.tool_name for r in result.requirements}
    assert "sbt" in names
    assert "scala" in names
    assert "java" in names

    # Check version extraction
    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.status == "proposed"
    assert sbt_req.source_path == "build.sbt"
    assert sbt_req.source_hash == _sha256(tmp_path / "build.sbt")

    scala_req = next(r for r in result.requirements if r.tool_name == "scala")
    assert scala_req.version_constraint == "2.13.8"

    java_req = next(r for r in result.requirements if r.tool_name == "java")
    assert java_req.status == "proposed"


def test_build_sc_proposes_mill_scala_java(tmp_path):
    """A build.sc file should propose mill, scala, and java requirements."""
    _write_file(
        tmp_path,
        "build.sc",
        """
        import mill.define
        object core extends mill.define.Module {
            def version = "0.11.0"
        }
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sc")])

    names = {r.tool_name for r in result.requirements}
    assert "mill" in names
    assert "scala" in names
    assert "java" in names

    mill_req = next(r for r in result.requirements if r.tool_name == "mill")
    assert mill_req.status == "proposed"
    assert mill_req.version_constraint is None  # `def version` is the project version.


def test_build_sc_explicit_mill_version_is_evidence(tmp_path):
    _write_file(tmp_path, "build.sc", 'millVersion = "0.11.0"\n')
    result = analyse_source_declarations(str(tmp_path), ["build.sc"])
    assert next(r for r in result.requirements if r.tool_name == "mill").version_constraint == "0.11.0"


def test_scala_file_proposes_scala(tmp_path):
    """A .scala file should propose a scala requirement."""
    _write_file(
        tmp_path,
        "MyModule.scala",
        """
        package mycore
        class MyModule extends chisel3.Module
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "MyModule.scala")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "scala"
    assert result.requirements[0].status == "proposed"


def test_verilog_file_proposes_verilator(tmp_path):
    """A .v file should propose a verilator requirement."""
    _write_file(
        tmp_path,
        "counter.v",
        """
        module counter(input clk, output reg [7:0] q);
          always @(posedge clk) q <= q + 1;
        endmodule
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "counter.v")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "verilator"
    assert result.requirements[0].status == "proposed"


def test_vhdl_file_proposes_ghdl(tmp_path):
    """A .vhd file should propose a ghdl requirement."""
    _write_file(
        tmp_path,
        "counter.vhd",
        """
        library ieee;
        use ieee.std_logic_1164.all;
        entity counter is
          port (clk: in std_logic; q: out integer);
        end entity;
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "counter.vhd")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "ghdl"
    assert result.requirements[0].status == "proposed"


def test_bsv_file_proposes_bsc(tmp_path):
    """A .bsv file should propose a bsc requirement."""
    _write_file(
        tmp_path,
        "top.bsv",
        """
        module top();
        endmodule
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "top.bsv")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "bsc"
    assert result.requirements[0].status == "proposed"


def test_java_file_proposes_java(tmp_path):
    """A .java file should propose a java requirement."""
    _write_file(
        tmp_path,
        "Main.java",
        """
        public class Main {
            public static void main(String[] args) {}
        }
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "Main.java")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "java"
    assert result.requirements[0].status == "proposed"


def test_perl_file_proposes_perl(tmp_path):
    """A .pl file should propose a perl requirement."""
    _write_file(
        tmp_path,
        "util.pl",
        """
        #!/usr/bin/perl
        use strict;
        print "hello\\n";
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "util.pl")])

    assert len(result.requirements) == 1
    assert result.requirements[0].tool_name == "perl"
    assert result.requirements[0].status == "proposed"


def test_deduplication_across_multiple_sources(tmp_path):
    """Two build.sbt files should not produce duplicate sbt proposals."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _write_file(tmp_path / "a", "build.sbt", 'name := "a"\n')
    _write_file(tmp_path / "b", "build.sbt", 'name := "b"\n')
    a_path = str(tmp_path / "a" / "build.sbt")
    b_path = str(tmp_path / "b" / "build.sbt")

    result = analyse_source_declarations(str(tmp_path), [a_path, b_path])

    sbt_reqs = [r for r in result.requirements if r.tool_name == "sbt"]
    # Each build.sbt is a different source_path, so both should appear
    assert len(sbt_reqs) == 2
    paths = {r.source_path for r in sbt_reqs}
    assert "a/build.sbt" in paths
    assert "b/build.sbt" in paths


# ---------------------------------------------------------------------------
# (b) Missing runtime — generic failure, version NOT inferred
# ---------------------------------------------------------------------------


def test_generic_failure_no_version_inferred(tmp_path):
    """A failed invocation with 'command not found' must NOT infer a version."""
    invocation = {
        "command": "sbt",
        "argv": ["sbt", "run"],
        "raw_log": "sbt: command not found\n",
        "exit_code": 127,
        "outcome": "failure",
        "invocation_id": "inv-sbt-001",
    }
    result = analyse_failed_invocation(invocation, "sbt was not found on PATH")

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.version_constraint is None
    assert sbt_req.status == "unknown"
    assert "not inferred" in sbt_req.reason.lower()


def test_verilator_missing_no_version(tmp_path):
    """Verilator missing-command error must leave version_constraint as None."""
    invocation = {
        "command": "verilator",
        "argv": ["verilator", "--lint-only", "top.v"],
        "raw_log": "verilator: No such file or directory\n",
        "exit_code": 127,
        "outcome": "failure",
        "invocation_id": "inv-ver-001",
    }
    result = analyse_failed_invocation(invocation, "")

    ver_req = next(r for r in result.requirements if r.tool_name == "verilator")
    assert ver_req.version_constraint is None
    assert ver_req.status == "unknown"


def test_ghdl_missing_no_version(tmp_path):
    """GHDL missing-command error must leave version_constraint as None."""
    invocation = {
        "command": "ghdl",
        "argv": ["ghdl", "--analyze", "counter.vhd"],
        "raw_log": "ghdl: not found\n",
        "exit_code": 127,
        "outcome": "failure",
        "invocation_id": "inv-ghdl-001",
    }
    result = analyse_failed_invocation(invocation, "")

    ghdl_req = next(r for r in result.requirements if r.tool_name == "ghdl")
    assert ghdl_req.version_constraint is None
    assert ghdl_req.status == "unknown"


# ---------------------------------------------------------------------------
# (c) Conflicting evidence
# ---------------------------------------------------------------------------


def test_source_and_invocation_both_present(tmp_path):
    """When both source and invocation evidence exist, both should appear
    under their own source_path (file vs empty)."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        name := "core"
        scalaVersion := "2.13.8"
        libraryDependencies += "chisel3" % "3.5.0"
        """,
    )

    invocation = {
        "command": "sbt",
        "argv": ["sbt", "run"],
        "raw_log": "sbt run failed with compilation error\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-sbt-002",
    }

    result = propose_tool_requirements(
        str(tmp_path),
        [str(tmp_path / "build.sbt")],
        [invocation],
        report_invocation_id="report-001",
    )

    # Should have proposals from both source and invocation
    names = {r.tool_name for r in result.requirements}
    assert "sbt" in names
    assert "scala" in names
    assert "java" in names

    # Source-based sbt has source_path
    source_sbt = next(r for r in result.requirements if r.tool_name == "sbt" and r.source_path == "build.sbt")
    assert source_sbt.status == "proposed"

    # Invocation-based sbt has invocation_id
    inv_sbt = next(r for r in result.requirements if r.tool_name == "sbt" and r.invocation_id == "inv-sbt-002")
    assert inv_sbt.status == "proposed"


def test_conflicting_versions_source_vs_invocation(tmp_path):
    """Source says Scala 2.13.8, invocation log mentions 2.12.15 — both kept."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        scalaVersion := "2.13.8"
        """,
    )

    invocation = {
        "command": "sbt",
        "argv": ["sbt", "run"],
        "raw_log": "Error: Scala 2.12.15 is required but 2.13.8 found\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-conflict-001",
    }

    result = propose_tool_requirements(
        str(tmp_path),
        [str(tmp_path / "build.sbt")],
        [invocation],
    )

    # Both source and invocation scala proposals should exist
    scala_reqs = [r for r in result.requirements if r.tool_name == "scala"]
    assert len(scala_reqs) >= 2

    # Source-based has version 2.13.8
    source_scala = next(r for r in scala_reqs if r.source_path == "build.sbt")
    assert source_scala.version_constraint == "2.13.8"

    # Invocation-based has version 2.12.15 from log
    inv_scala = next(r for r in scala_reqs if r.invocation_id == "inv-conflict-001")
    assert inv_scala.version_constraint == "2.12.15"


# ---------------------------------------------------------------------------
# (d) Unknown version
# ---------------------------------------------------------------------------


def test_version_extracted_from_sbt_log(tmp_path):
    """When a version string is present in the log, it should be extracted."""
    invocation = {
        "command": "sbt",
        "argv": ["sbt", "run"],
        "raw_log": "[info] Loading project definition\n[info] sbt 1.6.0\n[error] compilation failed\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-ver-003",
    }
    result = analyse_failed_invocation(invocation, "")

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.version_constraint == "1.6.0"
    assert sbt_req.status == "proposed"


def test_no_version_in_log_uses_none(tmp_path):
    """When no version pattern matches, version_constraint is None but status is proposed."""
    invocation = {
        "command": "verilator",
        "argv": ["verilator", "--lint-only", "top.v"],
        "raw_log": "top.v:5: error: unexpected token\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-nover-001",
    }
    result = analyse_failed_invocation(invocation, "")

    ver_req = next(r for r in result.requirements if r.tool_name == "verilator")
    assert ver_req.version_constraint is None
    # Not "unknown" — the tool was invoked but failed for a non-missing reason
    assert ver_req.status == "proposed"


def test_mill_generic_failure_unknown(tmp_path):
    """Mill generic failure should produce unknown status with no version."""
    invocation = {
        "command": "mill",
        "argv": ["mill", "core.compile"],
        "raw_log": "mill: command not found\n",
        "exit_code": 127,
        "outcome": "failure",
        "invocation_id": "inv-mill-001",
    }
    result = analyse_failed_invocation(invocation, "")

    mill_req = next(r for r in result.requirements if r.tool_name == "mill")
    assert mill_req.version_constraint is None
    assert mill_req.status == "unknown"


def test_bsc_generic_failure_unknown(tmp_path):
    """Bluespec bsc generic failure should produce unknown status with no version."""
    invocation = {
        "command": "bsc",
        "argv": ["bsc", "-verilog", "top.bsv"],
        "raw_log": "bsc: command not found\n",
        "exit_code": 127,
        "outcome": "failure",
        "invocation_id": "inv-bsc-001",
    }
    result = analyse_failed_invocation(invocation, "")

    bsc_req = next(r for r in result.requirements if r.tool_name == "bsc")
    assert bsc_req.version_constraint is None
    assert bsc_req.status == "unknown"


# ---------------------------------------------------------------------------
# (e) Edge cases
# ---------------------------------------------------------------------------


def test_empty_source_paths_returns_empty_result(tmp_path):
    """No source files should produce an empty requirements list."""
    result = analyse_source_declarations(str(tmp_path), [])
    assert result.requirements == []
    assert isinstance(result, ToolRequirementsResult)


def test_nonexistent_source_path_ignored(tmp_path):
    """A non-existent source path should be silently skipped."""
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "does_not_exist.sbt")])
    assert result.requirements == []


def test_result_to_dict(tmp_path):
    """to_dict() should produce a JSON-serialisable structure."""
    _write_file(
        tmp_path,
        "build.sbt",
        'name := "test"\n',
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])
    data = result.to_dict()

    assert "requirements" in data
    assert "report_invocation_id" in data
    assert "diagnostic_text" in data

    # Should be JSON-serialisable
    json_str = json.dumps(data)
    assert "sbt" in json_str


def test_invocation_deduplication(tmp_path):
    """Duplicate invocations with the same invocation_id should not duplicate proposals."""
    invocation = {
        "command": "verilator",
        "argv": ["verilator", "--lint-only", "top.v"],
        "raw_log": "top.v:5: error\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-dedup-001",
    }
    result = analyse_failed_invocations([invocation, invocation], report_invocation_id="report-001")

    ver_reqs = [r for r in result.requirements if r.tool_name == "verilator"]
    assert len(ver_reqs) == 1


def test_propose_tool_requirements_merges_source_and_invocation(tmp_path):
    """propose_tool_requirements should combine both source and invocation evidence."""
    _write_file(
        tmp_path,
        "counter.v",
        "module counter(input clk); endmodule\n",
    )
    _write_file(
        tmp_path,
        "build.sbt",
        'scalaVersion := "2.13.8"\n',
    )

    invocation = {
        "command": "verilator",
        "argv": ["verilator", "--lint-only", "counter.v"],
        "raw_log": "counter.v:1: warning: unused port\n",
        "exit_code": 0,
        "outcome": "success",
        "invocation_id": "inv-merge-001",
    }

    result = propose_tool_requirements(
        str(tmp_path),
        [str(tmp_path / "counter.v"), str(tmp_path / "build.sbt")],
        [invocation],
        report_invocation_id="report-merge-001",
    )

    names = {r.tool_name for r in result.requirements}
    # Source: verilog → verilator, sbt → sbt + scala + java
    # Invocation: verilator (already from source, deduplicated)
    assert "verilator" in names
    assert "sbt" in names
    assert "scala" in names
    assert "java" in names

    assert result.report_invocation_id == "report-merge-001"


def test_java_version_from_source(tmp_path):
    """Java version comment in source should be extracted."""
    _write_file(
        tmp_path,
        "Main.java",
        """
        // Java 17
        public class Main {
            public static void main(String[] args) {}
        }
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "Main.java")])

    java_req = next(r for r in result.requirements if r.tool_name == "java")
    assert java_req.version_constraint == "17"


def test_chisel_version_does_not_set_sbt_version(tmp_path):
    """A dependency version is not evidence of the SBT version."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        libraryDependencies += "chisel3" % "3.5.0"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.version_constraint is None


def test_spinalhdl_version_does_not_set_sbt_version(tmp_path):
    """Another dependency version cannot set the SBT version."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        libraryDependencies += "spinalhdl-core" % "1.8.3"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.version_constraint is None


def test_chisel_version_in_sbt_log_does_not_set_sbt_version():
    invocation = {"command": "sbt", "argv": ["sbt", "compile"],
                  "raw_log": 'libraryDependencies += "chisel3" % "3.5.0"',
                  "outcome": "failure"}
    result = analyse_failed_invocation(invocation)
    assert next(r for r in result.requirements if r.tool_name == "sbt").version_constraint is None


def test_no_tool_detected_for_plain_text(tmp_path):
    """A plain text file should not produce any tool requirements."""
    _write_file(tmp_path, "README.txt", "This is a README\n")
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "README.txt")])
    assert result.requirements == []


def test_invocation_id_preserved(tmp_path):
    """The invocation_id from the input should be preserved in the result."""
    invocation = {
        "command": "ghdl",
        "argv": ["ghdl", "--analyze", "counter.vhd"],
        "raw_log": "Error: missing entity\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-ghdl-abc-123",
    }
    result = analyse_failed_invocation(invocation, "")

    assert result.report_invocation_id == "inv-ghdl-abc-123"
    ghdl_req = next(r for r in result.requirements if r.tool_name == "ghdl")
    assert ghdl_req.invocation_id == "inv-ghdl-abc-123"


def test_tool_requirement_to_dict(tmp_path):
    """ToolRequirement.to_dict() should return all fields."""
    req = ToolRequirement(
        tool_name="sbt",
        version_constraint="1.6.0",
        source_path="build.sbt",
        source_line=5,
        source_hash="abc123",
        invocation_id="inv-001",
        status="proposed",
        reason="build.sbt present",
    )
    d = req.to_dict()
    assert d["tool_name"] == "sbt"
    assert d["version_constraint"] == "1.6.0"
    assert d["source_path"] == "build.sbt"
    assert d["source_line"] == 5
    assert d["source_hash"] == "abc123"
    assert d["invocation_id"] == "inv-001"
    assert d["status"] == "proposed"
    assert d["reason"] == "build.sbt present"


def test_multiple_source_files_all_analysed(tmp_path):
    """Multiple source files should all be analysed independently."""
    _write_file(tmp_path, "counter.v", "module c; endmodule\n")
    _write_file(tmp_path, "counter.vhd", "entity c is end;\n")
    _write_file(tmp_path, "util.pl", "#!/usr/bin/perl\n")

    result = analyse_source_declarations(
        str(tmp_path),
        [str(tmp_path / "counter.v"), str(tmp_path / "counter.vhd"), str(tmp_path / "util.pl")],
    )

    names = {r.tool_name for r in result.requirements}
    assert "verilator" in names
    assert "ghdl" in names
    assert "perl" in names
    assert len(result.requirements) == 3


# ---------------------------------------------------------------------------
# Regression tests for Phase 6C defects
# ---------------------------------------------------------------------------


def test_sbt_version_not_inferred_from_scala_version_only(tmp_path):
    """build.sbt with only scalaVersion must NOT produce sbt version 2.13.8.

    Regression: the sbt regex previously matched "scalaVersion" via substring,
    causing sbt version_constraint to be "2.13.8" instead of None.
    """
    _write_file(
        tmp_path,
        "build.sbt",
        """
        name := "my-core"
        scalaVersion := "2.13.8"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.version_constraint is None
    assert sbt_req.status == "proposed"

    # Scala should still be extracted correctly
    scala_req = next(r for r in result.requirements if r.tool_name == "scala")
    assert scala_req.version_constraint == "2.13.8"


def test_java_version_not_inferred_from_scala_version_only(tmp_path):
    """build.sbt with only scalaVersion must NOT produce java version 2.13.8.

    Regression: the java regex previously matched "scalaVersion" via substring,
    causing java version_constraint to be "2.13.8" instead of None.
    """
    _write_file(
        tmp_path,
        "build.sbt",
        """
        name := "my-core"
        scalaVersion := "2.13.8"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    java_req = next(r for r in result.requirements if r.tool_name == "java")
    assert java_req.version_constraint is None
    assert java_req.status == "proposed"


def test_outside_root_build_sbt_rejected(tmp_path):
    """A build.sbt outside the repository root must NOT be read.

    Regression: files outside repo_root were previously accepted and proposed.
    """
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    _write_file(outside_dir, "build.sbt", 'scalaVersion := "2.13.8"\n')

    result = analyse_source_declarations(
        str(repo_root),
        [str(outside_dir / "build.sbt")],
    )

    assert result.requirements == []


def test_symlinked_build_sbt_rejected(tmp_path):
    """A symlinked build.sbt must NOT be read (symlink safety)."""
    _write_file(tmp_path, "real_build.sbt", 'scalaVersion := "2.13.8"\n')
    symlink_path = tmp_path / "build.sbt"
    symlink_path.symlink_to(tmp_path / "real_build.sbt")

    result = analyse_source_declarations(str(tmp_path), [str(symlink_path)])

    assert result.requirements == []


def test_ghdl_invocation_no_scala_leak(tmp_path):
    """A failed GHDL log mentioning Scala must NOT produce GHDL version.

    Regression: the extraction function previously checked all patterns
    regardless of tool, so "Scala 2.13.8" in a GHDL log became GHDL version.
    """
    invocation = {
        "command": "ghdl",
        "argv": ["ghdl", "--analyze", "counter.vhd"],
        "raw_log": "ghdl: compilation failed\nError: Scala 2.13.8 required\n",
        "exit_code": 1,
        "outcome": "failure",
        "invocation_id": "inv-ghdl-001",
    }
    result = analyse_failed_invocation(invocation, "")

    ghdl_req = next(r for r in result.requirements if r.tool_name == "ghdl")
    assert ghdl_req.version_constraint is None
    # Non-missing failure: status is "proposed" (tool was invoked, just failed)
    assert ghdl_req.status == "proposed"


def test_ghdl_version_extracted_from_actual_ghdl_log(tmp_path):
    """Legitimate GHDL version from actual GHDL output should still be extracted."""
    invocation = {
        "command": "ghdl",
        "argv": ["ghdl", "--version"],
        "raw_log": "GHDL 0.37.0 (git v0.37.0-13-g0a1b2c3)\n",
        "exit_code": 0,
        "outcome": "success",
        "invocation_id": "inv-ghdl-ver",
    }
    result = analyse_failed_invocation(invocation, "")

    ghdl_req = next(r for r in result.requirements if r.tool_name == "ghdl")
    assert ghdl_req.version_constraint == "0.37.0"
    assert ghdl_req.status == "proposed"


def test_source_backed_scala_declaration_preserved(tmp_path):
    """Legitimate scalaVersion in build.sbt must still produce Scala requirement."""
    _write_file(
        tmp_path,
        "build.sbt",
        """
        name := "core"
        scalaVersion := "3.3.0"
        libraryDependencies += "chisel3" % "3.5.0"
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "build.sbt")])

    scala_req = next(r for r in result.requirements if r.tool_name == "scala")
    assert scala_req.version_constraint == "3.3.0"
    assert scala_req.source_line is None  # source_line not tracked for build files
    assert scala_req.source_hash is not None  # SHA-256 present


def test_source_backed_sbt_declaration_preserved(tmp_path):
    """Legitimate sbt version declaration must still produce SBT requirement."""
    (tmp_path / "project").mkdir()
    _write_file(
        tmp_path / "project",
        "build.properties",
        "sbt.version=1.9.6\n",
    )
    _write_file(
        tmp_path,
        "build.sbt",
        'name := "project"\n',
    )
    result = analyse_source_declarations(
        str(tmp_path),
        [str(tmp_path / "build.sbt")],
    )

    sbt_req = next(r for r in result.requirements if r.tool_name == "sbt")
    assert sbt_req.status == "proposed"
    assert sbt_req.source_hash is not None


def test_build_properties_version_requires_file_evidence(tmp_path):
    (tmp_path / "project").mkdir()
    _write_file(tmp_path / "project", "build.properties", "sbt.version=1.9.6\n")
    result = analyse_source_declarations(str(tmp_path), ["project/build.properties"])
    assert result.requirements[0].version_constraint == "1.9.6"
    assert result.requirements[0].source_path == "project/build.properties"


def test_relative_source_is_root_anchored(tmp_path, monkeypatch):
    _write_file(tmp_path, "build.sbt", 'scalaVersion := "3.3.0"\n')
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    result = analyse_source_declarations(str(tmp_path), ["build.sbt"])
    assert {r.source_path for r in result.requirements} == {"build.sbt"}
    assert next(r for r in result.requirements if r.tool_name == "scala").version_constraint == "3.3.0"


def test_parent_and_symlinked_directory_paths_rejected(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_file(tmp_path, "build.sbt", 'scalaVersion := "3.3.0"\n')
    (repo / "linked").symlink_to(tmp_path, target_is_directory=True)
    assert analyse_source_declarations(str(repo), ["../build.sbt"]).requirements == []
    assert analyse_source_declarations(str(repo), ["linked/build.sbt"]).requirements == []


def test_oversized_source_has_no_version_proof(tmp_path):
    (tmp_path / "build.sbt").write_bytes(b'sbt 1.9.6\n' + b' ' * MAX_SOURCE_BYTES)
    result = analyse_source_declarations(str(tmp_path), ["build.sbt"])
    assert all(r.version_constraint is None and r.status == "unsupported" for r in result.requirements)


@pytest.mark.parametrize("field,limit", [("raw_log", MAX_LOG_CHARS), ("diagnostic", MAX_DIAGNOSTIC_CHARS)])
def test_oversized_invocation_text_has_no_version_proof(field, limit):
    invocation = {"command": "ghdl", "argv": ["ghdl", "--version"],
                  "raw_log": "GHDL 0.37.0", "outcome": "failure"}
    diagnostic = ""
    if field == "raw_log":
        invocation["raw_log"] += " " * limit
    else:
        diagnostic = "GHDL 0.37.0" + " " * limit
    result = analyse_failed_invocation(invocation, diagnostic)
    assert result.requirements[0].version_constraint is None
    assert result.requirements[0].status == "unknown"
    assert len(result.diagnostic_text or "") <= MAX_DIAGNOSTIC_CHARS


def test_diagnostic_name_cannot_change_invoked_tool():
    invocation = {"command": "ghdl", "argv": ["ghdl", "-a", "unit.vhd"],
                  "raw_log": "compilation failed", "outcome": "failure"}
    result = analyse_failed_invocation(invocation, "verilator 5.006 failed")
    assert [r.tool_name for r in result.requirements] == ["ghdl"]
    assert result.requirements[0].version_constraint is None


def test_source_backed_java_declaration_preserved(tmp_path):
    """Legitimate Java version comment in source must still be extracted."""
    _write_file(
        tmp_path,
        "Main.java",
        """
        // Java 21
        public class Main {}
        """,
    )
    result = analyse_source_declarations(str(tmp_path), [str(tmp_path / "Main.java")])

    java_req = next(r for r in result.requirements if r.tool_name == "java")
    assert java_req.version_constraint == "21"
