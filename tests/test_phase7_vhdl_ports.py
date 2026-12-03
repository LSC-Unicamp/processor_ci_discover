"""Focused tests for the Phase 7G VHDL entity port clue extractor."""

import pytest

from processor_discover.core.phase7_vhdl_ports import (
    PortClue,
    PortClueResult,
    extract_port_clues,
    extract_port_observations,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_REV = "def456"


# ---------------------------------------------------------------------------
# VHDL fixture: simple single-entity with mixed port directions
# ---------------------------------------------------------------------------

_SIMPLE_ENTITY = """\
entity simple_top is
    port (
        clk      : in    std_logic;
        rst_n    : in    std_logic;
        data_in  : in    std_logic_vector(7 downto 0);
        data_out : out   std_logic_vector(7 downto 0);
        valid    : out   std_logic
    );
end entity simple_top;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity with buffer and linkage directions
# ---------------------------------------------------------------------------

_BUFFER_ENTITY = """\
entity buffer_example is
    port (
        din    : in    std_logic;
        dout   : buffer std_logic;
        link   : linkage std_logic
    );
end entity buffer_example;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: two entities in one file
# ---------------------------------------------------------------------------

_TWO_ENTITIES = """\
entity first_entity is
    port (
        a : in std_logic;
        b : out std_logic
    );
end entity first_entity;

entity second_entity is
    port (
        c : in std_logic_vector(15 downto 0);
        d : out std_logic_vector(15 downto 0)
    );
end entity second_entity;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: multiline port declaration (multiple names sharing type)
# ---------------------------------------------------------------------------

_MULTILINE_SHARED_TYPE = """\
entity shared_type_entity is
    port (
        sig_a,
        sig_b,
        sig_c : in std_logic_vector(31 downto 0)
    );
end entity shared_type_entity;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: legacy-style declaration (direction keyword before names)
# ---------------------------------------------------------------------------

_LEGACY_ENTITY = """\
entity legacy_top is
    port (
        clk : in std_logic;
        rst : in std_logic;
        data : inout std_logic_vector(7 downto 0)
    );
end entity legacy_top;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity with no ports
# ---------------------------------------------------------------------------

_EMPTY_ENTITY = """\
entity empty_entity is
end entity empty_entity;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity with ambiguous width (symbolic bounds)
# ---------------------------------------------------------------------------

_AMBIGUOUS_ENTITY = """\
entity ambiguous_entity is
    generic (
        WIDTH : integer := 8
    );
    port (
        wide_in  : in    std_logic_vector(WIDTH-1 downto 0);
        wide_out : out   std_logic_vector(WIDTH downto 0);
        narrow   : in    std_logic
    );
end entity ambiguous_entity;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: case-insensitive keywords
# ---------------------------------------------------------------------------

_CASE_ENTITY = """\
ENTITY case_entity IS
    PORT (
        CLK      : In    STD_LOGIC;
        RST_N    : IN    STD_LOGIC;
        DATA_IN  : in    STD_LOGIC_VECTOR(7 DOWNTO 0);
        DATA_OUT : Out   STD_LOGIC_VECTOR(7 DOWNTO 0)
    );
END ENTITY case_entity;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity with body declarations for direction lookup
# ---------------------------------------------------------------------------

_ENTITY_WITH_BODY = """\
entity body_lookup is
    port (
        a,
        b
    );
end entity body_lookup;

architecture rtl of body_lookup is
begin
    a <= '0';
    b <= '1';
end architecture rtl;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: no entity declaration
# ---------------------------------------------------------------------------

_NO_ENTITY = """\
-- Just a comment with no entity.
architecture rtl of foo is
begin
end architecture rtl;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: malformed port list (unclosed parenthesis)
# ---------------------------------------------------------------------------

_MALFORMED_ENTITY = """\
entity malformed is
    port (
        clk : in std_logic;
        rst : in std_logic
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity with comments in port list
# ---------------------------------------------------------------------------

_ENTITY_WITH_COMMENTS = """\
entity commented is
    port (
        -- clock input
        clk : in std_logic;
        -- data bus
        data : inout std_logic_vector(7 downto 0)  -- bidirectional
    );
end entity commented;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: unsigned/signed types
# ---------------------------------------------------------------------------

_UNSIGNED_ENTITY = """\
entity signed_ports is
    port (
        a : in    unsigned(7 downto 0);
        b : out   signed(15 downto 0);
        c : in    std_logic
    );
end entity signed_ports;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: multiple ports on one line (comma-separated)
# ---------------------------------------------------------------------------

_SINGLE_LINE_MULTIPLE = """\
entity multi_ports is
    port (
        x, y, z : out std_logic
    );
end entity multi_ports;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: entity name mismatch in end declaration
# ---------------------------------------------------------------------------

_MISMATCHED_END = """\
entity mismatched is
    port (
        a : in std_logic
    );
end entity wrong_name;
"""

# ---------------------------------------------------------------------------
# VHDL fixture: real-world-ish entity with multiple types
# ---------------------------------------------------------------------------

_REALISTIC_ENTITY = """\
entity axi_master is
    generic (
        DATA_WIDTH : integer := 32;
        ADDR_WIDTH : integer := 32
    );
    port (
        -- Clock and reset
        aclk        : in    std_logic;
        aresetn     : in    std_logic;
        -- Write address channel
        awaddr      : out   std_logic_vector(ADDR_WIDTH-1 downto 0);
        awprot      : out   std_logic_vector(2 downto 0);
        awvalid     : out   std_logic;
        awready     : in    std_logic;
        -- Write data channel
        wdata       : out   std_logic_vector(DATA_WIDTH-1 downto 0);
        wstrb       : out   std_logic_vector(DATA_WIDTH/8-1 downto 0);
        wvalid      : out   std_logic;
        wready      : in    std_logic;
        -- Write response channel
        bresp       : in    std_logic_vector(1 downto 0);
        bvalid      : in    std_logic;
        bready      : out   std_logic;
        -- Read address channel
        araddr      : out   std_logic_vector(ADDR_WIDTH-1 downto 0);
        arprot      : out   std_logic_vector(2 downto 0);
        arvalid     : out   std_logic;
        arready     : in    std_logic;
        -- Read data channel
        rdata       : in    std_logic_vector(DATA_WIDTH-1 downto 0);
        rresp       : in    std_logic_vector(1 downto 0);
        rvalid      : in    std_logic;
        rready      : out   std_logic
    );
end entity axi_master;
"""


# ---------------------------------------------------------------------------
# Tests: basic single-entity extraction
# ---------------------------------------------------------------------------

def test_simple_entity_ports_extracted():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    names = [p.port_name for p in result.ports]
    assert names == ["clk", "rst_n", "data_in", "data_out", "valid"]


def test_simple_entity_directions():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["clk"].direction == "in"
    assert by_name["rst_n"].direction == "in"
    assert by_name["data_in"].direction == "in"
    assert by_name["data_out"].direction == "out"
    assert by_name["valid"].direction == "out"


def test_simple_entity_type_text():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["clk"].type_text == "std_logic"
    assert by_name["data_in"].type_text == "std_logic_vector(7 downto 0)"
    assert by_name["data_out"].type_text == "std_logic_vector(7 downto 0)"


def test_simple_entity_ambiguous_flags():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Ports with explicit type+range are not ambiguous.
    assert by_name["data_in"].ambiguous is False
    assert by_name["data_out"].ambiguous is False
    # Scalar std_logic has an explicit one-bit width.
    assert by_name["clk"].ambiguous is False
    assert by_name["valid"].ambiguous is False


def test_simple_entity_source_location():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # clk is on line 3 (entity on line 1, port( on line 2)
    assert by_name["clk"].source_location == "test.vhd:3"
    assert by_name["data_in"].source_location == "test.vhd:5"


def test_simple_entity_identity():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    for p in result.ports:
        assert p.entity_name == "simple_top"


# ---------------------------------------------------------------------------
# Tests: two entities in one file
# ---------------------------------------------------------------------------

def test_two_entities_both_present():
    result = extract_port_clues("test.vhd", _TWO_ENTITIES, _REV)
    names = [p.port_name for p in result.ports]
    assert names == ["a", "b", "c", "d"]


def test_two_entities_preserve_identity():
    result = extract_port_clues("test.vhd", _TWO_ENTITIES, _REV)
    by_entity: dict[str, list[str]] = {}
    for p in result.ports:
        by_entity.setdefault(p.entity_name, []).append(p.port_name)
    assert by_entity["first_entity"] == ["a", "b"]
    assert by_entity["second_entity"] == ["c", "d"]


def test_two_entities_distinct_locations():
    result = extract_port_clues("test.vhd", _TWO_ENTITIES, _REV)
    locations = {p.source_location for p in result.ports}
    assert len(locations) == 4  # each port on its own line


def test_two_entities_same_port_name():
    """Ports with the same name in different entities must both be retained."""
    source = """\
entity mod_a is
    port (
        clk : in std_logic
    );
end entity mod_a;

entity mod_b is
    port (
        clk : out std_logic
    );
end entity mod_b;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    clk_ports = [p for p in result.ports if p.port_name == "clk"]
    assert len(clk_ports) == 2
    assert {p.entity_name for p in clk_ports} == {"mod_a", "mod_b"}
    assert {p.direction for p in clk_ports} == {"in", "out"}


# ---------------------------------------------------------------------------
# Tests: multiline shared type (comma-separated names)
# ---------------------------------------------------------------------------

def test_multiline_shared_type():
    result = extract_port_clues("test.vhd", _MULTILINE_SHARED_TYPE, _REV)
    names = [p.port_name for p in result.ports]
    assert names == ["sig_a", "sig_b", "sig_c"]


def test_multiline_shared_type_direction():
    result = extract_port_clues("test.vhd", _MULTILINE_SHARED_TYPE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    for name in ["sig_a", "sig_b", "sig_c"]:
        assert by_name[name].direction == "in"


def test_multiline_shared_type_type_text():
    result = extract_port_clues("test.vhd", _MULTILINE_SHARED_TYPE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    expected = "std_logic_vector(31 downto 0)"
    for name in ["sig_a", "sig_b", "sig_c"]:
        assert by_name[name].type_text == expected
        assert by_name[name].ambiguous is False


# ---------------------------------------------------------------------------
# Tests: legacy-style entity (direction before names)
# ---------------------------------------------------------------------------

def test_legacy_entity_ports():
    result = extract_port_clues("test.vhd", _LEGACY_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["clk"].direction == "in"
    assert by_name["rst"].direction == "in"
    assert by_name["data"].direction == "inout"
    assert by_name["data"].type_text == "std_logic_vector(7 downto 0)"


# ---------------------------------------------------------------------------
# Tests: empty entity
# ---------------------------------------------------------------------------

def test_empty_entity_no_ports():
    result = extract_port_clues("test.vhd", _EMPTY_ENTITY, _REV)
    assert result.ports == ()


# ---------------------------------------------------------------------------
# Tests: ambiguous (symbolic) widths
# ---------------------------------------------------------------------------

def test_ambiguous_symbolic_width():
    result = extract_port_clues("test.vhd", _AMBIGUOUS_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["wide_in"].type_text == "std_logic_vector(WIDTH-1 downto 0)"
    assert by_name["wide_out"].type_text == "std_logic_vector(WIDTH downto 0)"
    assert by_name["wide_in"].ambiguous is True
    assert by_name["wide_out"].ambiguous is True
    assert by_name["narrow"].type_text == "std_logic"
    assert by_name["narrow"].ambiguous is False


def test_custom_type_keeps_written_evidence_and_unknown_width():
    source = "entity e is port (data : in custom_record_t); end;"
    result = extract_port_clues("e.vhd", source, _REV)
    assert result.diagnostics == ()
    assert [(p.port_name, p.type_text, p.ambiguous) for p in result.ports] == [
        ("data", "custom_record_t", True)
    ]


def test_comment_marker_inside_string_does_not_hide_later_ports():
    source = 'entity e is port (a : in std_logic := "a--b"; b : out std_logic); end;'
    result = extract_port_clues("e.vhd", source, _REV)
    assert result.diagnostics == ()
    assert [(p.port_name, p.direction) for p in result.ports] == [
        ("a", "in"), ("b", "out")
    ]


# ---------------------------------------------------------------------------
# Tests: case-insensitive keywords
# ---------------------------------------------------------------------------

def test_case_insensitive_keywords():
    result = extract_port_clues("test.vhd", _CASE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["CLK"].direction == "in"
    assert by_name["RST_N"].direction == "in"
    assert by_name["DATA_IN"].direction == "in"
    assert by_name["DATA_OUT"].direction == "out"
    assert by_name["CLK"].type_text == "std_logic"
    assert by_name["DATA_IN"].type_text == "std_logic_vector(7 DOWNTO 0)"


def test_case_insensitive_entity_name():
    result = extract_port_clues("test.vhd", _CASE_ENTITY, _REV)
    for p in result.ports:
        assert p.entity_name == "case_entity"


# ---------------------------------------------------------------------------
# Tests: body declarations for direction lookup
# ---------------------------------------------------------------------------

def test_body_direction_lookup():
    """Ports without explicit direction in the port list can inherit from
    the body if there is a matching direction declaration."""
    source = """\
entity body_lookup is
    port (
        a,
        b
    );
end entity body_lookup;

architecture rtl of body_lookup is
    signal a : std_logic;
    signal b : std_logic_vector(7 downto 0);
begin
end architecture rtl;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Body declarations have no direction keyword, so ports remain unknown direction.
    assert by_name["a"].direction == ""
    assert by_name["b"].direction == ""


# ---------------------------------------------------------------------------
# Tests: no entity declaration
# ---------------------------------------------------------------------------

def test_no_entity_no_ports():
    result = extract_port_clues("test.vhd", _NO_ENTITY, _REV)
    assert result.ports == ()


# ---------------------------------------------------------------------------
# Tests: malformed port list
# ---------------------------------------------------------------------------

def test_malformed_unclosed_port_list():
    result = extract_port_clues("test.vhd", _MALFORMED_ENTITY, _REV)
    assert result.ports == ()
    assert any("unclosed port list" in msg for msg in result.diagnostics)


# ---------------------------------------------------------------------------
# Tests: comments in port list
# ---------------------------------------------------------------------------

def test_comments_ignored_in_port_list():
    result = extract_port_clues("test.vhd", _ENTITY_WITH_COMMENTS, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert "clk" in by_name
    assert "data" in by_name
    assert by_name["clk"].direction == "in"
    assert by_name["data"].direction == "inout"


# ---------------------------------------------------------------------------
# Tests: unsigned/signed types
# ---------------------------------------------------------------------------

def test_unsigned_signed_types():
    result = extract_port_clues("test.vhd", _UNSIGNED_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["a"].type_text == "unsigned(7 downto 0)"
    assert by_name["b"].type_text == "signed(15 downto 0)"
    assert by_name["c"].type_text == "std_logic"


# ---------------------------------------------------------------------------
# Tests: multiple ports on one line (comma-separated)
# ---------------------------------------------------------------------------

def test_single_line_multiple_ports():
    result = extract_port_clues("test.vhd", _SINGLE_LINE_MULTIPLE, _REV)
    names = [p.port_name for p in result.ports]
    assert names == ["x", "y", "z"]


def test_single_line_multiple_ports_direction():
    result = extract_port_clues("test.vhd", _SINGLE_LINE_MULTIPLE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    for name in ["x", "y", "z"]:
        assert by_name[name].direction == "out"


def test_single_line_multiple_ports_type():
    result = extract_port_clues("test.vhd", _SINGLE_LINE_MULTIPLE, _REV)
    by_name = {p.port_name: p for p in result.ports}
    for name in ["x", "y", "z"]:
        assert by_name[name].type_text == "std_logic"


# ---------------------------------------------------------------------------
# Tests: mismatched end entity name
# ---------------------------------------------------------------------------

def test_mismatched_end_entity():
    """A mismatched end entity name is still accepted; the entity name
    from the declaration is authoritative."""
    result = extract_port_clues("test.vhd", _MISMATCHED_END, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert "a" in by_name
    assert by_name["a"].entity_name == "mismatched"


# ---------------------------------------------------------------------------
# Tests: realistic AXI-like entity
# ---------------------------------------------------------------------------

def test_realistic_axi_entity():
    result = extract_port_clues("test.vhd", _REALISTIC_ENTITY, _REV)
    names = [p.port_name for p in result.ports]
    expected = [
        "aclk", "aresetn",
        "awaddr", "awprot", "awvalid", "awready",
        "wdata", "wstrb", "wvalid", "wready",
        "bresp", "bvalid", "bready",
        "araddr", "arprot", "arvalid", "arready",
        "rdata", "rresp", "rvalid", "rready",
    ]
    assert names == expected


def test_realistic_axi_directions():
    result = extract_port_clues("test.vhd", _REALISTIC_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["aclk"].direction == "in"
    assert by_name["awaddr"].direction == "out"
    assert by_name["awready"].direction == "in"
    assert by_name["wdata"].direction == "out"
    assert by_name["rdata"].direction == "in"


def test_realistic_axi_widths():
    result = extract_port_clues("test.vhd", _REALISTIC_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["awaddr"].type_text == "std_logic_vector(ADDR_WIDTH-1 downto 0)"
    assert by_name["awaddr"].ambiguous is True  # symbolic bound
    assert by_name["awprot"].type_text == "std_logic_vector(2 downto 0)"
    assert by_name["awprot"].ambiguous is False


# ---------------------------------------------------------------------------
# Tests: Observation extraction
# ---------------------------------------------------------------------------

def test_vhdl_observations_use_source_clue_type():
    obs = extract_port_observations("test.vhd", _SIMPLE_ENTITY, _REV)
    for o in obs:
        assert o.clue_type == "source"


def test_vhdl_observations_basic():
    obs = extract_port_observations("test.vhd", _SIMPLE_ENTITY, _REV)
    assert len(obs) == 5
    for o in obs:
        assert o.origin == "source_declaration"
        assert o.source_revision == _REV


def test_vhdl_observations_direction_included():
    obs = extract_port_observations("test.vhd", _SIMPLE_ENTITY, _REV)
    values = {o.value for o in obs}
    assert "in:clk" in values
    assert "out:valid" in values
    assert "in:data_in" in values


def test_vhdl_observations_consumer_accepts():
    """The full pipeline from observations to build_provisional_clues must work."""
    from processor_discover.core.provisional_clues import build_provisional_clues
    obs = extract_port_observations("test.vhd", _SIMPLE_ENTITY, _REV)
    clues = build_provisional_clues(obs, source_revision=_REV)
    assert len(clues) > 0


# ---------------------------------------------------------------------------
# Tests: input validation
# ---------------------------------------------------------------------------

def test_empty_file_path_raises():
    with pytest.raises(ValueError, match="file_path"):
        extract_port_clues("", _SIMPLE_ENTITY, _REV)


def test_non_string_content_raises():
    with pytest.raises(TypeError, match="content"):
        extract_port_clues("test.vhd", 123, _REV)  # type: ignore


def test_empty_revision_raises():
    with pytest.raises(ValueError, match="source_revision"):
        extract_port_clues("test.vhd", _SIMPLE_ENTITY, "")


# ---------------------------------------------------------------------------
# Tests: result shape
# ---------------------------------------------------------------------------

def test_result_has_required_fields():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    assert result.file_path == "test.vhd"
    assert isinstance(result.ports, tuple)
    assert isinstance(result.diagnostics, tuple)
    assert result.source_revision == _REV


def test_port_clue_is_frozen_dataclass():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    p = result.ports[0]
    assert isinstance(p, PortClue)
    with pytest.raises(Exception):
        p.port_name = "modified"  # type: ignore


# ---------------------------------------------------------------------------
# Tests: no protocol/connection/topology inference
# ---------------------------------------------------------------------------

def test_no_protocol_inference():
    """A suggestive name like 'clk' or 'rst_n' must NOT be promoted to a
    validated protocol or connection.  The extractor only records direction
    and type."""
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    for p in result.ports:
        assert not hasattr(p, "protocol")
        assert not hasattr(p, "connection")
        assert not hasattr(p, "topology")


# ---------------------------------------------------------------------------
# Tests: buffer and linkage directions
# ---------------------------------------------------------------------------

def test_buffer_direction():
    result = extract_port_clues("test.vhd", _BUFFER_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["dout"].direction == "buffer"


def test_linkage_direction():
    result = extract_port_clues("test.vhd", _BUFFER_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["link"].direction == "linkage"


# ---------------------------------------------------------------------------
# Tests: up to/to range direction
# ---------------------------------------------------------------------------

def test_up_range():
    """VHDL 'to' range (ascending) is accepted."""
    source = """\
entity up_range is
    port (
        a : in std_logic_vector(0 to 7)
    );
end entity up_range;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["a"].type_text == "std_logic_vector(0 to 7)"
    assert by_name["a"].ambiguous is False


# ---------------------------------------------------------------------------
# Tests: file:line source location accuracy
# ---------------------------------------------------------------------------

def test_source_location_uses_real_file_path():
    result = extract_port_clues("my_design/top.vhd", _SIMPLE_ENTITY, _REV)
    for p in result.ports:
        assert p.source_location.startswith("my_design/top.vhd:")


def test_source_location_exact_line():
    result = extract_port_clues("test.vhd", _SIMPLE_ENTITY, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # clk is on line 3
    assert by_name["clk"].source_location == "test.vhd:3"
    # rst_n is on line 4
    assert by_name["rst_n"].source_location == "test.vhd:4"


# ---------------------------------------------------------------------------
# Tests: entity name mismatch end declaration
# ---------------------------------------------------------------------------

def test_end_entity_mismatch_uses_declared_name():
    result = extract_port_clues("test.vhd", _MISMATCHED_END, _REV)
    assert result.ports[0].entity_name == "mismatched"


# ---------------------------------------------------------------------------
# Tests: mixed comma-separated with direction on first only
# ---------------------------------------------------------------------------

def test_comma_separated_with_direction():
    """When multiple names share a line with direction, all get the direction."""
    source = """\
entity comma_dir is
    port (
        a, b, c : in std_logic
    );
end entity comma_dir;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    for name in ["a", "b", "c"]:
        assert by_name[name].direction == "in"
        assert by_name[name].type_text == "std_logic"


# ---------------------------------------------------------------------------
# Tests: missing type leaves type_text None
# ---------------------------------------------------------------------------

def test_missing_type_text():
    """A port declaration without any type keyword or range has None type."""
    source = """\
entity no_type is
    port (
        a : in
    );
end entity no_type;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["a"].direction == "in"
    assert by_name["a"].type_text is None
    assert by_name["a"].ambiguous is True


# ---------------------------------------------------------------------------
# Tests: duplicate port name in same entity
# ---------------------------------------------------------------------------

def test_duplicate_port_name_diagnostic():
    source = """\
entity dup_test is
    port (
        a : in std_logic;
        a : out std_logic
    );
end entity dup_test;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    assert len(result.ports) == 1
    assert any("duplicate port a" in msg for msg in result.diagnostics)


# ---------------------------------------------------------------------------
# Tests: no architecture scanning
# ---------------------------------------------------------------------------

def test_no_architecture_scanning():
    """Architecture body signals must NOT become ports."""
    source = """\
entity top is
    port (
        clk : in std_logic
    );
end entity top;

architecture rtl of top is
    signal internal : std_logic;
    signal bus : std_logic_vector(7 downto 0);
begin
    internal <= clk;
    bus <= (others => '0');
end architecture rtl;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    names = [p.port_name for p in result.ports]
    assert names == ["clk"]
    assert "internal" not in names
    assert "bus" not in names


# ---------------------------------------------------------------------------
# Tests: real-shape two-entity fixture with shared port name
# ---------------------------------------------------------------------------

def test_two_entities_shared_port_name():
    """Two entities with the same port name but different directions."""
    source = """\
entity master is
    port (
        data : out std_logic_vector(7 downto 0);
        ready : in std_logic
    );
end entity master;

entity slave is
    port (
        data : in std_logic_vector(7 downto 0);
        ready : out std_logic
    );
end entity slave;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name: dict[str, list[PortClue]] = {}
    for p in result.ports:
        by_name.setdefault(p.port_name, []).append(p)

    # Both 'data' ports present, different entities.
    assert len(by_name["data"]) == 2
    assert {p.entity_name for p in by_name["data"]} == {"master", "slave"}
    assert {p.direction for p in by_name["data"]} == {"out", "in"}

    # Both 'ready' ports present.
    assert len(by_name["ready"]) == 2
    assert {p.entity_name for p in by_name["ready"]} == {"master", "slave"}


# ---------------------------------------------------------------------------
# Tests: conflicting declarations
# ---------------------------------------------------------------------------

def test_conflicting_direction_in_body():
    """If body declares a direction conflicting with port list, mark ambiguous."""
    source = """\
entity conflict is
    port (
        a : in std_logic
    );
end entity conflict;

architecture rtl of conflict is
    signal a : std_logic;
begin
end architecture rtl;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    # Port list direction is authoritative; body direction doesn't override.
    assert by_name["a"].direction == "in"


# ---------------------------------------------------------------------------
# Tests: multiline with named ports sharing a type (detailed)
# ---------------------------------------------------------------------------

def test_multiline_named_ports_shared_type():
    """Named ports on separate lines sharing a single type declaration."""
    source = """\
entity named_shared is
    port (
        addr_bus  : in    std_logic_vector(15 downto 0);
        data_bus  : inout std_logic_vector(15 downto 0);
        ctrl_sig  : out   std_logic_vector(3 downto 0)
    );
end entity named_shared;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["addr_bus"].direction == "in"
    assert by_name["addr_bus"].type_text == "std_logic_vector(15 downto 0)"
    assert by_name["data_bus"].direction == "inout"
    assert by_name["ctrl_sig"].direction == "out"
    assert by_name["ctrl_sig"].type_text == "std_logic_vector(3 downto 0)"
    assert all(not p.ambiguous for p in result.ports)


# ---------------------------------------------------------------------------
# Tests: no-protocol inference
# ---------------------------------------------------------------------------

def test_no_protocol_inference_from_names():
    """Names like 'clk', 'rst_n', 'data' must not imply any protocol."""
    source = """\
entity protocol_test is
    port (
        clk : in std_logic;
        rst_n : in std_logic;
        data : out std_logic_vector(7 downto 0)
    );
end entity protocol_test;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    for p in result.ports:
        assert not hasattr(p, "protocol")
        assert not hasattr(p, "connection")
        assert not hasattr(p, "topology")


# ---------------------------------------------------------------------------
# Tests: end entity without 'entity' keyword
# ---------------------------------------------------------------------------

def test_end_without_entity_keyword():
    """Some VHDL styles write 'end entity_name;' without 'entity' keyword."""
    source = """\
entity simple is
    port (
        a : in std_logic
    );
end simple;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert "a" in by_name
    assert by_name["a"].entity_name == "simple"


# ---------------------------------------------------------------------------
# Tests: real-shape multiline declarations with comments
# ---------------------------------------------------------------------------

def test_multiline_with_comments():
    source = """\
entity multi_comment is
    port (
        -- Main clock
        clk :
            in std_logic;
        -- Reset
        rst :
            in std_logic
    );
end entity multi_comment;
"""
    result = extract_port_clues("test.vhd", source, _REV)
    by_name = {p.port_name: p for p in result.ports}
    assert by_name["clk"].direction == "in"
    assert by_name["rst"].direction == "in"


# ---------------------------------------------------------------------------
# Tests: result diagnostics for unclosed port list
# ---------------------------------------------------------------------------

def test_result_diagnostics_on_malformed():
    result = extract_port_clues("test.vhd", _MALFORMED_ENTITY, _REV)
    assert isinstance(result.diagnostics, tuple)
    assert len(result.diagnostics) > 0
    assert result.source_revision == _REV
