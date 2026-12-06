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
    _parse_integer_literal,
)
from processor_discover.core.phase7_sv_parameters import (
    extract_sv_parameters,
)
from processor_discover.core.phase8_domain import DomainEvidence


# ---------------------------------------------------------------------------
# Unit helpers
# ---------------------------------------------------------------------------


class TestHelperFunctions:
    @pytest.mark.parametrize("literal,expected", [
        ("32'h80000000", 2147483648),
        ("32'h8fff_ffff", 2415919103),
        ("8'b1010_0101", 165),
        ("8'o377", 255),
        ("8'd300", 44),
        ("8'shff", -1),
        ("0x20", 32),
        ("-3", -3),
        ("8'hxx", None),
        ("WIDTH + 1", None),
    ])
    def test_integer_literal_decoding(self, literal, expected):
        assert _parse_integer_literal(literal) == expected

    def test_single_bit_literal_true(self):
        assert _is_single_bit_literal("0") is True
        assert _is_single_bit_literal("1") is True
        assert _is_single_bit_literal("'b0") is True
        assert _is_single_bit_literal("'b1") is True
        assert _is_single_bit_literal("1'b0") is True
        assert _is_single_bit_literal("1'b1") is True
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
        assert _adjacent_window(5) == (5, 4, 6)
        assert _adjacent_window(0) == (0, -1, 1)
        assert _adjacent_window(100) == (100, 99, 101)

    def test_source_sha256_whole_file(self, tmp_path):
        """source_sha256 must hash the whole file bytes, not just one line."""
        path = tmp_path / "test.sv"
        content = "module m;\n  parameter X = 1;\nendmodule\n"
        path.write_text(content, encoding="utf-8")
        sha = _source_sha256(str(tmp_path), "test.sv")
        assert sha is not None
        assert len(sha) == 64
        # Must equal hashlib.sha256(path.read_bytes()).hexdigest()
        expected = hashlib.sha256(path.read_bytes()).hexdigest()
        assert sha == expected

    def test_source_sha256_missing_file(self):
        assert _source_sha256("/nonexistent", "missing.sv") is None

    def test_source_sha256_different_files_different_hashes(self, tmp_path):
        """Two files with same content but different names have same hash;
        different content produces different hash."""
        p1 = tmp_path / "a.sv"
        p2 = tmp_path / "b.sv"
        p1.write_text("module m; endmodule\n", encoding="utf-8")
        p2.write_text("module n; endmodule\n", encoding="utf-8")
        sha1 = _source_sha256(str(tmp_path), "a.sv")
        sha2 = _source_sha256(str(tmp_path), "b.sv")
        assert sha1 != sha2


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
# End-to-end: bool parameter -> (False, True) candidates
# ---------------------------------------------------------------------------


def test_bool_parameter_domain(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(parameter bit ENABLE = 1)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    assert len(result.evidence) == 1
    ev = result.evidence[0]
    assert ev.family == "sv"
    assert ev.name == "ENABLE"
    assert ev.value_type == "bool"
    assert ev.domain_kind == "declared"
    assert ev.disposition == "searchable"
    # Both Boolean candidates in stable order
    assert ev.candidates == (False, True)
    # Seed retains the source literal value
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
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    ev = result.evidence[0]
    assert ev.value_type == "bool"
    # Both candidates regardless of source value
    assert ev.candidates == (False, True)
    # Seed is the source value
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
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    assert len(result.evidence) == 1
    ev = result.evidence[0]
    assert ev.value_type == "int"
    assert ev.domain_kind == "trial_window"
    assert ev.disposition == "searchable"
    assert ev.candidates == (32, 31, 33)
    assert ev.seed == 32
    assert ev.binding == {"kind": "verilog_top_param", "target": "WIDTH"}
    # No false packed-width bounds
    assert ev.range_min is None
    assert ev.range_max is None
    assert ev.range_step is None


def test_binary_defaults_offer_only_binary_trial_values(tmp_path):
    path = tmp_path / "rtl.v"
    path.write_text(
        "module mytop #(parameter SUPPORT_A = 0, parameter SUPPORT_B = 1)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.v"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    by_name = {ev.name: ev for ev in result.evidence}
    for name, seed in (("SUPPORT_A", 0), ("SUPPORT_B", 1)):
        ev = by_name[name]
        assert ev.value_type == "int"
        assert ev.seed == seed
        assert ev.candidates == (0, 1)
        assert ev.range_min is None and ev.range_max is None


def test_sized_hex_defaults_are_searchable_seeds_without_guessed_neighbors(tmp_path):
    path = tmp_path / "rtl.v"
    path.write_text(
        "module mytop #(parameter MIN = 32'h80000000, "
        "parameter MAX = 32'h8fff_ffff)(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.v"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    by_name = {ev.name: ev for ev in result.evidence}
    assert by_name["MIN"].disposition == "searchable"
    assert by_name["MIN"].seed == 2147483648
    assert by_name["MIN"].candidates == (2147483648,)
    assert by_name["MAX"].seed == 2415919103
    assert by_name["MAX"].candidates == (2415919103,)


# ---------------------------------------------------------------------------
# End-to-end: no false packed-width bounds
# ---------------------------------------------------------------------------


def test_packed_width_no_bounds(tmp_path):
    """HDL packed width [7:0] describes representation width, not a
    legal parameter-value interval 0..7."""
    path = tmp_path / "rtl.sv"
    path.write_text(
        "module mytop #(\n"
        "  parameter bit [7:0] FLAGS = 8'hFF,\n"
        "  parameter logic [3:0] MODE = 4\n"
        ")(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    by_name = {ev.name: ev for ev in result.evidence}
    for name in ("FLAGS", "MODE"):
        ev = by_name[name]
        assert ev.range_min is None, f"{name}: range_min must be None"
        assert ev.range_max is None, f"{name}: range_max must be None"
        assert ev.range_step is None, f"{name}: range_step must be None"
    assert by_name["FLAGS"].disposition == "unknown"
    assert by_name["FLAGS"].candidates == ()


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
    result = infer_sv_domain_evidence(["rtl.sv"], repo_root=str(tmp_path), family="sv")
    assert len(result.evidence) == 2
    names = {ev.name for ev in result.evidence}
    assert names == {"FLAG"}
    # Both candidates should be (False, True)
    for ev in result.evidence:
        assert ev.value_type == "bool"
        assert ev.candidates == (False, True)
        assert ev.disposition == "unknown"
        assert ev.binding is None
        assert ev.to_dict()["disposition"] == "unknown"

    # Filter by top_name: only mod_a
    result_a = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mod_a", family="sv"
    )
    assert len(result_a.evidence) == 1
    assert result_a.evidence[0].name == "FLAG"
    assert result_a.evidence[0].candidates == (False, True)


# ---------------------------------------------------------------------------
# End-to-end: duplicate top across files fails closed
# ---------------------------------------------------------------------------


def test_duplicate_top_across_files(tmp_path):
    p1 = tmp_path / "a.sv"
    p1.write_text("module mytop #(parameter bit X=1)(); endmodule\n", encoding="utf-8")
    p2 = tmp_path / "b.sv"
    p2.write_text("module mytop #(parameter bit Y=0)(); endmodule\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate top"):
        infer_sv_domain_evidence(
            ["a.sv", "b.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
        )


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
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    by_name = {ev.name: ev for ev in result.evidence}
    for name in ("A", "B", "C"):
        assert by_name[name].value_type == "unknown"
        assert by_name[name].disposition == "unknown"
        assert by_name[name].reason is not None
        assert by_name[name].candidates == ()
        by_name[name].to_dict()


# ---------------------------------------------------------------------------
# Path containment and source order
# ---------------------------------------------------------------------------


def test_path_containment(tmp_path):
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub" / "inner.sv"
    path.write_text("module inner #(parameter bit X=0)(); endmodule\n", encoding="utf-8")
    result = infer_sv_domain_evidence(
        ["sub/inner.sv"], repo_root=str(tmp_path), top_name="inner", family="sv"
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
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    names = [ev.name for ev in result.evidence]
    assert names == ["Z", "A", "M"]


def test_source_order_unique_per_file(tmp_path):
    """source_order must describe the selected input file order once per
    file, not repeat a file for every parameter declaration."""
    p1 = tmp_path / "a.sv"
    p1.write_text(
        "module mod_a #(\n"
        "  parameter bit X = 0,\n"
        "  parameter bit Y = 1\n"
        ")(); endmodule\n",
        encoding="utf-8",
    )
    p2 = tmp_path / "b.sv"
    p2.write_text(
        "module mod_b #(\n"
        "  parameter int Z = 42\n"
        ")(); endmodule\n",
        encoding="utf-8",
    )
    result = infer_sv_domain_evidence(
        ["a.sv", "b.sv"], repo_root=str(tmp_path), family="sv"
    )
    # Each file appears exactly once in source_order
    assert result.source_order == (
        str(tmp_path / "a.sv"),
        str(tmp_path / "b.sv"),
    )


def test_source_order_includes_empty_selected_files(tmp_path):
    (tmp_path / "empty.sv").write_text("module empty(); endmodule\n", encoding="utf-8")
    (tmp_path / "a.sv").write_text(
        "module cpu #(parameter int WIDTH = 32)(); endmodule\n", encoding="utf-8"
    )
    result = infer_sv_domain_evidence(
        ["empty.sv", "a.sv", "empty.sv"],
        repo_root=str(tmp_path), top_name="cpu", family="cpu",
    )
    assert result.source_order == (str(tmp_path / "empty.sv"), str(tmp_path / "a.sv"))
    assert len(result.evidence) == 1
    ev = result.evidence[0]
    assert (ev.family, ev.domain_kind, ev.candidates, ev.seed) == (
        "cpu", "trial_window", (32, 31, 33), 32,
    )
    assert ev.to_dict()["binding"] == {"kind": "verilog_top_param", "target": "WIDTH"}


# ---------------------------------------------------------------------------
# Family argument
# ---------------------------------------------------------------------------


def test_family_argument(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text("module mytop #(parameter bit X=0)(); endmodule\n", encoding="utf-8")
    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="custom_family"
    )
    assert result.evidence[0].family == "custom_family"


def test_family_empty_raises(tmp_path):
    path = tmp_path / "rtl.sv"
    path.write_text("module mytop #(parameter bit X=0)(); endmodule\n", encoding="utf-8")
    with pytest.raises(ValueError, match="family must be a non-empty string"):
        infer_sv_domain_evidence(
            ["rtl.sv"], repo_root=str(tmp_path), family=""
        )


# ---------------------------------------------------------------------------
# Whole-file SHA-256 verification
# ---------------------------------------------------------------------------


def test_source_sha256_matches_whole_file(tmp_path):
    """The source_sha256 in evidence must equal hashlib.sha256(path.read_bytes()).hexdigest()."""
    path = tmp_path / "rtl.sv"
    content = "module mytop #(parameter bit ENABLE = 1)(); endmodule\n"
    path.write_text(content, encoding="utf-8")
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    result = infer_sv_domain_evidence(
        ["rtl.sv"], repo_root=str(tmp_path), top_name="mytop", family="sv"
    )
    ev = result.evidence[0]
    assert ev.source_sha256 is not None
    assert ev.source_sha256 == expected


def test_source_sha256_missing_source_none(tmp_path):
    """Unreadable/missing source cannot become a searchable record."""
    # Use a file path that doesn't exist in repo_root
    result = infer_sv_domain_evidence(
        ["missing.sv"], repo_root=str(tmp_path), family="sv"
    )
    assert len(result.evidence) == 1
    assert result.evidence[0].source_sha256 is None
    assert result.evidence[0].disposition == "unknown"
    assert result.evidence[0].binding is None
    assert result.evidence[0].candidates == ()
    assert result.evidence[0].to_dict()["reason"]


def test_missing_source_with_top_remains_unknown(tmp_path):
    result = infer_sv_domain_evidence(
        ["missing.sv"], repo_root=str(tmp_path), top_name="cpu", family="cpu"
    )
    assert result.source_order == (str(tmp_path / "missing.sv"),)
    assert len(result.evidence) == 1
    assert result.evidence[0].disposition == "unknown"
    assert result.evidence[0].binding is None
    result.evidence[0].to_dict()


def test_path_escape_rejected(tmp_path):
    outside = tmp_path.parent / "outside.sv"
    with pytest.raises(ValueError, match="escapes repo_root"):
        infer_sv_domain_evidence(
            [str(outside)], repo_root=str(tmp_path), top_name="cpu", family="cpu"
        )
