"""Focused tests for the Phase 8 SV/Verilog domain adapter."""

import hashlib
import pytest

from processor_discover.core.phase8_sv_domains import (
    infer_sv_domain_evidence,
    _is_single_bit_literal,
    _is_bool_type,
    _is_int_type,
    _is_range_type,
    _source_sha256,
    _adjacent_window,
    _infer_value_type,
)
from processor_discover.core.phase7_sv_parameters import (
    extract_sv_parameters,
)
from processor_discover.core.phase8_domain import DomainEvidence


# ---------------------------------------------------------------------------
# Unit helpers
# ---------------------------------------------------------------------------


class TestHelperFunctions:
    def test_single_bit_literal_true(self):
        assert _is_single_bit_literal("0") is True
        assert _is_single_bit_literal("1") is True
        assert _is_single_bit_literal("'b0") is True
        assert _is_single_bit_literal("'b1") is True
        assert _is_single_bit_literal("00") is False
        assert _is_single_bit_literal("'b10") is False

    def test_bool_type(self):
        assert _is_bool_type("bit") is True
        assert _is_bool_type("logic") is True
        assert _is_bool_type("reg") is True
        assert _is_bool_type("int") is False
        assert _is_bool_type("signed [7:0]") is False

    def test_int_type(self):
        assert _is_int_type("int") is True
        assert _is_int_type("integer") is True
        assert _is_int_type("byte") is True
        assert _is_int_type("signed") is True
        assert _is_int_type("bit") is False

    def test_range_type(self):
        assert _is_range_type("[7:0]") is True
        assert _is_range_type("logic [3:0]") is True
        assert _is_range_type("[15:8]") is True
        assert _is_range_type("bit") is False

    def test_adjacent_window(self):
        assert _adjacent_window(5) == (4, 5, 6)
        # value=0: window is [-1, 0, 1] → negatives filtered → (0, 1)
        assert _adjacent_window(0) == (0, 1)
        assert _adjacent_window(100) == (99, 100, 101)

    def test_source_sha256(self, tmp_path):
        path = tmp_path / "test.sv"
        path.write_text("module m; parameter X = 1; endmodule\n", encoding="utf-8")
        sha = _source_sha256(str(tmp_path), "test.sv", 1)
        assert sha is not None
        assert len(sha) == 64
        # splitlines strips the trailing newline, so hash is on the line without it
        expected = hashlib.sha256(b"module m; parameter X = 1; endmodule").hexdigest()
        assert sha == expected

    def test_source_sha256_missing_file(self):
        assert _source_sha256("/nonexistent", "missing.sv", 1) is None

    def test_source_sha256_out_of_range(self, tmp_path):
        path = tmp_path / "t.sv"
        path.write_text("line1\nline2\n", encoding="utf-8")
        assert _source_sha256(str(tmp_path), "t.sv", 99) is None


# ---------------------------------------------------------------------------
# Value-type inference
# ---------------------------------------------------------------------------


class TestValueInference:
    def test_bool_inferred_from_bit_type_and_single_bit(self):
        decl = type("D", (), {"default": "0", "type_text": "bit", "disposition": "known"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "bool"
        assert reason is None

    def test_bool_inferred_from_logic_type_and_one(self):
        decl = type("D", (), {"default": "1", "type_text": "logic", "disposition": "known"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "bool"

    def test_int_inferred_from_plain_literal(self):
        decl = type("D", (), {"default": "42", "type_text": "int", "disposition": "known"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "int"
        assert reason is None

    def test_unknown_for_unsupported_expression(self):
        decl = type("D", (), {"default": "$clog2(1024)", "type_text": "int", "disposition": "unsupported"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "unknown"
        assert reason is not None

    def test_unknown_for_ambiguous_identifier(self):
        decl = type("D", (), {"default": "BASE", "type_text": "int", "disposition": "ambiguous"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "unknown"
        assert reason is not None

    def test_unknown_for_no_default(self):
        decl = type("D", (), {"default": None, "type_text": "parameter", "disposition": "unknown"})()
        vt, reason = _infer_value_type(decl)
        assert vt == "unknown"


# ---------------------------------------------------------------------------
# End-to-end: bool parameter
# ---------------------------------------------------------------------------


def test_bool_parameter_domain(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(parameter bit ENABLE = 1)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop"
    )
    assert len(result.evidence) == 1
    ev = result.evidence[0]
    assert ev.family == "sv"
    assert ev.name == "ENABLE"
    assert ev.value_type == "bool"
    assert ev.domain_kind == "declared"
    assert ev.disposition == "searchable"
    assert ev.candidates == (True,)
    assert ev.seed is True
    assert ev.binding == {"kind": "verilog_top_param", "target": "ENABLE"}
    assert ev.source_sha256 is not None
    assert len(ev.source_sha256) == 64


def test_bool_false_parameter(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(parameter logic VALID = 0)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop"
    )
    ev = result.evidence[0]
    assert ev.value_type == "bool"
    assert ev.candidates == (False,)
    assert ev.seed is False


# ---------------------------------------------------------------------------
# End-to-end: integer parameter with trial seed
# ---------------------------------------------------------------------------


def test_integer_parameter_domain(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(parameter int WIDTH = 32)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop"
    )
    assert len(result.evidence) == 1
    ev = result.evidence[0]
    assert ev.value_type == "int"
    assert ev.domain_kind == "declared"
    assert ev.disposition == "searchable"
    assert 32 in ev.candidates
    assert ev.seed == 32
    assert ev.binding == {"kind": "verilog_top_param", "target": "WIDTH"}


# ---------------------------------------------------------------------------
# End-to-end: same-name declarations in two modules
# ---------------------------------------------------------------------------


def test_same_name_two_modules(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mod_a #(parameter bit FLAG = 1)(); endmodule\n"
        "module mod_b #(parameter bit FLAG = 0)(); endmodule\n",
        encoding="utf-8",
    )
    # No top_name filter: both modules included
    result = infer_sv_domain_evidence(["rtl.sv"], repo_root=str(tmp_path))
    assert len(result.evidence) == 2
    names = {ev.name for ev in result.evidence}
    assert names == {"FLAG"}
    # Both should be present
    bools = {ev.candidates[0] for ev in result.evidence if ev.value_type == "bool"}
    assert bools == {True, False}

    # Filter by top_name: only mod_a
    result_a = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mod_a"
    )
    assert len(result_a.evidence) == 1
    assert result_a.evidence[0].name == "FLAG"
    assert result_a.evidence[0].candidates == (True,)


# ---------------------------------------------------------------------------
# End-to-end: unsupported expression stays unknown
# ---------------------------------------------------------------------------


def test_unsupported_expression(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(\n"
        "  parameter int A = BASE,\n"
        "  parameter int B = $clog2(1024),\n"
        "  parameter int C = {8'hAA, 8'hBB}\n"
        ")(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop"
    )
    by_name = {ev.name: ev for ev in result.evidence}
    for name in ("A", "B", "C"):
        assert by_name[name].value_type == "unknown"
        assert by_name[name].disposition == "unknown"
        assert by_name[name].reason is not None


# ---------------------------------------------------------------------------
# Path containment and source order
# ---------------------------------------------------------------------------


def test_path_containment(tmp_path):
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub" / "inner.sv"
    path.write_text("module inner #(parameter bit X=0)(); endmodule\n", encoding="utf-8")
    result = infer_sv_domain_evidence(
        ["sub/inner.sv"], repo_root=str(tmp_path), top_name="inner"
    )
    assert len(result.evidence) == 1
    assert result.evidence[0].name == "X"


def test_source_order_preserved(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(\n"
        "  parameter int Z = 3,\n"
        "  parameter bit A = 1,\n"
        "  parameter int M = 7\n"
        ")(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop"
    )
    names = [ev.name for ev in result.evidence]
    assert names == ["Z", "A", "M"]
