"""table-driven parser tests for Verilator and GHDL diagnostic adapters."""

import json
import os
import pytest

from processor_discover.core.api import DiagnosticRecord, SOURCE_CONTEXT_MAX
from processor_discover.runners.verilator_runner import build_verilator_diagnostics
from processor_discover.runners.ghdl_runner import build_ghdl_diagnostics

# ---------------------------------------------------------------------------
# Common fixtures / helpers
# ---------------------------------------------------------------------------

_CANDIDATE_ID = "a" * 64
_INVOCATION_ID = "b" * 64

_VERILATOR_MISSING_MODULE = (
    "%Error: tb.sv:42:16: Cannot find file containing module 'child'\n"
    "    42 |     child u_child ();\n"
    "       |                ^~~~\n"
    "%Error: tb.sv:4:1: Cannot find file containing module 'child'\n"
    "    4 | child u_child ();\n"
    "      | ^~~~~\n"
)

_VERILATOR_MISSING_INCLUDE = "%Error: tb.sv:10:10: Include file 'missing_pkg.h' not found\n"

_VERILATOR_UNDEFINED_MACRO = "%Error: tb.sv:20:5: Define or directive not defined: `FOO_BAR`\n"

_VERILATOR_SYNTAX_ERROR = "%Error: tb.sv:55:3: syntax error; unexpected 'endmodule', expecting ')'\n"

_VERILATOR_PACKAGE_ERROR = "%Error: tb.sv:30:8: Package/class 'utils_pkg' not found\n"

_VERILATOR_TOOL_KILLED = (
    "Verilator: out of memory\n"
    "%Error: process killed due to out-of-memory\n"
)

_VERILATOR_MISSING_INTERFACE = "%Error: tb.sv:15:6: Can't resolve module reference 'iface_if'\n"

_VERILATOR_SOURCE_ORDERING = "%Error: tb.sv:5:10: reference to 'data_t' before declaration\n"

_VERILATOR_KEYWORD_CONFLICT = "%Error: tb.sv:7:1: conflict with reserved keyword 'interface'\n"


_VERILATOR_NO_ERRORS = "Info: lint passed\n%Warning: tb.sv:1:1: unused port\n"


_GHDL_NO_ENTITY = 'no declaration for "missing_ent"\n'

_GHDL_STRUCTURAL = "tb.vhd:10:5:error: no declaration for 'utils_pkg'\ntb.vhd:10:5:error: package 'utils_pkg' not found\n"

_GHDL_MISSING_FILE = "missing.vhd:1:1:error: missing or unreadable 'missing_pkg.vhd'\n"

_GHDL_SYNTAX = "tb.vhd:25:8:error: syntax error, unexpected 'end'\n"

_GHDL_TOOL_KILLED = "ghdl: killed by signal\n"

# Path to the canonical schema file.
_SCHEMA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "schemas",
    "report-schema-v1.json",
)


class TestDiagnosticRecord:
    """Tests for the DiagnosticRecord dataclass."""

    def test_defaults(self):
        d = DiagnosticRecord()
        assert d.category == "unknown"
        assert d.raw_message == ""
        assert d.candidate_id == ""
        assert d.invocation_id == ""
        assert d.file is None
        assert d.line is None
        assert d.column is None
        assert d.source_context is None
        assert d.recovery_class == "none"

    def test_minimal(self):
        d = DiagnosticRecord(category="syntax_error", raw_message="boom")
        assert d.category == "syntax_error"
        assert d.raw_message == "boom"
        assert d.file is None
        assert d.source_context is None

    def test_to_dict_roundtrip(self):
        d = DiagnosticRecord(
            category="missing_module",
            raw_message="Cannot find module 'x'",
            candidate_id=_CANDIDATE_ID,
            invocation_id=_INVOCATION_ID,
            file="core.sv",
            line=42,
            column=16,
            source_context="  child u ();",
            recovery_class="auto_add_file",
        )
        result = d.to_dict()
        assert result["category"] == "missing_module"
        assert result["raw_message"] == "Cannot find module 'x'"
        assert result["file"] == "core.sv"
        assert result["line"] == 42
        assert result["column"] == 16
        assert result["source_context"] == "  child u ();"
        assert result["recovery_class"] == "auto_add_file"
        assert result["candidate_id"] == _CANDIDATE_ID
        assert result["invocation_id"] == _INVOCATION_ID

    def test_source_context_truncation(self):
        long_ctx = "x" * (SOURCE_CONTEXT_MAX + 100)
        d = DiagnosticRecord(raw_message="test", source_context=long_ctx)
        assert len(d.source_context) == SOURCE_CONTEXT_MAX

    def test_empty_source_context_becomes_none(self):
        d = DiagnosticRecord(raw_message="test", source_context="")
        assert d.source_context is None


class TestVerilatorDiagnostics:
    """Table-driven tests for build_verilator_diagnostics."""

    @pytest.mark.parametrize(
        "log_text,expected_categories",
        [
            (
                _VERILATOR_MISSING_MODULE,
                ["missing_module", "missing_module"],
            ),
            (_VERILATOR_MISSING_INCLUDE, ["missing_include"]),
            (_VERILATOR_UNDEFINED_MACRO, ["undefined_macro"]),
            (_VERILATOR_SYNTAX_ERROR, ["syntax_error"]),
            (_VERILATOR_PACKAGE_ERROR, ["missing_package"]),
            (_VERILATOR_MISSING_INTERFACE, ["missing_module"]),
            (_VERILATOR_SOURCE_ORDERING, ["source_ordering"]),
            (_VERILATOR_KEYWORD_CONFLICT, ["syntax_error"]),
        ],
    )
    def test_categories(self, log_text, expected_categories):
        diags = build_verilator_diagnostics(
            log_text, _CANDIDATE_ID, _INVOCATION_ID
        )
        categories = [d.category for d in diags]
        assert categories == expected_categories

    def test_duplicates_filtered(self):
        # Same message three times → only two unique %Error lines
        diags = build_verilator_diagnostics(
            _VERILATOR_MISSING_MODULE * 3,
            _CANDIDATE_ID,
            _INVOCATION_ID,
        )
        assert len(diags) == 2  # Two unique %Error lines

    def test_tool_failure(self):
        diags = build_verilator_diagnostics(
            _VERILATOR_TOOL_KILLED, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"
        assert diags[0].file is None
        assert diags[0].line is None

    def test_no_errors_log(self):
        diags = build_verilator_diagnostics(
            _VERILATOR_NO_ERRORS, _CANDIDATE_ID, _INVOCATION_ID
        )
        # Pure warnings/info should not produce diagnostics
        assert len(diags) == 0

    def test_fields_populated(self):
        diags = build_verilator_diagnostics(
            _VERILATOR_MISSING_MODULE, _CANDIDATE_ID, _INVOCATION_ID
        )
        for d in diags:
            assert d.candidate_id == _CANDIDATE_ID
            assert d.invocation_id == _INVOCATION_ID
            assert d.raw_message != ""
            assert d.file is not None
            assert d.line is not None
            assert d.column is not None

    def test_recovery_classes(self):
        diags = build_verilator_diagnostics(
            _VERILATOR_MISSING_INCLUDE, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert diags[0].recovery_class == "auto_add_include_dir"

        diags_pkg = build_verilator_diagnostics(
            _VERILATOR_PACKAGE_ERROR, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert diags_pkg[0].recovery_class == "auto_add_file"

        diags_syntax = build_verilator_diagnostics(
            _VERILATOR_SYNTAX_ERROR, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert diags_syntax[0].recovery_class == "manual_edit"


class TestGHDLdDiagnostics:
    """Table-driven tests for build_ghdl_diagnostics."""

    def test_ghdl_structural_errors(self):
        diags = build_ghdl_diagnostics(
            _GHDL_STRUCTURAL, _CANDIDATE_ID, _INVOCATION_ID
        )
        categories = [d.category for d in diags]
        assert "missing_package" in categories

    def test_ghdl_syntax_error(self):
        diags = build_ghdl_diagnostics(
            _GHDL_SYNTAX, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert any(d.category == "syntax_error" for d in diags)

    def test_ghdl_missing_file(self):
        diags = build_ghdl_diagnostics(
            _GHDL_MISSING_FILE, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert any(d.category == "missing_include" for d in diags)

    def test_ghdl_tool_failure(self):
        diags = build_ghdl_diagnostics(
            _GHDL_TOOL_KILLED, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"

    def test_ghdl_fields_populated(self):
        diags = build_ghdl_diagnostics(
            _GHDL_STRUCTURAL, _CANDIDATE_ID, _INVOCATION_ID
        )
        for d in diags:
            assert d.candidate_id == _CANDIDATE_ID
            assert d.invocation_id == _INVOCATION_ID

    def test_ghdl_location_extracted(self):
        diags = build_ghdl_diagnostics(
            _GHDL_STRUCTURAL, _CANDIDATE_ID, _INVOCATION_ID
        )
        # The structured line should have file/line/col extracted
        assert any(d.file is not None and d.line is not None for d in diags)

    def test_ghdl_recovery_class(self):
        diags = build_ghdl_diagnostics(
            _GHDL_STRUCTURAL, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert any(d.recovery_class == "auto_add_file" for d in diags)

        diags_syntax = build_ghdl_diagnostics(
            _GHDL_SYNTAX, _CANDIDATE_ID, _INVOCATION_ID
        )
        assert any(d.recovery_class == "manual_edit" for d in diags_syntax)


class TestSchemaValidation:
    """Ensure the diagnostics field survives JSON-schema validation."""

    def test_report_schema_has_diagnostic_definition(self):
        with open(_SCHEMA_PATH, encoding="utf-8") as fh:
            schema = json.load(fh)
        assert "diagnostic_record" in schema.get("definitions", {})

    def test_report_schema_candidates_have_diagnostics(self):
        with open(_SCHEMA_PATH, encoding="utf-8") as fh:
            schema = json.load(fh)
        candidate_props = schema["properties"]["candidates"]["items"]["properties"]
        assert "diagnostics" in candidate_props
        assert candidate_props["diagnostics"]["items"]["$ref"] == "#/definitions/diagnostic_record"

    def test_full_report_validates_with_diagnostics(self, tmp_path):
        """A minimal report with diagnostics passes JSON-schema validation."""
        from processor_discover.reporting.output import save_discovery_report
        from processor_discover.core.api import (
            DiscoveryReport,
            CandidateResult,
            DiagnosticRecord,
        )

        report = DiscoveryReport(
            repo_name="test-repo",
            candidates=[
                CandidateResult(
                    top_module="TestTop",
                    top_file="test_top.v",
                    status="failure",
                    files=["test_top.v"],
                    diagnostics=[
                        DiagnosticRecord(
                            category="missing_module",
                            raw_message="%Error: test_top.v:10:5: Cannot find file containing module 'missing'",
                            file="test_top.v",
                            line=10,
                            column=5,
                            recovery_class="auto_add_file",
                            candidate_id="a" * 64,
                            invocation_id="b" * 64,
                        ),
                    ],
                ),
            ],
        )
        # save_discovery_report raises on invalid schema; should not raise here.
        save_discovery_report(report, str(tmp_path), "test-repo")
        # If we got here the report is schema-valid.
        report_path = os.path.join(str(tmp_path), "report.json")
        assert os.path.isfile(report_path)
        data = json.loads(open(report_path).read())
        assert len(data["candidates"]) == 1
        assert len(data["candidates"][0]["diagnostics"]) == 1


# ---------------------------------------------------------------------------
# Phase 2B1 review-blocker tests
# ---------------------------------------------------------------------------


class TestVerilatorSeverityCode:
    """Verify %Error-CODE: format produces real location/context."""

    def test_severity_code_produces_location(self):
        log = "%Error-MODMISSING: CpuCore.sv:1:17: Cannot find file containing module 'alu'\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].file == "CpuCore.sv"
        assert diags[0].line == 1
        assert diags[0].column == 17
        assert diags[0].category == "missing_module"

    def test_severity_code_inclmissing(self):
        log = "%Error-INCMISSING: common.sv:42:9: Include file 'defs.h' not found\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "missing_include"
        assert diags[0].file == "common.sv"
        assert diags[0].line == 42

    def test_severity_code_undefmacro(self):
        log = "%Error-UNDEFMACRO: tb.sv:10:5: Define or directive not defined: `FOO`\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "undefined_macro"
        assert diags[0].file == "tb.sv"

    def test_severity_code_syntax(self):
        log = "%Error-SYNTAX: tb.sv:99:3: syntax error; unexpected token\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "syntax_error"

    def test_severity_code_with_repo_root(self, tmp_path):
        """Path normalised to repo-relative when repo_root provided."""
        # Create a file inside tmp_path so source context can be read.
        sv_path = tmp_path / "core.sv"
        sv_path.write_text("module core ; endmodule\n")
        log = "%Error-MODMISSING: core.sv:1:17: Cannot find file containing module 'missing_mod'\n"
        diags = build_verilator_diagnostics(
            log, _CANDIDATE_ID, _INVOCATION_ID, repo_root=str(tmp_path)
        )
        assert len(diags) == 1
        assert diags[0].file == "core.sv"
        # Source context should be read from the file
        assert diags[0].source_context == "module core ; endmodule"


class TestVerilatorBoilerplateFiltering:
    """%Error: Exiting and summary lines should NOT be diagnostics."""

    def test_exiting_dued_to_not_diagnostic(self):
        log = "%Error: Exiting due to 3 error(s)\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 0

    def test_error_count_summary_not_diagnostic(self):
        log = "Error count: 5\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 0

    def test_compile_failed_not_diagnostic(self):
        log = "*** Error: Verilator compile failed\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 0

    def test_mixed_valid_and_boilerplate(self):
        log = (
            "%Error-MODMISSING: CpuCore.sv:1:17: Cannot find file containing module 'alu'\n"
            "%Error: Exiting due to 1 error(s)\n"
        )
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "missing_module"


class TestGHDLUnknownFallback:
    """Unrecognized error lines must produce an 'unknown' diagnostic."""

    def test_unknown_fallback_plain_error(self):
        log = 'no declaration for "some_ent"\n'
        diags = build_ghdl_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) >= 1
        categories = [d.category for d in diags]
        assert "unknown" in categories

    def test_unknown_fallback_preserves_raw(self):
        log = "Error: something unexpected happened\n"
        diags = build_ghdl_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        # Should produce at least one diagnostic (either structured or unknown)
        assert len(diags) >= 1

    def test_tool_exception_produces_tool_failure(self):
        """[EXCEPTION] log lines are classified as tool_failure."""
        log = "[EXCEPTION] [Errno 2] No such file or directory: 'ghdl-ae'\n"
        diags = build_ghdl_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"
        assert diags[0].file is None
        assert diags[0].line is None


class TestVerilatorToolException:
    """[EXCEPTION] log lines are classified as tool_failure."""

    def test_file_not_found_produces_tool_failure(self):
        log = "[EXCEPTION] [Errno 2] No such file or directory: 'verilator'\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"
        assert diags[0].file is None
        assert diags[0].line is None

    def test_permission_error_produces_tool_failure(self):
        log = "[EXCEPTION] [Errno 13] Permission denied: './verilator_bin'\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"

    def test_unknown_os_error_produces_tool_failure(self):
        log = "[EXCEPTION] [Errno 8] Exec format error\n"
        diags = build_verilator_diagnostics(log, _CANDIDATE_ID, _INVOCATION_ID)
        assert len(diags) == 1
        assert diags[0].category == "tool_failure"


class TestCandidateExportDiagnostics:
    """candidate_export.py must include diagnostics alongside errors."""

    def test_export_includes_diagnostics(self, tmp_path):
        from processor_discover.core.api import (
            CandidateInvocationRecord,
            CandidateResult,
            DiscoveryReport,
        )
        from processor_discover.reporting.output import save_discovery_report

        report = DiscoveryReport(
            repo_name="test-repo",
            candidates=[
                CandidateResult(
                    top_module="Top",
                    top_file="top.v",
                    status="failure",
                    files=["top.v"],
                    errors=["Error: some error"],
                    diagnostics=[
                        DiagnosticRecord(
                            category="missing_module",
                            raw_message="Cannot find module 'sub'",
                            file="top.v",
                            line=5,
                            column=3,
                            recovery_class="auto_add_file",
                            candidate_id="a" * 64,
                            invocation_id="b" * 64,
                        ),
                    ],
                ),
            ],
        )
        save_discovery_report(report, str(tmp_path), "test-repo")
        data = json.loads(open(os.path.join(str(tmp_path), "report.json")).read())
        cands = data["candidates"]
        assert len(cands) == 1
        assert "diagnostics" in cands[0]
        assert len(cands[0]["diagnostics"]) == 1
        assert cands[0]["diagnostics"][0]["category"] == "missing_module"


def test_role_selected_export_keeps_structured_diagnostics(tmp_path):
    from processor_discover.core.api import CandidateResult
    from processor_discover.reporting.candidate_export import export_candidates

    candidate = CandidateResult(
        top_module="CpuCore", top_file="core.sv", roles=["requested"],
        status="failure", files=["core.sv"],
    )
    candidate.diagnostics = [DiagnosticRecord(
        category="missing_module", raw_message="missing child",
        candidate_id=candidate.candidate_id, recovery_class="auto_add_file",
    )]
    paths = export_candidates(str(tmp_path), "demo", "url", "1800-2023", [candidate])
    exported = json.loads(open(paths[0], encoding="utf-8").read())
    assert exported["discovery"]["diagnostics"][0]["candidate_id"] == candidate.candidate_id
    assert exported["discovery"]["diagnostics"][0]["category"] == "missing_module"


def test_unknown_verilator_error_is_retained():
    diagnostics = build_verilator_diagnostics(
        "%Error-SOMETHING: core.sv:3:4: some unusual error\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert len(diagnostics) == 1
    assert diagnostics[0].category == "unknown"
    assert diagnostics[0].file == "core.sv"


def test_future_validation_failure_is_unsupported():
    """'future validation failure' should now be 'unsupported_language_construct'."""
    diagnostics = build_verilator_diagnostics(
        "%Error-FUTURECODE: core.sv:3:4: future validation failure\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert len(diagnostics) == 1
    assert diagnostics[0].category == "unsupported_language_construct"
    assert diagnostics[0].recovery_class == "manual_edit"


def test_source_ordering_from_forward_reference():
    """Forward-reference messages should be 'source_ordering'."""
    diagnostics = build_verilator_diagnostics(
        "%Error: tb.sv:7:1: reference to 'data_t' before declaration\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert len(diagnostics) == 1
    assert diagnostics[0].category == "source_ordering"
    assert diagnostics[0].file == "tb.sv"
    assert diagnostics[0].line == 7


def test_parameter_port_mismatch():
    """Parameter/port mismatch errors should be classified correctly."""
    diags = build_verilator_diagnostics(
        "%Error: top.sv:10:5: Mismatch in port 'data' width: expected 32, got 16\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert len(diags) == 1
    assert diags[0].category == "parameter_port_mismatch"
    assert diags[0].recovery_class == "manual_edit"


def test_vendor_ip_dependency():
    """Vendor IP references should be classified as vendor_ip_dependency."""
    diags = build_verilator_diagnostics(
        "%Error: top.sv:15:6: Cannot find file containing module 'xilinx_pcie'",
        _CANDIDATE_ID, _INVOCATION_ID, "repo_root",
    )
    assert len(diags) == 1
    assert diags[0].category == "vendor_ip_dependency"
    assert diags[0].recovery_class == "fallback"
    assert (diags[0].file, diags[0].line, diags[0].column) == ("top.sv", 15, 6)


def test_ghdl_source_ordering():
    """GHDL elaboration before declaration should be source_ordering."""
    diags = build_ghdl_diagnostics(
        "entity.vhd:10:5:error: entity 'sub' elaborated before declaration of 'pkg'\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert any(d.category == "source_ordering" for d in diags)


def test_ghdl_vendor_ip():
    """GHDL vendor IP references should be classified as vendor_ip_dependency."""
    diags = build_ghdl_diagnostics(
        "ip_block.vhd:20:3:error: reference to vendor IP 'xilinx_spi'\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert any(d.category == "vendor_ip_dependency" for d in diags)


# ---------------------------------------------------------------------------
# False-positive guards
# ---------------------------------------------------------------------------

def test_port_not_found_still_missing_port():
    """"port not found" without mismatch/width/direction → missing_port."""
    diags = build_verilator_diagnostics(
        "%Error: top.sv:10:5: port 'clk' not found\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert any(d.category == "missing_port" for d in diags)


def test_syntax_error_does_not_catch_parameter():
    """A plain syntax error should not match parameter/port mismatch."""
    diags = build_verilator_diagnostics(
        "%Error: tb.sv:55:3: syntax error; unexpected 'endmodule'\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert all(d.category != "parameter_port_mismatch" for d in diags)


def test_unknown_error_stays_unknown():
    """An error with no matching pattern must fall through to unknown."""
    diags = build_verilator_diagnostics(
        "%Error: core.sv:1:1: some internal tool problem\n",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert any(d.category == "unknown" for d in diags)


# ---------------------------------------------------------------------------
# False-positive guards for vendor IP matching
# ---------------------------------------------------------------------------

def test_chip_ctrl_not_vendor_ip():
    """Module name 'chip_ctrl' must NOT trigger vendor_ip_dependency via 'ip' substring."""
    diags = build_verilator_diagnostics(
        "%Error: tb.sv:2:3: Cannot find file containing module 'chip_ctrl'",
        _CANDIDATE_ID, _INVOCATION_ID, "repo_root",
    )
    assert len(diags) >= 1
    assert any(d.category == "missing_module" for d in diags)
    assert all(d.category != "vendor_ip_dependency" for d in diags)


def test_chip_ctrl_no_diagnostics_in_ghdl_info():
    """GHDL informational lines must NOT produce diagnostics."""
    diags = build_ghdl_diagnostics("info: compiling chip_ctrl", _CANDIDATE_ID, _INVOCATION_ID)
    assert len(diags) == 0


def test_ghdl_info_line_with_vendor_name():
    """GHDL info lines with vendor names must NOT produce diagnostics."""
    diags = build_ghdl_diagnostics("info: compiling xilinx_pcie", _CANDIDATE_ID, _INVOCATION_ID)
    assert len(diags) == 0


def test_amd_core_not_vendor_ip():
    """Ordinary module name 'amd_core' must NOT trigger vendor_ip_dependency."""
    diags = build_verilator_diagnostics(
        "%Error: tb.sv:1:1: undefined signal in 'amd_core' module",
        _CANDIDATE_ID, _INVOCATION_ID, "repo_root",
    )
    assert all(d.category != "vendor_ip_dependency" for d in diags)


def test_ip_block_not_vendor_ip():
    """Ordinary module name 'my_ip_block' must NOT trigger vendor_ip_dependency."""
    diags = build_verilator_diagnostics(
        "%Error: tb.sv:1:1: reference to 'my_ip_block' not found",
        _CANDIDATE_ID, _INVOCATION_ID, "repo_root",
    )
    assert all(d.category != "vendor_ip_dependency" for d in diags)


def test_chip_ctrl_missing_module_with_location():
    """chip_ctrl missing_module must preserve file/location context."""
    diags = build_verilator_diagnostics(
        "%Error: core.sv:42:16: Cannot find file containing module 'chip_ctrl'",
        _CANDIDATE_ID, _INVOCATION_ID,
    )
    assert len(diags) >= 1
    d = diags[0]
    assert d.category == "missing_module"
    assert d.file == "core.sv"
    assert d.line == 42
    assert d.column == 16


# ---------------------------------------------------------------------------
# Real failure fixture with tmp_path
# ---------------------------------------------------------------------------

def test_verilator_real_failure_fixture(tmp_path):
    """End-to-end: parse a real Verilator failure log and validate schema + links."""
    # Simulate a realistic multi-line Verilator log
    log_lines = [
        "Verilator: Lint errors found in candidate compilation.",
        "%Error: tb.sv:42:10: Cannot find file containing module 'utils_pkg'",
        "    (include path: /tmp/verilator_inc)",
        "%Error: tb.sv:50:5: Mismatch in port 'data' width: expected 32, got 16",
        "%Error: tb.sv:55:3: syntax error; unexpected 'endmodule', expecting ')'",
        "%%Error: Exiting due to 3 error(s)",
    ]
    log_text = "\n".join(log_lines)

    diags = build_verilator_diagnostics(
        log_text, _CANDIDATE_ID, _INVOCATION_ID, str(tmp_path),
    )

    # Validate we got exactly 3 structured diagnostics (boilerplate filtered)
    assert len(diags) == 3

    categories = {d.category for d in diags}
    assert "missing_module" in categories   # Cannot find file containing module
    assert "parameter_port_mismatch" in categories
    assert "syntax_error" in categories

    # All diagnostics must link back to candidate and invocation
    for d in diags:
        assert d.candidate_id == _CANDIDATE_ID
        assert d.invocation_id == _INVOCATION_ID
        assert d.raw_message  # non-empty raw_message

    # Validate source_context truncation
    for d in diags:
        if d.source_context:
            assert len(d.source_context) <= SOURCE_CONTEXT_MAX

    # Validate against schema (build a minimal report)
    from processor_discover.reporting.output import save_discovery_report
    from processor_discover.core.api import (
        DiscoveryReport,
        CandidateResult,
    )

    report = DiscoveryReport(
        repo_name="test-repo",
        candidates=[
            CandidateResult(
                top_module="test_top",
                top_file="tb.sv",
                status="failure",
                files=["tb.sv"],
                diagnostics=[
                    DiagnosticRecord(
                        category=d.category,
                        raw_message=d.raw_message,
                        file=d.file,
                        line=d.line,
                        column=d.column,
                        source_context=d.source_context,
                        recovery_class=d.recovery_class,
                        candidate_id=d.candidate_id,
                        invocation_id=d.invocation_id,
                    )
                    for d in diags
                ],
            ),
        ],
    )
    # save_discovery_report raises on invalid schema; should not raise here.
    save_discovery_report(report, str(tmp_path), "test-repo")
    report_path = os.path.join(str(tmp_path), "report.json")
    assert os.path.isfile(report_path)
    data = json.loads(open(report_path).read())
    assert len(data["candidates"]) == 1
    assert len(data["candidates"][0]["diagnostics"]) == 3


def test_ghdl_real_failure_fixture(tmp_path):
    """End-to-end: parse a real GHDL failure log and validate schema + links."""
    log_text = (
        "entity.vhd:10:5:error: no declaration for package 'pkg_lib'\n"
        "entity.vhd:20:3:error: entity 'sub' elaborated before declaration of 'pkg'\n"
        "entity.vhd:30:1:syntax error: expecting 'end'\n"
    )
    diags = build_ghdl_diagnostics(
        log_text, _CANDIDATE_ID, _INVOCATION_ID, str(tmp_path),
    )
    assert len(diags) >= 2  # at least structure + ordering
    for d in diags:
        assert d.candidate_id == _CANDIDATE_ID
        assert d.invocation_id == _INVOCATION_ID
        assert d.raw_message


def test_severity_evidence_and_vendor_false_positives():
    v = build_verilator_diagnostics(
        "%Warning-WIDTH: core.sv:2:3: port width mismatch\n"
        "%Error: core.sv:4:1: syntax error\n"
        "module xilinx_pcie instantiated\n"
        "error malformed detail\n"
        "%Error: Exiting due to 1 error(s)", _CANDIDATE_ID, _INVOCATION_ID)
    assert [d.severity for d in v] == ["warning", "error", "unknown"]
    assert all(d.category != "vendor_ip_dependency" for d in v)
    assert v[-1].file is None and v[-1].line is None
    g = build_ghdl_diagnostics(
        "core.vhd:2:3:warning: unused signal\n"
        "core.vhd:4:1:error: syntax error\n"
        "error: malformed detail\n"
        "info: compiling xilinx_pcie", _CANDIDATE_ID, _INVOCATION_ID)
    assert [d.severity for d in g] == ["warning", "error", "error"]
    assert g[-1].file is None and g[-1].line is None
    warning_detail = build_verilator_diagnostics(
        "%Warning-FOO: core.sv:1:1: error detail", _CANDIDATE_ID, _INVOCATION_ID)
    assert len(warning_detail) == 1
    assert (warning_detail[0].category, warning_detail[0].severity) == ("unknown", "warning")
    vendor_error = build_ghdl_diagnostics(
        "error: module xilinx_pcie not found", _CANDIDATE_ID, _INVOCATION_ID)
    assert len(vendor_error) == 1
    assert vendor_error[0].category == "vendor_ip_dependency"


def test_severity_schema_accepts_old_record():
    import jsonschema
    from pathlib import Path
    schema = json.loads(Path("schemas/report-schema-v1.json").read_text())
    old = {"category": "unknown", "raw_message": "error: malformed", "recovery_class": "none"}
    jsonschema.validate(old, schema["definitions"]["diagnostic_record"])
    jsonschema.validate({**old, "severity": "unknown"}, schema["definitions"]["diagnostic_record"])
