"""Focused tests for the Phase 7G SV/Verilog port clue extractor."""

import pytest

from processor_discover.core.phase7_sv_ports import (
    PortClue,
    PortClueResult,
    extract_port_clues,
    extract_port_observations,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_REV = "abc123"


_SIMPLE_ANSI_MODULE = """\
module top_module (
    input  [7:0] data_in,
    output [7:0] data_out,
    input        clk,
    input        rst_n,
    output       valid
);
endmodule
"""

_MIXED_PORTS_MODULE = """\
module mixed_ports (
    input  [15:0] addr,
    output        ready,
    inout  [31:0] bus_data,
    input         enable
);
endmodule
"""

# Verilog-2001 style ports (direction+width on one line, name on next).
_PORT2001_MODULE = """\
module port2001_top (
    input  [7:0]      data_in,
    output [7:0]      data_out,
    input             clk,
    input             rst_n
);
    assign data_out = data_in;
endmodule
"""

# Port mapping style (Verilog-2001 instance with dot notation).
_PORTMAP_MODULE = """\
module portmap_wrapper (
    input  [7:0]      data_in,
    output [7:0]      data_out,
    input             clk,
    input             rst_n
);
    top_module u_top (
        .data_in(data_in),
        .data_out(data_out),
        .clk(clk),
        .rst_n(rst_n)
    );
endmodule
"""

# Module with no ports.
_EMPTY_MODULE = """\
module empty_module (
);
endmodule
"""

# Module with ambiguous width (expression in brackets).
_AMBIGUOUS_WIDTH_MODULE = """\
module ambiguous_width (
    input  [N-1:0]    wide_in,
    output [M:0]      wide_out,
    input             narrow
);
endmodule
"""

# No module declaration.
_NO_MODULE = """\
// Just a comment with no module.
wire foo;
"""

# Two modules with the same port name (defect: global dedup).
_TWO_MODULES_SAME_NAME = """\
module mod_a (
    input  [7:0] clk,
    output [7:0] data
);
endmodule
module mod_b (
    input  [7:0] clk,
    output [7:0] rst
);
endmodule
"""

# Inline ANSI header (defect: inline header yields no ports).
_INLINE_ANSI_MODULE = """\
module inline_mod(input [7:0] a, output [7:0] b); endmodule
"""

# Verilog-2001 separate declarations (not instance mappings).
_PORT2001_SEPARATE_DECL = """\
module separate_decl (
    input  [15:0] addr,
    output [31:0] data,
    input         enable,
    output        ready
);
endmodule
"""


# ---------------------------------------------------------------------------
# Tests: basic ANSI port extraction
# ---------------------------------------------------------------------------

def test_ansi_basic_ports_extracted():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    names = [p.port_name for p in result.ports]
    assert "data_in" in names
    assert "data_out" in names
    assert "clk" in names
    assert "rst_n" in names
    assert "valid" in names


def test_ansi_port_directions():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["data_in"].direction == "input"
    assert by_name["data_out"].direction == "output"
    assert by_name["clk"].direction == "input"
    assert by_name["rst_n"].direction == "input"
    assert by_name["valid"].direction == "output"


def test_ansi_explicit_width_text():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["data_in"].width_text == "[7:0]"
    assert by_name["data_out"].width_text == "[7:0]"
    # Ports without explicit width have None.
    assert by_name["clk"].width_text is None
    assert by_name["rst_n"].width_text is None
    assert by_name["valid"].width_text is None


def test_ansi_ambiguous_flag():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Ports with explicit width are not ambiguous.
    assert by_name["data_in"].ambiguous is False
    assert by_name["data_out"].ambiguous is False
    # Ports without explicit width are ambiguous.
    assert by_name["clk"].ambiguous is True
    assert by_name["rst_n"].ambiguous is True
    assert by_name["valid"].ambiguous is True


# ---------------------------------------------------------------------------
# Tests: exact file:line source location (defect fix)
# ---------------------------------------------------------------------------

def test_source_location_uses_real_file_path():
    """source_location must contain the passed file_path, not literal 'file:'."""
    result = extract_port_clues("my_design/top.sv", _SIMPLE_ANSI_MODULE, _REV)
    for p in result.ports:
        assert p.source_location.startswith("my_design/top.sv:")


def test_source_location_exact_line_number():
    """Each port's source_location must reference its actual line number."""
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # data_in is on line 2 (module on line 1)
    assert by_name["data_in"].source_location == "test.sv:2"
    # data_out is on line 3
    assert by_name["data_out"].source_location == "test.sv:3"
    # clk is on line 4
    assert by_name["clk"].source_location == "test.sv:4"


def test_source_location_inline_header():
    """Inline ANSI header ports should reference the module declaration line."""
    result = extract_port_clues("test.sv", _INLINE_ANSI_MODULE, _REV)
    for p in result.ports:
        assert p.source_location == "test.sv:1"


# ---------------------------------------------------------------------------
# Tests: two-module duplicate port name (defect fix)
# ---------------------------------------------------------------------------

def test_two_modules_same_port_not_globally_deduplicated():
    """Ports with the same name in different modules must both be retained."""
    result = extract_port_clues("test.sv", _TWO_MODULES_SAME_NAME, _REV)
    names = [p.port_name for p in result.ports]
    # Both 'clk' ports should be present (from mod_a and mod_b).
    assert names.count("clk") == 2
    assert names.count("data") == 1
    assert names.count("rst") == 1
    assert len(result.ports) == 4


def test_two_modules_preserve_module_identity():
    """Each public port clue carries its module identity."""
    result = extract_port_clues("test.sv", _TWO_MODULES_SAME_NAME, _REV)
    clk_ports = [p for p in result.ports if p.port_name == "clk"]
    assert len(clk_ports) == 2
    assert {p.module_name for p in clk_ports} == {"mod_a", "mod_b"}
    # Both ports also have distinct source locations.
    locations = {p.source_location for p in clk_ports}
    assert len(locations) == 2  # different lines = different locations


# ---------------------------------------------------------------------------
# Tests: inline ANSI header (defect fix)
# ---------------------------------------------------------------------------

def test_inline_ansi_header_parses_ports():
    """Module with inline (input/output) header must yield port clues."""
    result = extract_port_clues("test.sv", _INLINE_ANSI_MODULE, _REV)
    names = [p.port_name for p in result.ports]
    assert "a" in names
    assert "b" in names
    assert len(result.ports) == 2


def test_inline_ansi_header_direction():
    """Inline ANSI header ports must have correct direction."""
    result = extract_port_clues("test.sv", _INLINE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["a"].direction == "input"
    assert by_name["b"].direction == "output"


def test_inline_ansi_header_width():
    """Inline ANSI header ports must capture explicit width."""
    result = extract_port_clues("test.sv", _INLINE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["a"].width_text == "[7:0]"
    assert by_name["b"].width_text == "[7:0]"
    assert by_name["a"].ambiguous is False
    assert by_name["b"].ambiguous is False


# ---------------------------------------------------------------------------
# Tests: mixed directions
# ---------------------------------------------------------------------------

def test_mixed_directions():
    result = extract_port_clues("test.sv", _MIXED_PORTS_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["addr"].direction == "input"
    assert by_name["ready"].direction == "output"
    assert by_name["bus_data"].direction == "inout"
    assert by_name["enable"].direction == "input"


def test_mixed_widths():
    result = extract_port_clues("test.sv", _MIXED_PORTS_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["addr"].width_text == "[15:0]"
    assert by_name["bus_data"].width_text == "[31:0]"
    assert by_name["ready"].width_text is None
    assert by_name["enable"].width_text is None


# ---------------------------------------------------------------------------
# Tests: Verilog-2001 style ports (defect fix - separate declarations)
# ---------------------------------------------------------------------------

def test_port2001_separate_declarations():
    """Verilog-2001 separate input/output declarations must be parsed."""
    result = extract_port_clues("test.sv", _PORT2001_SEPARATE_DECL, _REV)
    names = [p.port_name for p in result.ports]
    assert "addr" in names
    assert "data" in names
    assert "enable" in names
    assert "ready" in names
    assert len(result.ports) == 4


def test_port2001_separate_directions():
    """Verilog-2001 separate declarations must carry correct direction."""
    result = extract_port_clues("test.sv", _PORT2001_SEPARATE_DECL, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["addr"].direction == "input"
    assert by_name["data"].direction == "output"
    assert by_name["enable"].direction == "input"
    assert by_name["ready"].direction == "output"


def test_port2001_separate_widths():
    """Verilog-2001 separate declarations must capture width when present."""
    result = extract_port_clues("test.sv", _PORT2001_SEPARATE_DECL, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["addr"].width_text == "[15:0]"
    assert by_name["data"].width_text == "[31:0]"
    assert by_name["enable"].width_text is None
    assert by_name["ready"].width_text is None


# ---------------------------------------------------------------------------
# Tests: port mapping (instance instantiation)
# ---------------------------------------------------------------------------

def test_portmap_extraction():
    result = extract_port_clues("test.sv", _PORTMAP_MODULE, _REV)
    names = [p.port_name for p in result.ports]
    assert "data_in" in names
    assert "data_out" in names
    assert "clk" in names
    assert "rst_n" in names


def test_portmap_directions():
    result = extract_port_clues("test.sv", _PORTMAP_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["data_in"].direction == "input"
    assert by_name["data_out"].direction == "output"
    assert by_name["clk"].direction == "input"
    assert by_name["rst_n"].direction == "input"


# ---------------------------------------------------------------------------
# Tests: empty module
# ---------------------------------------------------------------------------

def test_empty_module_no_ports():
    result = extract_port_clues("test.sv", _EMPTY_MODULE, _REV)
    assert result.ports == ()


# ---------------------------------------------------------------------------
# Tests: no module declaration
# ---------------------------------------------------------------------------

def test_no_module_no_ports():
    result = extract_port_clues("test.sv", _NO_MODULE, _REV)
    assert result.ports == ()


# ---------------------------------------------------------------------------
# Tests: ambiguous / expression widths
# ---------------------------------------------------------------------------

def test_ambiguous_width_expressions():
    """Widths with identifiers (not plain integers) are still extracted
    as explicit width text but remain ambiguous because the value is
    not statically resolvable."""
    result = extract_port_clues("test.sv", _AMBIGUOUS_WIDTH_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Expression-width ports still get width_text.
    assert by_name["wide_in"].width_text == "[N-1:0]"
    assert by_name["wide_out"].width_text == "[M:0]"
    # Their symbolic bounds are explicit but not statically resolved.
    assert by_name["wide_in"].ambiguous is True
    assert by_name["wide_out"].ambiguous is True
    # Narrow port has no width at all.
    assert by_name["narrow"].width_text is None
    assert by_name["narrow"].ambiguous is True


# ---------------------------------------------------------------------------
# Tests: Observation extraction (clue_type fixed to 'source')
# ---------------------------------------------------------------------------

def test_port_observations_use_source_clue_type():
    """Observations must use clue_type='source' so build_provisional_clues
    accepts them (not 'port' which is rejected)."""
    result = extract_port_observations("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    for obs in result:
        assert obs.clue_type == "source"


def test_port_observations_basic():
    result = extract_port_observations("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    assert len(result) > 0
    for obs in result:
        assert obs.origin == "source_declaration"
        assert obs.source_revision == _REV
        assert ":" in obs.value or obs.value


def test_port_observations_direction_included():
    result = extract_port_observations("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    values = {obs.value for obs in result}
    assert "input:clk" in values
    assert "output:valid" in values
    assert "input:data_in" in values


def test_port_observations_consumer_accepts():
    """The full pipeline from observations to build_provisional_clues must work."""
    from processor_discover.core.provisional_clues import build_provisional_clues
    obs = extract_port_observations("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    # Should not raise ValueError for clue_type='source'
    clues = build_provisional_clues(obs, source_revision=_REV)
    assert len(clues) > 0


# ---------------------------------------------------------------------------
# Tests: input validation
# ---------------------------------------------------------------------------

def test_empty_file_path_raises():
    with pytest.raises(ValueError, match="file_path"):
        extract_port_clues("", _SIMPLE_ANSI_MODULE, _REV)


def test_non_string_content_raises():
    with pytest.raises(TypeError, match="content"):
        extract_port_clues("test.sv", 123, _REV)  # type: ignore


def test_empty_revision_raises():
    with pytest.raises(ValueError, match="source_revision"):
        extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, "")


# ---------------------------------------------------------------------------
# Tests: result shape
# ---------------------------------------------------------------------------

def test_result_has_required_fields():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    assert result.file_path == "test.sv"
    assert isinstance(result.ports, tuple)
    assert isinstance(result.diagnostics, tuple)
    assert result.source_revision == _REV


def test_port_clue_is_frozen_dataclass():
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    p = result.ports[0]
    assert isinstance(p, PortClue)
    # Verify immutability (frozen dataclass).
    with pytest.raises(Exception):
        p.port_name = "modified"  # type: ignore


def test_no_protocol_inference():
    """A suggestive name like 'clk' or 'rst_n' must NOT be promoted to a
    validated protocol or connection.  The extractor only records direction
    and width."""
    result = extract_port_clues("test.sv", _SIMPLE_ANSI_MODULE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Only basic fields; no protocol or connection fields.
    for p in result.ports:
        assert not hasattr(p, "protocol")
        assert not hasattr(p, "connection")
        assert not hasattr(p, "topology")


# Real Verilog-2001 and inline source shapes that must not leak body tokens.
def test_inline_header_stops_at_semicolon():
    result = extract_port_clues(
        "top.sv", "module top(input clk, output valid); wire x; endmodule", _REV
    )
    assert [(p.module_name, p.port_name, p.direction) for p in result.ports] == [
        ("top", "clk", "input"), ("top", "valid", "output")
    ]
    assert all(p.source_location == "top.sv:1" for p in result.ports)


def test_legacy_header_uses_body_declarations_only_for_header_names():
    source = "module top(a,b); input a; output [3:0] b; wire x; endmodule"
    result = extract_port_clues("top.v", source, _REV)
    assert [(p.port_name, p.direction, p.width_text) for p in result.ports] == [
        ("a", "input", None), ("b", "output", "[3:0]")
    ]
    assert [p.ambiguous for p in result.ports] == [True, False]
    assert all(p.source_location == "top.v:1" for p in result.ports)


def test_two_inline_modules_do_not_leak_bodies():
    source = ("module one(input clk); wire x; endmodule\n"
              "module two(output clk); wire y; endmodule")
    result = extract_port_clues("pair.sv", source, _REV)
    assert [(p.module_name, p.port_name, p.direction, p.source_location)
            for p in result.ports] == [
        ("one", "clk", "input", "pair.sv:1"),
        ("two", "clk", "output", "pair.sv:2"),
    ]


def test_multiple_declarations_on_one_line_and_ansi_continuation():
    source = ("module legacy(a,b,c); input [7:0] a,b; output c; endmodule\n"
              "module modern(input [3:0] x,y, output logic z); endmodule")
    result = extract_port_clues("both.sv", source, _REV)
    assert [(p.module_name, p.port_name, p.direction, p.width_text)
            for p in result.ports] == [
        ("legacy", "a", "input", "[7:0]"),
        ("legacy", "b", "input", "[7:0]"),
        ("legacy", "c", "output", None),
        ("modern", "x", "input", "[3:0]"),
        ("modern", "y", "input", "[3:0]"),
        ("modern", "z", "output", None),
    ]


def test_unknown_body_direction_remains_unknown_and_junk_is_ignored():
    source = "module top(a,b); input a; wire b; assign b = a; endmodule"
    result = extract_port_clues("top.v", source, _REV)
    assert [(p.port_name, p.direction, p.ambiguous) for p in result.ports] == [
        ("a", "input", True), ("b", "", True)
    ]


def test_malformed_header_has_diagnostic_and_no_guessed_ports():
    result = extract_port_clues("bad.sv", "module bad(input a, output b; wire x; endmodule", _REV)
    assert result.ports == ()
    assert any("malformed port header" in message for message in result.diagnostics)


def test_comments_do_not_create_modules_or_ports():
    source = "// module fake(input ghost); endmodule\nmodule real(input a /*, output ghost */); endmodule"
    result = extract_port_clues("comments.sv", source, _REV)
    assert [(p.module_name, p.port_name) for p in result.ports] == [("real", "a")]
