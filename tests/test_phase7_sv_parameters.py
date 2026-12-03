"""Tests for processor_discover.core.phase7_sv_parameters.

Covers realistic Verilog / SystemVerilog parameter declarations, ambiguity
handling, line continuations, instance overrides, defparam, and error cases.
"""

import pytest

from processor_discover.core.phase7_sv_parameters import (
    DISPOSITION_AMBIGUOUS,
    DISPOSITION_KNOWN,
    DISPOSITION_UNKNOWN,
    DISPOSITION_UNSUPPORTED,
    ParameterDeclaration,
    ParameterLedger,
    extract_sv_parameters,
    proposal_ledger,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_files(tmp_path, files: dict[str, str]) -> list[str]:
    """Write *files* into *tmp_path* and return relative paths."""
    paths: list[str] = []
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        paths.append(str(path))
    return paths


# ---------------------------------------------------------------------------
# 7D.1 — Static ledger accounts for declarations without claiming execution
# ---------------------------------------------------------------------------

def test_simple_verilog_parameters(tmp_path):
    """Basic Verilog parameter declarations with integer defaults."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter WIDTH = 32, DEPTH = 1024)();\n"
            "  logic [WIDTH-1:0] data;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 2
    names = [d.name for d in ledger.declarations]
    assert "WIDTH" in names
    assert "DEPTH" in names

    width_decl = next(d for d in ledger.declarations if d.name == "WIDTH")
    assert width_decl.default == "32"
    assert width_decl.disposition == DISPOSITION_KNOWN
    assert width_decl.type_text == ""

    depth_decl = next(d for d in ledger.declarations if d.name == "DEPTH")
    assert depth_decl.default == "1024"
    assert depth_decl.disposition == DISPOSITION_KNOWN


def test_systemverilog_packed_width_parameters(tmp_path):
    """SV packed-width parameters with hex defaults."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter [31:0] ADDR = 32'hDEADBEEF,\n"
            "                 parameter [7:0]  FLAGS = 8'hCA)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 2
    addr = next(d for d in ledger.declarations if d.name == "ADDR")
    assert addr.default == "32'hDEADBEEF"
    assert addr.disposition == DISPOSITION_KNOWN
    assert "signed" not in addr.type_text.lower()
    assert "[31:0]" in addr.type_text

    flags = next(d for d in ledger.declarations if d.name == "FLAGS")
    assert flags.default == "8'hCA"
    assert "[7:0]" in flags.type_text


def test_localparam_is_extracted(tmp_path):
    """localparam declarations are treated the same as parameter."""
    files = {
        "cpu.sv": (
            "module cpu ();\n"
            "  localparam WIDTH = 64;\n"
            "  localparam [15:0] MASK = 16'hFFFF;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 2
    assert all(d.disposition == DISPOSITION_KNOWN for d in ledger.declarations)


# ---------------------------------------------------------------------------
# 7D.2 — Source defaults are proposals; no automatic selected_values
# ---------------------------------------------------------------------------

def test_no_default_yields_unknown_disposition(tmp_path):
    """Parameters without a default value are unknown, not known."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter WIDTH,\n"
            "                 parameter [7:0] FLAGS)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 2
    for d in ledger.declarations:
        assert d.default is None
        assert d.disposition == DISPOSITION_UNKNOWN


def test_proposal_ledger_filters_to_known_only(tmp_path):
    """proposal_ledger returns only known-disposition declarations."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter WIDTH = 32,\n"
            "                 parameter DEPTH)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)
    proposal = proposal_ledger(paths)

    # Full ledger has 2; proposal has 1 (WIDTH)
    assert len(ledger.declarations) == 2
    assert len(proposal.declarations) == 1
    assert proposal.declarations[0].name == "WIDTH"
    assert proposal.summary[DISPOSITION_KNOWN] == 1


def test_ambiguous_identifier_default(tmp_path):
    """Default that is a single identifier is ambiguous."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter OFFSET = BASE_ADDR)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 1
    assert ledger.declarations[0].name == "OFFSET"
    assert ledger.declarations[0].default == "BASE_ADDR"
    assert ledger.declarations[0].disposition == DISPOSITION_AMBIGUOUS


def test_expression_default_is_unsupported(tmp_path):
    """Default with arithmetic operators is unsupported."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter SIZE = WIDTH * 4)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].default == "WIDTH * 4"
    assert ledger.declarations[0].disposition == DISPOSITION_UNSUPPORTED


# ---------------------------------------------------------------------------
# 7D.3 — Bounded sweep: declarations are enumerable
# ---------------------------------------------------------------------------

def test_summary_counts_by_disposition(tmp_path):
    """Summary dict reflects actual disposition counts."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter WIDTH = 32,\n"       # known
            "  parameter DEPTH,\n"            # unknown
            "  parameter OFFSET = BASE,\n"    # ambiguous
            "  parameter STRIDE = WIDTH * 2\n"  # unsupported
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.summary[DISPOSITION_KNOWN] == 1
    assert ledger.summary[DISPOSITION_UNKNOWN] == 1
    assert ledger.summary[DISPOSITION_AMBIGUOUS] == 1
    assert ledger.summary[DISPOSITION_UNSUPPORTED] == 1


# ---------------------------------------------------------------------------
# 7D.4 — Invalid type / unsupported binding fails before tool call
# ---------------------------------------------------------------------------

def test_signed_packed_parameters(tmp_path):
    """SV signed packed parameters are captured with type text."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter signed [31:0] OFFSET = -1)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 1
    decl = ledger.declarations[0]
    assert decl.name == "OFFSET"
    assert "signed" in decl.type_text.lower()
    assert "[31:0]" in decl.type_text


def test_const_parameter(tmp_path):
    """SV 2012 const parameters are captured."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter const [31:0] FIXED = 32'hC0DE)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].name == "FIXED"
    assert "const" in ledger.declarations[0].type_text.lower()


def test_line_continuation_joining(tmp_path):
    """Backslash line continuations are joined before parsing."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter [31:0] ADDR = 32'hDEAD\\  \n"
            "    BEEF)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 1
    assert ledger.declarations[0].name == "ADDR"
    assert ledger.declarations[0].default == "32'hDEADBEEF"
    assert ledger.declarations[0].disposition == DISPOSITION_KNOWN


def test_instance_parameter_override(tmp_path):
    """#(.name(val)) instance overrides are captured."""
    files = {
        "cpu.sv": (
            "module top ();\n"
            "  cpu u_cpu #(.WIDTH(16), .DEPTH(256)) u1;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    names = {d.name for d in ledger.declarations}
    assert "WIDTH" in names
    assert "DEPTH" in names

    width = next(d for d in ledger.declarations if d.name == "WIDTH")
    assert width.default == "16"
    assert width.disposition == DISPOSITION_UNKNOWN


def test_defparam_assignment(tmp_path):
    """defparam assignments are captured."""
    files = {
        "cpu.sv": (
            "module top ();\n"
            "  defparam u_cpu.WIDTH = 64;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 1
    assert ledger.declarations[0].name == "WIDTH"
    assert ledger.declarations[0].default == "64"
    assert ledger.declarations[0].disposition == DISPOSITION_UNKNOWN


def test_multiple_parameters_same_line(tmp_path):
    """Multiple parameters on the same line are each extracted."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter A = 1, parameter B = 2)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    names = [d.name for d in ledger.declarations]
    assert "A" in names
    assert "B" in names
    assert len(ledger.declarations) == 2


def test_string_and_real_defaults(tmp_path):
    """String and real-number defaults are known."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter STRING_VAL = 'hello',\n"
            "  parameter REAL_VAL = 3.14\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    str_decl = next(d for d in ledger.declarations if d.name == "STRING_VAL")
    assert str_decl.default == "'hello'"
    assert str_decl.disposition == DISPOSITION_KNOWN

    real_decl = next(d for d in ledger.declarations if d.name == "REAL_VAL")
    assert real_decl.default == "3.14"
    assert real_decl.disposition == DISPOSITION_KNOWN


def test_concatenation_default_is_unsupported(tmp_path):
    """Concatenation expressions are unsupported."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter VAL = {8'hAA, 8'hBB})();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].default == "{8'hAA, 8'hBB}"
    assert ledger.declarations[0].disposition == DISPOSITION_UNSUPPORTED


def test_missing_source_file_is_unsupported(tmp_path):
    """A missing source file produces an unsupported declaration."""
    paths = [str(tmp_path / "missing.sv")]
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 1
    assert ledger.declarations[0].disposition == DISPOSITION_UNSUPPORTED
    assert ledger.summary[DISPOSITION_UNSUPPORTED] == 1


def test_empty_source_file(tmp_path):
    """An empty source file yields no declarations."""
    files = {"cpu.sv": ""}
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 0
    assert ledger.summary == {
        DISPOSITION_KNOWN: 0,
        DISPOSITION_UNKNOWN: 0,
        DISPOSITION_UNSUPPORTED: 0,
        DISPOSITION_AMBIGUOUS: 0,
    }


def test_deduplication_by_file_and_name(tmp_path):
    """Duplicate parameter names in the same file are deduplicated."""
    files = {
        "cpu.sv": (
            "module cpu #(parameter WIDTH = 32)();\n"
            "  defparam u.WIDTH = 64;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    widths = [d for d in ledger.declarations if d.name == "WIDTH"]
    assert len(widths) == 1


def test_source_ref_format(tmp_path):
    """source_ref contains file path and line number."""
    files = {
        "rtl/cpu.sv": (
            "module cpu #(\n"
            "  parameter WIDTH = 32)();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    ref = ledger.declarations[0].source_ref
    assert "cpu.sv" in ref
    assert ":2" in ref


def test_to_dict_serialisation(tmp_path):
    """to_dict() returns a flat dict with all fields."""
    files = {
        "cpu.sv": "module cpu #(parameter WIDTH = 32)(); endmodule\n",
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    d = ledger.declarations[0].to_dict()
    assert set(d.keys()) == {
        "file_path", "line_no", "name", "type_text",
        "default", "disposition", "source_ref",
    }
    assert d["name"] == "WIDTH"
    assert d["default"] == "32"
    assert d["disposition"] == DISPOSITION_KNOWN


def test_ledger_to_dict(tmp_path):
    """ParameterLedger.to_dict() includes declarations and summary."""
    files = {
        "cpu.sv": "module cpu #(parameter X = 1)(); endmodule\n",
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)
    data = ledger.to_dict()

    assert "declarations" in data
    assert "summary" in data
    assert len(data["declarations"]) == 1
    assert data["summary"][DISPOSITION_KNOWN] == 1


def test_unsigned_packed_parameter(tmp_path):
    """SV unsigned packed parameters are captured correctly."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter unsigned [15:0] MASK = 16'hFFFF\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    decl = ledger.declarations[0]
    assert decl.name == "MASK"
    assert "unsigned" in decl.type_text.lower()
    assert "[15:0]" in decl.type_text


def test_hex_default_case_insensitive(tmp_path):
    """Hex defaults are known regardless of case."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter A = 0xDeAd,  B = 0XcaFe\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert all(d.disposition == DISPOSITION_KNOWN for d in ledger.declarations)
    assert ledger.declarations[0].default == "0xDeAd"
    assert ledger.declarations[1].default == "0XcaFe"


def test_binary_default(tmp_path):
    """Binary defaults are known."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter VAL = 8'b10101010\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].default == "8'b10101010"
    assert ledger.declarations[0].disposition == DISPOSITION_KNOWN


def test_octal_default(tmp_path):
    """Octal defaults are known."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter VAL = 8'o173\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].default == "8'o173"
    assert ledger.declarations[0].disposition == DISPOSITION_KNOWN


def test_multi_file_extraction(tmp_path):
    """Parameters from multiple source files are all collected."""
    files = {
        "cpu.sv": "module cpu #(parameter A = 1)(); endmodule\n",
        "alu.v": "module alu #(parameter B = 2)(); endmodule\n",
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    names = [d.name for d in ledger.declarations]
    assert "A" in names
    assert "B" in names
    assert len(ledger.declarations) == 2


def test_repo_root_resolves_relative_paths(tmp_path):
    """When repo_root is given, file_path is resolved."""
    files = {
        "rtl/cpu.sv": "module cpu #(parameter A = 1)(); endmodule\n",
    }
    _write_files(tmp_path, files)
    ledger = extract_sv_parameters(
        ["rtl/cpu.sv"], repo_root=str(tmp_path)
    )

    assert len(ledger.declarations) == 1
    assert "rtl/cpu.sv" in ledger.declarations[0].file_path


def test_no_parameters_in_file(tmp_path):
    """A file with no parameters yields zero declarations."""
    files = {
        "cpu.sv": (
            "module cpu ();\n"
            "  assign out = in1 & in2;\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert len(ledger.declarations) == 0


def test_function_call_in_default_is_unsupported(tmp_path):
    """Defaults containing function calls are unsupported."""
    files = {
        "cpu.sv": (
            "module cpu #(\n"
            "  parameter VAL = $clog2(1024)\n"
            ")();\n"
            "endmodule\n"
        ),
    }
    paths = _write_files(tmp_path, files)
    ledger = extract_sv_parameters(paths)

    assert ledger.declarations[0].disposition == DISPOSITION_UNSUPPORTED
    assert "$clog2" in ledger.declarations[0].default
