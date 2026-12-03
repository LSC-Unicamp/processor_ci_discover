"""Focused tests for the VHDL generic declaration extractor.

Covers:
  * Ordinary integer / boolean generics with known defaults
  * Missing defaults (no default → known, no default value)
  * Entity identity — multiple entities in one file, same generic name
  * Unsupported complex syntax (ranges, arrays, composite types)
  * Unknown defaults (identifier references)
  * Interface contract (to_dict, accessor helpers)
"""

import pytest

from processor_discover.core.phase7_vhdl_parameters import (
    DISPOSITION_KNOWN,
    DISPOSITION_UNKNOWN,
    DISPOSITION_UNSUPPORTED,
    EntityGenerics,
    GenericDeclaration,
    VhdlGenericExtraction,
    extract_vhdl_generics,
    get_generics_for_entity,
    get_known_defaults,
)


# ── fixtures ─────────────────────────────────────────────────────────

_SIMPLE_ENTITY = """
entity CpuCore is
  generic (
    WIDTH   : integer := 8;
    ENABLE  : boolean := true;
    NAME    : string  := "cpu";
    DELAY   : time;
    FLAG    : bit
  );
  port (
    clk : in  std_logic;
    rst : in  std_logic
  );
end entity CpuCore;
"""

_MULTI_ENTITY_SAME_NAME = """
entity CpuCore is
  generic (
    WIDTH : integer := 8;
    MODE  : boolean := false
  );
end entity CpuCore;

architecture rtl of CpuCore is
begin
end architecture rtl;

entity CpuCore is
  generic (
    WIDTH : integer := 16;
    FLAGS : bit_vector := "00"
  );
end entity CpuCore;

architecture rtl2 of CpuCore is
begin
end architecture rtl2;
"""

_COMPLEX_UNSUPPORTED = """
entity Complex is
  generic (
    RANGE_VAL : natural range 0 to 255 := 128;
    ARRAY_T   : array (0 to 7) of std_logic := (others => '0');
    SIMPLE    : integer := 42
  );
end entity Complex;
"""

_IDENTIFIER_DEFAULT = """
entity IdDefault is
  generic (
    VAL : integer := DEFAULT_VAL;
    COUNT : positive := 1
  );
end entity IdDefault;
"""

_EMPTY_ENTITY = """
entity Empty is
end entity Empty;
"""

# ── tests ────────────────────────────────────────────────────────────

class TestSimpleEntity:
    """Ordinary integer / boolean generics with known defaults."""

    def test_extract_single_entity(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        assert result.entities[0].entity_name == "CpuCore"

    def test_integer_generic_with_default(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        width = result.entities[0].generics[0]
        assert width.generic_name == "WIDTH"
        assert width.written_type == "integer"
        assert width.default_text == "8"
        assert width.disposition == DISPOSITION_KNOWN
        assert width.default_status == DISPOSITION_KNOWN

    def test_boolean_generic_with_default(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        enable = result.entities[0].generics[1]
        assert enable.generic_name == "ENABLE"
        assert enable.written_type == "boolean"
        assert enable.default_text == "true"
        assert enable.disposition == DISPOSITION_KNOWN

    def test_string_generic_with_default(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        name = result.entities[0].generics[2]
        assert name.generic_name == "NAME"
        assert name.written_type == "string"
        assert name.default_text == '"cpu"'
        assert name.disposition == DISPOSITION_KNOWN

    def test_generic_without_default(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        delay = result.entities[0].generics[3]
        assert delay.generic_name == "DELAY"
        assert delay.default_text is None
        assert delay.disposition == DISPOSITION_KNOWN

    def test_bit_generic_without_default(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        flag = result.entities[0].generics[4]
        assert flag.generic_name == "FLAG"
        assert flag.written_type == "bit"
        assert flag.default_text is None
        assert flag.disposition == DISPOSITION_KNOWN

    def test_declared_order_preserved(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        names = [g.generic_name for g in result.entities[0].generics]
        assert names == ["WIDTH", "ENABLE", "NAME", "DELAY", "FLAG"]

    def test_source_file_and_line_numbers(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        width = result.entities[0].generics[0]
        assert width.source_file == str(f.resolve())
        assert width.line_number >= 1  # line numbers are 1-based


class TestEntityIdentity:
    """Multiple entities with the same generic name."""

    def test_two_entities_same_name_different_defaults(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 2
        assert result.entities[0].entity_name == "CpuCore"
        assert result.entities[1].entity_name == "CpuCore"
        # Same file, but different start lines distinguish them
        assert result.entities[0].entity_start_line != result.entities[1].entity_start_line

    def test_two_entities_have_correct_generics(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        result = extract_vhdl_generics([f])
        # First entity: WIDTH + MODE
        assert len(result.entities[0].generics) == 2
        assert result.entities[0].generics[0].generic_name == "WIDTH"
        assert result.entities[0].generics[0].default_text == "8"
        assert result.entities[0].generics[1].generic_name == "MODE"
        # Second entity: WIDTH + FLAGS
        assert len(result.entities[1].generics) == 2
        assert result.entities[1].generics[0].generic_name == "WIDTH"
        assert result.entities[1].generics[0].default_text == "16"
        assert result.entities[1].generics[1].generic_name == "FLAGS"

    def test_multiple_entities_same_generic_name_in_different_files(
        self, tmp_path
    ):
        f1 = tmp_path / "a.vhd"
        f1.write_text(_SIMPLE_ENTITY)
        f2 = tmp_path / "b.vhd"
        f2.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f1, f2])
        assert len(result.entities) == 2
        names = [e.entity_name for e in result.entities]
        assert names == ["CpuCore", "CpuCore"]


class TestUnsupportedComplexSyntax:
    """Ranges, arrays, and other unsupported constructs."""

    def test_range_type_is_unsupported(self, tmp_path):
        f = tmp_path / "complex.vhd"
        f.write_text(_COMPLEX_UNSUPPORTED)
        result = extract_vhdl_generics([f])
        range_val = result.entities[0].generics[0]
        assert range_val.generic_name == "RANGE_VAL"
        assert range_val.disposition == DISPOSITION_UNSUPPORTED
        assert range_val.default_status == DISPOSITION_UNSUPPORTED

    def test_array_type_is_unsupported(self, tmp_path):
        f = tmp_path / "complex.vhd"
        f.write_text(_COMPLEX_UNSUPPORTED)
        result = extract_vhdl_generics([f])
        array_t = result.entities[0].generics[1]
        assert array_t.generic_name == "ARRAY_T"
        assert array_t.disposition == DISPOSITION_UNSUPPORTED

    def test_simple_still_extracted_among_unsupported(self, tmp_path):
        f = tmp_path / "complex.vhd"
        f.write_text(_COMPLEX_UNSUPPORTED)
        result = extract_vhdl_generics([f])
        simple = result.entities[0].generics[2]
        assert simple.generic_name == "SIMPLE"
        assert simple.written_type == "integer"
        assert simple.default_text == "42"
        assert simple.disposition == DISPOSITION_KNOWN


class TestUnknownDefaults:
    """Identifier references that cannot be resolved statically."""

    def test_identifier_default_is_unknown(self, tmp_path):
        f = tmp_path / "iddef.vhd"
        f.write_text(_IDENTIFIER_DEFAULT)
        result = extract_vhdl_generics([f])
        val = result.entities[0].generics[0]
        assert val.generic_name == "VAL"
        assert val.default_text == "DEFAULT_VAL"
        assert val.disposition == DISPOSITION_UNKNOWN
        assert val.default_status == DISPOSITION_UNKNOWN

    def test_numeric_default_stays_known(self, tmp_path):
        f = tmp_path / "iddef.vhd"
        f.write_text(_IDENTIFIER_DEFAULT)
        result = extract_vhdl_generics([f])
        count = result.entities[0].generics[1]
        assert count.generic_name == "COUNT"
        assert count.default_text == "1"
        assert count.disposition == DISPOSITION_KNOWN


class TestEmptyEntity:
    """Entities with no generic clause."""

    def test_entity_without_generics(self, tmp_path):
        f = tmp_path / "empty.vhd"
        f.write_text(_EMPTY_ENTITY)
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 0


class TestInterfaceContract:
    """to_dict, accessor helpers, and data-class immutability."""

    def test_generic_declaration_to_dict(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        d = result.entities[0].generics[0].to_dict()
        assert isinstance(d, dict)
        assert d["generic_name"] == "WIDTH"
        assert d["disposition"] == DISPOSITION_KNOWN
        assert d["default_text"] == "8"
        assert "source_file" in d
        assert "line_number" in d

    def test_entity_generics_to_dict(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        d = result.entities[0].to_dict()
        assert isinstance(d, dict)
        assert d["entity_name"] == "CpuCore"
        assert len(d["generics"]) == 5
        assert isinstance(d["generics"], list)

    def test_extraction_to_dict(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        d = result.to_dict()
        assert isinstance(d, dict)
        assert "entities" in d
        assert len(d["entities"]) == 1

    def test_get_generics_for_entity_not_found(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        g = get_generics_for_entity(result, "NonExistent")
        assert g == ()

    def test_get_known_defaults(self, tmp_path):
        f = tmp_path / "simple.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = extract_vhdl_generics([f])
        defaults = get_known_defaults(result)
        assert defaults["WIDTH"] == "8"
        assert defaults["ENABLE"] == "true"
        assert defaults["NAME"] == '"cpu"'
        assert "DELAY" not in defaults  # no default value
        assert "FLAG" not in defaults

    def test_get_known_defaults_skips_unsupported(self, tmp_path):
        f = tmp_path / "complex.vhd"
        f.write_text(_COMPLEX_UNSUPPORTED)
        result = extract_vhdl_generics([f])
        defaults = get_known_defaults(result)
        assert "RANGE_VAL" not in defaults
        assert "ARRAY_T" not in defaults
        assert defaults["SIMPLE"] == "42"

    def test_dataclass_is_frozen(self):
        g = GenericDeclaration(
            entity_name="Test",
            generic_name="X",
            written_type="integer",
            default_text="1",
            default_status=DISPOSITION_KNOWN,
            source_file="test.vhd",
            line_number=1,
            disposition=DISPOSITION_KNOWN,
            confidence="high",
            entity_start_line=1,
        )
        with pytest.raises(Exception):
            g.generic_name = "changed"  # type: ignore[misc]


# ── high-probe tests for the reported bugs ──────────────────────────

class TestSingleLineEntity:
    """entity cpu is; generic (...); end entity; on one line."""

    def test_single_line_entity_yields_declaration(self, tmp_path):
        f = tmp_path / "one.vhd"
        f.write_text(
            'entity cpu is; generic (WIDTH : integer := 8); end entity cpu;'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        assert result.entities[0].entity_name == "cpu"
        assert len(result.entities[0].generics) == 1
        assert result.entities[0].generics[0].generic_name == "WIDTH"
        assert result.entities[0].generics[0].default_text == "8"

    def test_single_line_no_default(self, tmp_path):
        f = tmp_path / "one.vhd"
        f.write_text(
            'entity cpu is; generic (WIDTH : integer); end entity cpu;'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        g = result.entities[0].generics[0]
        assert g.generic_name == "WIDTH"
        assert g.default_text is None
        assert g.disposition == DISPOSITION_KNOWN


class TestStringDefaultOnNonStringType:
    """WIDTH : integer := \"oops\" must not be known."""

    def test_string_literal_on_integer_is_unsupported(self, tmp_path):
        f = tmp_path / "bad.vhd"
        f.write_text(
            'entity test is generic (WIDTH : integer := "oops"); end entity test;'
        )
        result = extract_vhdl_generics([f])
        g = result.entities[0].generics[0]
        assert g.generic_name == "WIDTH"
        assert g.written_type == "integer"
        assert g.default_text == '"oops"'
        assert g.disposition == DISPOSITION_UNSUPPORTED
        assert g.default_status == DISPOSITION_UNSUPPORTED

    def test_string_literal_on_boolean_is_unsupported(self, tmp_path):
        f = tmp_path / "bad.vhd"
        f.write_text(
            'entity test is generic (FLAG : boolean := "yes"); end entity test;'
        )
        result = extract_vhdl_generics([f])
        g = result.entities[0].generics[0]
        assert g.disposition == DISPOSITION_UNSUPPORTED

    def test_string_literal_on_string_is_known(self, tmp_path):
        f = tmp_path / "good.vhd"
        f.write_text(
            'entity test is generic (NAME : string := "hello"); end entity test;'
        )
        result = extract_vhdl_generics([f])
        g = result.entities[0].generics[0]
        assert g.disposition == DISPOSITION_KNOWN


class TestVHDLCommentsInGenerics:
    """Comments must not produce fake declarations."""

    def test_comment_after_default_stripped(self, tmp_path):
        f = tmp_path / "cmt.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (WIDTH : integer := 8; -- width in bits\n'
            '           HEIGHT : integer := 16);\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        names = [g.generic_name for g in result.entities[0].generics]
        assert names == ["WIDTH", "HEIGHT"]
        # WIDTH default must NOT contain comment text
        assert result.entities[0].generics[0].default_text == "8"

    def test_comment_line_not_parsed_as_declaration(self, tmp_path):
        f = tmp_path / "cmt.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (\n'
            '    -- WIDTH : integer := 999\n'
            '    WIDTH : integer := 8\n'
            '  );\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities[0].generics) == 1
        assert result.entities[0].generics[0].generic_name == "WIDTH"


class TestUnknownTypeWithDefault:
    """Unknown types should be unsupported regardless of default."""

    def test_unknown_type_string_default_unsupported(self, tmp_path):
        f = tmp_path / "unk.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (P : my_type := "val");\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        g = result.entities[0].generics[0]
        assert g.written_type == "my_type"
        assert g.disposition == DISPOSITION_UNSUPPORTED

    def test_unknown_type_numeric_default_unsupported(self, tmp_path):
        f = tmp_path / "unk.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (P : my_type := 42);\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        g = result.entities[0].generics[0]
        assert g.disposition == DISPOSITION_UNSUPPORTED


class TestMissingDefaultNotInKnownDefaults:
    """A missing default must not become a concrete selected value."""

    def test_no_default_excluded_from_known_defaults(self, tmp_path):
        f = tmp_path / "nod.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (WIDTH : integer);\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        defaults = get_known_defaults(result)
        assert "WIDTH" not in defaults


class TestDuplicateGenericNamesAcrossEntities:
    """Same generic name in different entities must not silently last-wins."""

    def test_duplicate_name_raises_value_error(self, tmp_path):
        f = tmp_path / "dup.vhd"
        f.write_text(
            'entity A is generic (WIDTH : integer := 8); end entity A;\n'
            'entity B is generic (WIDTH : integer := 16); end entity B;\n'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 2
        with pytest.raises(ValueError, match="Duplicate known default"):
            get_known_defaults(result)

    def test_same_name_same_entity_ok(self, tmp_path):
        """Same generic name within one entity is fine (different defaults)."""
        f = tmp_path / "dup.vhd"
        f.write_text(
            'entity A is\n'
            '  generic (WIDTH : integer := 8; WIDTH2 : integer := 16);\n'
            'end entity A;\n'
        )
        result = extract_vhdl_generics([f])
        defaults = get_known_defaults(result)
        assert defaults["WIDTH"] == "8"
        assert defaults["WIDTH2"] == "16"


class TestMalformedGenerics:
    """Malformed generic lines should not crash the parser."""

    def test_malformed_generic_line(self, tmp_path):
        f = tmp_path / "mal.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (BAD_LINE\n'
            '           WIDTH : integer := 8);\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        # BAD_LINE + WIDTH merged (no semicolon separator) → one unsupported
        names = [g.generic_name for g in result.entities[0].generics]
        assert "BAD_LINE" in names
        assert len(result.entities[0].generics) == 1
        assert result.entities[0].generics[0].disposition == DISPOSITION_UNSUPPORTED

    def test_port_clause_not_confused_for_generic(self, tmp_path):
        f = tmp_path / "prt.vhd"
        f.write_text(
            'entity test is\n'
            '  generic (WIDTH : integer := 8);\n'
            '  port (clk : in std_logic);\n'
            'end entity test;\n'
        )
        result = extract_vhdl_generics([f])
        assert len(result.entities) == 1
        assert len(result.entities[0].generics) == 1
        assert result.entities[0].generics[0].generic_name == "WIDTH"


def test_incompatible_literal_defaults_are_not_known(tmp_path):
    path = tmp_path / "incompatible.vhd"
    path.write_text(
        "entity e is generic (FLAG : boolean := 7; N : integer := 2.5; "
        "LABEL : string := 3; P : std_logic := true); end;"
    )
    generics = extract_vhdl_generics([path]).entities[0].generics
    assert [g.generic_name for g in generics] == ["FLAG", "N", "LABEL", "P"]
    assert [g.default_text for g in generics] == ["7", "2.5", "3", "true"]
    assert all(g.default_status == DISPOSITION_UNSUPPORTED for g in generics)
    assert get_known_defaults(extract_vhdl_generics([path])) == {}


def test_compatible_literal_defaults_remain_known(tmp_path):
    path = tmp_path / "compatible.vhd"
    path.write_text(
        'entity e is generic (N : integer := 7; FLAG : boolean := false; '
        'LABEL : string := "cpu"; P : std_logic := \'1\'); end entity e;'
    )
    generics = extract_vhdl_generics([path]).entities[0].generics
    assert [g.disposition for g in generics] == [DISPOSITION_KNOWN] * 4
    assert get_known_defaults(extract_vhdl_generics([path])) == {
        "N": "7", "FLAG": "false", "LABEL": '"cpu"', "P": "'1'",
    }


@pytest.mark.parametrize("ending", ["end;", "end entity;", "end entity e;", "end e;"])
def test_entity_end_prevents_component_generic_attribution(tmp_path, ending):
    path = tmp_path / "boundary.vhd"
    path.write_text(
        f"entity e is port(clk: in std_logic); {ending}\n"
        "architecture rtl of e is\n"
        "  component child is generic (BAD : integer := 7); end component;\n"
        "begin end architecture rtl;\n"
    )
    assert extract_vhdl_generics([path]).entities == ()


def test_entity_boundary_keeps_inline_and_multiline_identity(tmp_path):
    path = tmp_path / "identity.vhd"
    path.write_text(
        "entity first is generic (A : integer := 1); end;\n"
        "architecture rtl of first is component c is generic (BAD : integer := 7); "
        "end component; begin end architecture;\n"
        "entity second is\n"
        "  generic (\n"
        "    B : integer := (2 + 3); -- nested expression stays unknown\n"
        "    C : boolean := true\n"
        "  );\n"
        "end entity second;\n"
    )
    entities = extract_vhdl_generics([path]).entities
    assert [(e.entity_name, e.entity_start_line) for e in entities] == [
        ("first", 1), ("second", 3),
    ]
    assert [[g.generic_name for g in e.generics] for e in entities] == [["A"], ["B", "C"]]
    assert [g.line_number for g in entities[1].generics] == [5, 6]
    assert entities[1].generics[0].default_text == "(2 + 3)"
    assert entities[1].generics[0].disposition == DISPOSITION_UNKNOWN
