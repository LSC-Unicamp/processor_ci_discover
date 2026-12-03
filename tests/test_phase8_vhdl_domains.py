"""Focused tests for the VHDL generic domain-proposal adapter.

Covers:
  * Inline Boolean generics → false / true candidates
  * Constrained integer generics → seed, trial window, range bounds
  * Same-name different entities → each gets its own proposals
  * Unsupported default → unknown with reason
  * No component generics attributed to the selected entity
  * No enum inference from arbitrary identifiers
  * Source SHA-256 provenance
"""

import hashlib
from pathlib import Path

import pytest

from processor_discover.core.phase8_domain import DomainEvidence
from processor_discover.core.phase8_vhdl_domains import (
    VhdlDomainProposals,
    build_vhdl_domain_proposals,
    build_vhdl_domain_proposals_for_files,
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

_CONSTRAINED_INTEGER = """
entity ConstrainedInt is
  generic (
    COUNT : natural range 0 to 255 := 128;
    OFFSET : integer range -128 to 127 := 0;
    RAW_NAT : natural := 42
  );
end entity ConstrainedInt;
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

_UNSUPPORTED_DEFAULTS = """
entity Unsupported is
  generic (
    VAL     : integer := DEFAULT_VAL;
    RANGE_T : natural range 0 to 255 := (others => '0');
    COMPLEX : integer := (2 + 3);
    SIMPLE  : boolean := false
  );
end entity Unsupported;
"""

_COMPONENT_AFTER_ENTITY = """
entity Target is
  generic (
    A : integer := 1;
    B : boolean := true
  );
end entity Target;

architecture rtl of Target is
  component child is
    generic (BAD : integer := 7);
  end component;
begin
end architecture rtl;
"""

_NO_ENUM_INFERENCE = """
entity NoEnum is
  generic (
    MODE : std_logic := '0';
    FLAGS : std_logic_vector := "00"
  );
end entity NoEnum;
"""

# ── tests ────────────────────────────────────────────────────────────

class TestBooleanGenerics:
    """Boolean generics propose false / true candidates."""

    def test_boolean_generic_true_default(self, tmp_path):
        f = tmp_path / "bool.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        assert result.entity_name == "CpuCore"
        enable = result.proposals[1]  # WIDTH=0, ENABLE=1
        assert enable.evidence.name == "ENABLE"
        assert enable.evidence.value_type == "bool"
        assert enable.evidence.candidates == (False, True)
        assert enable.evidence.seed is True
        assert enable.evidence.domain_kind == "declared"
        assert enable.evidence.disposition == "searchable"
        assert enable.evidence.binding["kind"] == "vhdl_generic"
        assert enable.evidence.binding["target"] == "ENABLE"

    def test_boolean_generic_false_default(self, tmp_path):
        f = tmp_path / "bool.vhd"
        f.write_text(_SIMPLE_ENTITY)
        # Use an entity with false default
        f.write_text(
            'entity Test is\n'
            '  generic (FLAG : boolean := false);\n'
            'end entity Test;\n'
        )
        result = build_vhdl_domain_proposals([f], "Test")
        assert len(result.proposals) == 1
        flag = result.proposals[0]
        assert flag.evidence.name == "FLAG"
        assert flag.evidence.value_type == "bool"
        assert flag.evidence.candidates == (False, True)
        assert flag.evidence.seed is False

    def test_boolean_generic_no_default(self, tmp_path):
        f = tmp_path / "bool.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (FLAG : boolean);\n'
            'end entity Test;\n'
        )
        result = build_vhdl_domain_proposals([f], "Test")
        assert len(result.proposals) == 1
        flag = result.proposals[0]
        assert flag.evidence.name == "FLAG"
        assert flag.evidence.value_type == "bool"
        assert flag.evidence.candidates == (False, True)
        assert flag.evidence.seed is None


class TestConstrainedIntegerGenerics:
    """Integer / natural generics with compatible literal defaults."""

    def test_integer_with_default(self, tmp_path):
        f = tmp_path / "int.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        width = result.proposals[0]
        assert width.evidence.name == "WIDTH"
        assert width.evidence.value_type == "int"
        assert width.evidence.seed == 8
        # Trial window: [7, 8, 9]
        assert width.evidence.candidates == (7, 8, 9)
        assert width.evidence.domain_kind == "declared"
        assert width.evidence.disposition == "searchable"

    def test_constrained_integer_with_range(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = build_vhdl_domain_proposals([f], "ConstrainedInt")
        assert len(result.proposals) == 3

        # COUNT: natural range 0 to 255 := 128
        count = result.proposals[0]
        assert count.evidence.name == "COUNT"
        assert count.evidence.value_type == "range"
        assert count.evidence.seed == 128
        assert count.evidence.range_min == 0
        assert count.evidence.range_max == 255
        # Trial window [127, 128, 129] all within [0, 255]
        assert count.evidence.candidates == (127, 128, 129)

    def test_negative_range_integer(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = build_vhdl_domain_proposals([f], "ConstrainedInt")
        # OFFSET: integer range -128 to 127 := 0
        offset = result.proposals[1]
        assert offset.evidence.name == "OFFSET"
        assert offset.evidence.value_type == "range"
        assert offset.evidence.seed == 0
        assert offset.evidence.range_min == -128
        assert offset.evidence.range_max == 127
        assert offset.evidence.candidates == (-1, 0, 1)

    def test_natural_without_range(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = build_vhdl_domain_proposals([f], "ConstrainedInt")
        # RAW_NAT: natural := 42 (no explicit range)
        raw = result.proposals[2]
        assert raw.evidence.name == "RAW_NAT"
        assert raw.evidence.value_type == "int"
        assert raw.evidence.seed == 42
        assert raw.evidence.candidates == (41, 42, 43)
        assert raw.evidence.range_min is None
        assert raw.evidence.range_max is None

    def test_integer_no_default(self, tmp_path):
        f = tmp_path / "nod.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : integer);\n'
            'end entity Test;\n'
        )
        result = build_vhdl_domain_proposals([f], "Test")
        n = result.proposals[0]
        assert n.evidence.name == "N"
        assert n.evidence.value_type == "int"
        assert n.evidence.seed is None
        assert n.evidence.candidates == ()
        assert n.evidence.disposition == "searchable"
        assert "no default value" in (n.evidence.reason or "")


class TestSameNameDifferentEntities:
    """Same entity name in different files → separate proposals."""

    def test_separate_entities_in_same_file(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        # First entity (line ~2): WIDTH=8, MODE=false
        result1 = build_vhdl_domain_proposals([f], "CpuCore")
        # Note: both entities have same name; build_vhdl_domain_proposals
        # returns the first matching entity (by source order).
        assert result1.entity_name == "CpuCore"
        assert len(result1.proposals) == 2
        names = [p.evidence.name for p in result1.proposals]
        assert "WIDTH" in names
        assert "MODE" in names

    def test_build_all_entities(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        results = build_vhdl_domain_proposals_for_files([f])
        assert len(results) == 2
        # First entity: WIDTH=8, MODE=false
        assert results[0].entity_name == "CpuCore"
        assert len(results[0].proposals) == 2
        # Second entity: WIDTH=16, FLAGS
        assert results[1].entity_name == "CpuCore"
        assert len(results[1].proposals) == 2
        names2 = [p.evidence.name for p in results[1].proposals]
        assert "WIDTH" in names2
        assert "FLAGS" in names2

    def test_different_defaults_per_entity(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        results = build_vhdl_domain_proposals_for_files([f])
        # First entity: WIDTH=8
        assert results[0].proposals[0].evidence.seed == 8
        # Second entity: WIDTH=16
        assert results[1].proposals[0].evidence.seed == 16


class TestUnsupportedDefaults:
    """Unsupported expressions, unresolved types, conflicting declarations."""

    def test_identifier_default_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = build_vhdl_domain_proposals([f], "Unsupported")
        val = result.proposals[0]
        assert val.evidence.name == "VAL"
        assert val.evidence.value_type == "unknown"
        assert val.evidence.domain_kind == "unknown"
        assert val.evidence.disposition == "unknown"
        assert "unresolved default" in (val.evidence.reason or "")

    def test_unsupported_expression_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = build_vhdl_domain_proposals([f], "Unsupported")
        # COMPLEX: integer := (2 + 3)
        complex_prop = result.proposals[2]
        assert complex_prop.evidence.name == "COMPLEX"
        assert complex_prop.evidence.value_type == "unknown"
        assert complex_prop.evidence.disposition == "unknown"
        assert "unresolved default" in (complex_prop.evidence.reason or "")

    def test_simple_boolean_still_works_among_unsupported(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = build_vhdl_domain_proposals([f], "Unsupported")
        simple = result.proposals[3]
        assert simple.evidence.name == "SIMPLE"
        assert simple.evidence.value_type == "bool"
        assert simple.evidence.seed is False
        assert simple.evidence.disposition == "searchable"

    def test_range_type_expression_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = build_vhdl_domain_proposals([f], "Unsupported")
        # RANGE_T: natural range 0 to 255 := (others => '0')
        range_t = result.proposals[1]
        assert range_t.evidence.name == "RANGE_T"
        assert range_t.evidence.value_type == "unknown"
        assert range_t.evidence.disposition == "unknown"


class TestNoComponentGenericAttribution:
    """Component generics after an entity must not be attributed to it."""

    def test_component_generic_excluded(self, tmp_path):
        f = tmp_path / "comp.vhd"
        f.write_text(_COMPONENT_AFTER_ENTITY)
        result = build_vhdl_domain_proposals([f], "Target")
        assert len(result.proposals) == 2
        names = [p.evidence.name for p in result.proposals]
        assert names == ["A", "B"]
        assert "BAD" not in names


class TestNoEnumInference:
    """Arbitrary identifiers must not be inferred as enums."""

    def test_std_logic_not_inferred_as_enum(self, tmp_path):
        f = tmp_path / "noenum.vhd"
        f.write_text(_NO_ENUM_INFERENCE)
        result = build_vhdl_domain_proposals([f], "NoEnum")
        assert len(result.proposals) == 2
        mode = result.proposals[0]
        assert mode.evidence.name == "MODE"
        assert mode.evidence.value_type == "unknown"
        assert mode.evidence.disposition == "unknown"

    def test_std_logic_vector_not_inferred_as_enum(self, tmp_path):
        f = tmp_path / "noenum.vhd"
        f.write_text(_NO_ENUM_INFERENCE)
        result = build_vhdl_domain_proposals([f], "NoEnum")
        flags = result.proposals[1]
        assert flags.evidence.name == "FLAGS"
        assert flags.evidence.value_type == "unknown"


class TestSourceProvenance:
    """Source location and SHA-256 must be present and correct."""

    def test_source_sha256_present(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        assert result.source_sha256 == hashlib.sha256(
            _SIMPLE_ENTITY.encode("utf-8")
        ).hexdigest()

    def test_source_sha256_for_all_proposals(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        for p in result.proposals:
            assert p.evidence.source_sha256 == result.source_sha256

    def test_source_file_path_present(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        assert result.source_file == str(f.resolve())
        for p in result.proposals:
            assert p.source_file == str(f.resolve())

    def test_line_numbers_present(self, tmp_path):
        f = tmp_path / "lines.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        for p in result.proposals:
            assert p.line_number >= 1
            assert isinstance(p.line_number, int)


class TestBindingContract:
    """Binding kind must be vhdl_generic with target name."""

    def test_binding_kind_and_target(self, tmp_path):
        f = tmp_path / "bind.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        # Only searchable generics have a binding
        for p in result.proposals:
            if p.evidence.disposition == "searchable":
                binding = p.evidence.binding
                assert binding is not None
                assert binding["kind"] == "vhdl_generic"
                assert binding["target"] == p.evidence.name
            else:
                # Non-searchable generics (e.g. string, time, bit) have no binding
                assert p.evidence.binding is None

    def test_searchable_requires_binding(self, tmp_path):
        """Searchable dispositions must have a binding."""
        f = tmp_path / "bind.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        for p in result.proposals:
            if p.evidence.disposition == "searchable":
                assert p.evidence.binding is not None


class TestToDict:
    """JSON-serialisability of output structures."""

    def test_vhdl_domain_proposals_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        d = result.to_dict()
        assert isinstance(d, dict)
        assert d["entity_name"] == "CpuCore"
        assert isinstance(d["proposals"], list)
        assert len(d["proposals"]) == 5
        assert "source_sha256" in d

    def test_vhdl_domain_proposal_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        d = result.proposals[0].to_dict()
        assert isinstance(d, dict)
        assert "evidence" in d
        assert "source_file" in d
        assert "line_number" in d

    def test_evidence_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "CpuCore")
        d = result.proposals[0].evidence.to_dict()
        assert isinstance(d, dict)
        assert d["family"] == "vhdl_generic"
        assert d["domain_kind"] == "declared"
        assert "evidence_refs" in d
        assert isinstance(d["evidence_refs"], list)


class TestNonExistentEntity:
    """Requesting a non-existent entity returns empty proposals."""

    def test_missing_entity(self, tmp_path):
        f = tmp_path / "miss.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = build_vhdl_domain_proposals([f], "NonExistent")
        assert result.entity_name == "NonExistent"
        assert len(result.proposals) == 0
        assert result.source_sha256 == ""


class TestEntityBoundary:
    """Ensure component generics after an entity are not attributed."""

    def test_component_generic_not_in_entity(self, tmp_path):
        f = tmp_path / "boundary.vhd"
        f.write_text(
            "entity e is generic (A : integer := 1); end entity e;\n"
            "architecture rtl of e is\n"
            "  component child is generic (BAD : integer := 7); end component;\n"
            "begin end architecture rtl;\n"
        )
        result = build_vhdl_domain_proposals([f], "e")
        assert len(result.proposals) == 1
        assert result.proposals[0].evidence.name == "A"
        assert result.proposals[0].evidence.seed == 1
