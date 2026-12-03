"""Focused evidence tests for bounded static SV parameter extraction."""

import pytest

from processor_discover.core.phase7_sv_parameters import (
    DISPOSITION_AMBIGUOUS,
    DISPOSITION_KNOWN,
    DISPOSITION_UNKNOWN,
    DISPOSITION_UNSUPPORTED,
    DISPOSITION_UNAVAILABLE,
    extract_sv_parameters,
    proposal_ledger,
)


def ledger(tmp_path, source):
    path = tmp_path / "rtl.sv"
    path.write_text(source, encoding="utf-8")
    return extract_sv_parameters([str(path)])


def test_assignment_is_not_declaration(tmp_path):
    result = ledger(tmp_path, "module m; integer count; initial count = 3; endmodule")
    assert result.declarations == ()
    assert result.summary[DISPOSITION_KNOWN] == 0


def test_comments_and_strings_cannot_create_declarations(tmp_path):
    result = ledger(tmp_path, '''// parameter FALSE = 7
module m;
  /* parameter ALSO_FALSE = 9; */
  initial $display("parameter STRING_FALSE = 4");
  parameter REAL = 3; // parameter COMMENT_FALSE = 5
endmodule
''')
    assert [(d.name, d.default) for d in result.declarations] == [("REAL", "3")]
    assert result.declarations[0].line_no == 5


def test_same_name_in_two_modules_is_two_occurrences(tmp_path):
    result = ledger(tmp_path, '''module a #(parameter WIDTH=8)(); endmodule
module b #(parameter WIDTH=16)(); endmodule
''')
    assert [(d.module_name, d.module_index, d.occurrence_index, d.default, d.line_no)
            for d in result.declarations] == [
                ("a", 1, 1, "8", 1), ("b", 2, 1, "16", 2),
            ]
    assert len({(d.file_path, d.module_index, d.occurrence_index)
                for d in result.declarations}) == 2


def test_repeated_name_in_one_module_keeps_both_source_occurrences(tmp_path):
    result = ledger(tmp_path, "module m; parameter X=1; parameter X=2; endmodule")
    assert [(d.name, d.default, d.occurrence_index) for d in result.declarations] == [
        ("X", "1", 1), ("X", "2", 2),
    ]


def test_header_body_typed_and_comma_declarations(tmp_path):
    result = ledger(tmp_path, '''module m #(
  parameter int WIDTH = 8, DEPTH = 16,
  parameter signed [7:0] SHIFT = -1,
  parameter NO_DEFAULT
)();
  localparam logic [3:0] MASK = 4'hF, OTHER = 2;
endmodule
''')
    assert [(d.name, d.type_text, d.default, d.disposition, d.line_no)
            for d in result.declarations] == [
                ("WIDTH", "int", "8", DISPOSITION_KNOWN, 2),
                ("DEPTH", "int", "16", DISPOSITION_KNOWN, 2),
                ("SHIFT", "signed [7:0]", "-1", DISPOSITION_KNOWN, 3),
                ("NO_DEFAULT", "", None, DISPOSITION_UNKNOWN, 4),
                ("MASK", "logic [3:0]", "4'hF", DISPOSITION_KNOWN, 6),
                ("OTHER", "logic [3:0]", "2", DISPOSITION_KNOWN, 6),
            ]
    assert all(d.source_ref == f"{d.file_path}:{d.line_no}" for d in result.declarations)
    assert len(proposal_ledger([str(tmp_path / "rtl.sv")]).declarations) == 5
    assert "selected_values" not in result.to_dict()


def test_overrides_and_defparam_are_not_declarations(tmp_path):
    result = ledger(tmp_path, '''module top;
  child #(.WIDTH(16)) u1();
  defparam u1.DEPTH = 4;
  parameter ACTUAL = 5;
endmodule
''')
    assert [d.name for d in result.declarations] == ["ACTUAL"]


def test_complex_and_malformed_defaults_fail_closed(tmp_path):
    result = ledger(tmp_path, '''module m #(
  parameter A = BASE,
  parameter B = $clog2(1024),
  parameter C = {8'hAA, 8'hBB},
  parameter D =,
  parameter type T = int
)(); endmodule
''')
    by_name = {d.name: d for d in result.declarations}
    assert by_name["A"].disposition == DISPOSITION_AMBIGUOUS
    assert by_name["B"].disposition == DISPOSITION_UNSUPPORTED
    assert by_name["C"].disposition == DISPOSITION_UNSUPPORTED
    assert by_name["D"].disposition == DISPOSITION_UNSUPPORTED
    assert all(d.disposition != DISPOSITION_KNOWN for d in result.declarations)
    assert proposal_ledger([str(tmp_path / "rtl.sv")]).declarations == ()


def test_continued_literal_and_unclosed_module(tmp_path):
    result = ledger(tmp_path, "module m #(parameter X = 32'hDEAD\\  \n BEEF)(); endmodule")
    assert result.declarations[0].default == "32'hDEADBEEF"
    assert result.declarations[0].disposition == DISPOSITION_KNOWN
    assert ledger(tmp_path, "module broken #(parameter X=7").declarations == ()


def test_repo_root_confinement_and_missing_file(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "inside.sv").write_text("module m #(parameter X=1)(); endmodule")
    result = extract_sv_parameters(["inside.sv", "missing.sv"], repo_root=str(root))
    assert result.declarations[0].file_path == str(root / "inside.sv")
    assert result.declarations[1].disposition == DISPOSITION_UNAVAILABLE
    assert result.declarations[1].source_ref == f"{root / 'missing.sv'}:0"
    assert result.summary[DISPOSITION_UNAVAILABLE] == 1
    with pytest.raises(ValueError, match="escapes repo_root"):
        extract_sv_parameters(["../outside.sv"], repo_root=str(root))
    outside = tmp_path / "outside.sv"
    outside.write_text("module x; endmodule")
    (root / "link.sv").symlink_to(outside)
    with pytest.raises(ValueError, match="escapes repo_root"):
        extract_sv_parameters(["link.sv"], repo_root=str(root))
