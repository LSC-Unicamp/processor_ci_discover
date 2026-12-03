"""Focused tests for the VHDL generic domain-proposal adapter.

Covers:
  * Inline Boolean generics → false / true candidates
  * Constrained integer generics → seed, trial window, range bounds
  * Same-name different entities → each gets its own proposals
  * Unsupported default → unknown with reason
  * No component generics attributed to the selected entity
  * No enum inference from arbitrary identifiers
  * Source SHA-256 provenance
  * Boolean with unresolved identifier → unknown (not searchable false)
  * Negative integer trial window includes negatives
  * Positive type: no zero candidate
  * Natural type: negative seed fails closed as unknown
  * Duplicate entity ambiguity detection
  * Repository root validation
  * Trial-window domain_kind for integers without explicit range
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

# ── helpers ──────────────────────────────────────────────────────────

def _make_family() -> str:
    """Return a non-empty family name for test use."""
    return "vhdl_generic"


def _build(f, entity_name, tmp_path, *, family=None,
           repository_root=None, selected_file=None):
    """Helper to call build_vhdl_domain_proposals with required params."""
    return build_vhdl_domain_proposals(
        [f], entity_name,
        family=family or _make_family(),
        repository_root=repository_root or tmp_path,
        selected_file=selected_file,
    )


# ── tests ────────────────────────────────────────────────────────────

class TestBooleanGenerics:
    """Boolean generics propose false / true candidates."""

    def test_boolean_generic_true_default(self, tmp_path):
        f = tmp_path / "bool.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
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
        result = _build(f, "Test", tmp_path)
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
        result = _build(f, "Test", tmp_path)
        assert len(result.proposals) == 1
        flag = result.proposals[0]
        assert flag.evidence.name == "FLAG"
        assert flag.evidence.value_type == "bool"
        assert flag.evidence.candidates == (False, True)
        assert flag.evidence.seed is None

    def test_boolean_unresolved_identifier_is_unknown(self, tmp_path):
        """Boolean with an unresolved identifier stays unknown, not searchable false."""
        f = tmp_path / "bool.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (FLAG : boolean := SOME_CONST);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        assert len(result.proposals) == 1
        flag = result.proposals[0]
        assert flag.evidence.name == "FLAG"
        assert flag.evidence.value_type == "unknown"
        assert flag.evidence.domain_kind == "unknown"
        assert flag.evidence.disposition == "unknown"
        assert "unresolved default" in (flag.evidence.reason or "")
        assert flag.evidence.seed is None


class TestConstrainedIntegerGenerics:
    """Integer / natural generics with compatible literal defaults."""

    def test_integer_with_default(self, tmp_path):
        f = tmp_path / "int.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        width = result.proposals[0]
        assert width.evidence.name == "WIDTH"
        assert width.evidence.value_type == "int"
        assert width.evidence.seed == 8
        assert width.evidence.candidates == (8, 7, 9)
        # No explicit subtype range → trial_window
        assert width.evidence.domain_kind == "trial_window"
        assert width.evidence.disposition == "searchable"

    def test_constrained_integer_with_range(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = _build(f, "ConstrainedInt", tmp_path)
        assert len(result.proposals) == 3

        # COUNT: natural range 0 to 255 := 128
        count = result.proposals[0]
        assert count.evidence.name == "COUNT"
        assert count.evidence.value_type == "range"
        assert count.evidence.seed == 128
        assert count.evidence.range_min == 0
        assert count.evidence.range_max == 255
        assert count.evidence.candidates[0] == 128
        assert len(count.evidence.candidates) == 32
        assert all(0 <= value <= 255 for value in count.evidence.candidates)
        # Explicit subtype range → declared
        assert count.evidence.domain_kind == "declared"

    def test_negative_range_integer(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = _build(f, "ConstrainedInt", tmp_path)
        # OFFSET: integer range -128 to 127 := 0
        offset = result.proposals[1]
        assert offset.evidence.name == "OFFSET"
        assert offset.evidence.value_type == "range"
        assert offset.evidence.seed == 0
        assert offset.evidence.range_min == -128
        assert offset.evidence.range_max == 127
        assert offset.evidence.candidates[0] == 0
        assert len(offset.evidence.candidates) == 32

    def test_natural_without_range(self, tmp_path):
        f = tmp_path / "constrained.vhd"
        f.write_text(_CONSTRAINED_INTEGER)
        result = _build(f, "ConstrainedInt", tmp_path)
        # RAW_NAT: natural := 42 (no explicit range)
        raw = result.proposals[2]
        assert raw.evidence.name == "RAW_NAT"
        assert raw.evidence.value_type == "int"
        assert raw.evidence.seed == 42
        assert raw.evidence.candidates == (42, 41, 43)
        assert raw.evidence.range_min is None
        assert raw.evidence.range_max is None
        # No explicit range → trial_window
        assert raw.evidence.domain_kind == "trial_window"

    def test_integer_no_default(self, tmp_path):
        f = tmp_path / "nod.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : integer);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        n = result.proposals[0]
        assert n.evidence.name == "N"
        assert n.evidence.value_type == "int"
        assert n.evidence.seed is None
        assert n.evidence.candidates == ()
        assert n.evidence.disposition == "searchable"
        assert "no default value" in (n.evidence.reason or "")

    def test_negative_integer_trial_window(self, tmp_path):
        """Negative integer defaults produce trial windows including negatives."""
        f = tmp_path / "neg.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : integer := -2);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        assert len(result.proposals) == 1
        n = result.proposals[0]
        assert n.evidence.name == "N"
        assert n.evidence.value_type == "int"
        assert n.evidence.seed == -2
        assert n.evidence.candidates == (-2, -3, -1)
        assert n.evidence.domain_kind == "trial_window"

    def test_positive_type_no_zero_candidate(self, tmp_path):
        """Positive type with seed 1 must not produce zero as candidate."""
        f = tmp_path / "pos.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : positive := 1);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        assert len(result.proposals) == 1
        n = result.proposals[0]
        assert n.evidence.name == "N"
        assert n.evidence.value_type == "int"
        assert n.evidence.seed == 1
        # Positive lower bound 1 → candidates [1, 2] (no zero)
        assert n.evidence.candidates == (1, 2)
        assert 0 not in n.evidence.candidates

    def test_natural_negative_seed_fails_closed(self, tmp_path):
        """Natural type with a negative seed must fail closed as unknown."""
        f = tmp_path / "nat.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : natural := -5);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        assert len(result.proposals) == 1
        n = result.proposals[0]
        assert n.evidence.name == "N"
        assert n.evidence.value_type == "unknown"
        assert n.evidence.domain_kind == "unknown"
        assert n.evidence.disposition == "unknown"


class TestSameNameDifferentEntities:
    """Same entity name in different files → separate proposals."""

    def test_separate_entities_in_same_file(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        # Both entities have same name; ambiguity without selected_file.
        with pytest.raises(ValueError, match="Ambiguous entity name"):
            _build(f, "CpuCore", tmp_path)
        # A file discriminator cannot distinguish declarations in one file.
        with pytest.raises(ValueError, match="still contains multiple"):
            _build(f, "CpuCore", tmp_path, selected_file=str(f.resolve()))

    def test_build_all_entities(self, tmp_path):
        f = tmp_path / "multi.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        results = build_vhdl_domain_proposals_for_files(
            [f], family=_make_family(), repository_root=tmp_path,
        )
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
        results = build_vhdl_domain_proposals_for_files(
            [f], family=_make_family(), repository_root=tmp_path,
        )
        # First entity: WIDTH=8
        assert results[0].proposals[0].evidence.seed == 8
        # Second entity: WIDTH=16
        assert results[1].proposals[0].evidence.seed == 16


class TestUnsupportedDefaults:
    """Unsupported expressions, unresolved types, conflicting declarations."""

    def test_identifier_default_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = _build(f, "Unsupported", tmp_path)
        val = result.proposals[0]
        assert val.evidence.name == "VAL"
        assert val.evidence.value_type == "unknown"
        assert val.evidence.domain_kind == "unknown"
        assert val.evidence.disposition == "unknown"
        assert "unresolved default" in (val.evidence.reason or "")

    def test_unsupported_expression_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = _build(f, "Unsupported", tmp_path)
        # COMPLEX: integer := (2 + 3)
        complex_prop = result.proposals[2]
        assert complex_prop.evidence.name == "COMPLEX"
        assert complex_prop.evidence.value_type == "unknown"
        assert complex_prop.evidence.disposition == "unknown"
        assert "unresolved default" in (complex_prop.evidence.reason or "")

    def test_simple_boolean_still_works_among_unsupported(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = _build(f, "Unsupported", tmp_path)
        simple = result.proposals[3]
        assert simple.evidence.name == "SIMPLE"
        assert simple.evidence.value_type == "bool"
        assert simple.evidence.seed is False
        assert simple.evidence.disposition == "searchable"

    def test_range_type_expression_is_unknown(self, tmp_path):
        f = tmp_path / "unsupported.vhd"
        f.write_text(_UNSUPPORTED_DEFAULTS)
        result = _build(f, "Unsupported", tmp_path)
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
        result = _build(f, "Target", tmp_path)
        assert len(result.proposals) == 2
        names = [p.evidence.name for p in result.proposals]
        assert names == ["A", "B"]
        assert "BAD" not in names


class TestNoEnumInference:
    """Arbitrary identifiers must not be inferred as enums."""

    def test_std_logic_not_inferred_as_enum(self, tmp_path):
        f = tmp_path / "noenum.vhd"
        f.write_text(_NO_ENUM_INFERENCE)
        result = _build(f, "NoEnum", tmp_path)
        assert len(result.proposals) == 2
        mode = result.proposals[0]
        assert mode.evidence.name == "MODE"
        assert mode.evidence.value_type == "unknown"
        assert mode.evidence.disposition == "unknown"

    def test_std_logic_vector_not_inferred_as_enum(self, tmp_path):
        f = tmp_path / "noenum.vhd"
        f.write_text(_NO_ENUM_INFERENCE)
        result = _build(f, "NoEnum", tmp_path)
        flags = result.proposals[1]
        assert flags.evidence.name == "FLAGS"
        assert flags.evidence.value_type == "unknown"


class TestSourceProvenance:
    """Source location and SHA-256 must be present and correct."""

    def test_source_sha256_present(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        assert result.source_sha256 == hashlib.sha256(
            _SIMPLE_ENTITY.encode("utf-8")
        ).hexdigest()

    def test_source_sha256_for_all_proposals(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        for p in result.proposals:
            assert p.evidence.source_sha256 == result.source_sha256

    def test_source_file_path_present(self, tmp_path):
        f = tmp_path / "sha.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        assert result.source_file == str(f.resolve())
        for p in result.proposals:
            assert p.source_file == str(f.resolve())

    def test_line_numbers_present(self, tmp_path):
        f = tmp_path / "lines.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        for p in result.proposals:
            assert p.line_number >= 1
            assert isinstance(p.line_number, int)


class TestBindingContract:
    """Binding kind must be vhdl_generic with target name."""

    def test_binding_kind_and_target(self, tmp_path):
        f = tmp_path / "bind.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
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
        result = _build(f, "CpuCore", tmp_path)
        for p in result.proposals:
            if p.evidence.disposition == "searchable":
                assert p.evidence.binding is not None


class TestToDict:
    """JSON-serialisability of output structures."""

    def test_vhdl_domain_proposals_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        d = result.to_dict()
        assert isinstance(d, dict)
        assert d["entity_name"] == "CpuCore"
        assert isinstance(d["proposals"], list)
        assert len(d["proposals"]) == 5
        assert "source_sha256" in d

    def test_vhdl_domain_proposal_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        d = result.proposals[0].to_dict()
        assert isinstance(d, dict)
        assert "evidence" in d
        assert "source_file" in d
        assert "line_number" in d

    def test_evidence_to_dict(self, tmp_path):
        f = tmp_path / "dict.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        d = result.proposals[0].evidence.to_dict()
        assert isinstance(d, dict)
        assert d["family"] == _make_family()
        assert d["domain_kind"] == "trial_window"
        assert "evidence_refs" in d
        assert isinstance(d["evidence_refs"], list)


class TestNonExistentEntity:
    """Requesting a non-existent entity returns empty proposals."""

    def test_missing_entity(self, tmp_path):
        f = tmp_path / "miss.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "NonExistent", tmp_path)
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
        result = _build(f, "e", tmp_path)
        assert len(result.proposals) == 1
        assert result.proposals[0].evidence.name == "A"
        assert result.proposals[0].evidence.seed == 1


# ── new defect-correction tests ──────────────────────────────────────

class TestFamilyRequirement:
    """Family must be a non-empty string."""

    def test_empty_family_raises(self, tmp_path):
        f = tmp_path / "f.vhd"
        f.write_text(_SIMPLE_ENTITY)
        with pytest.raises(ValueError, match="family must be a non-empty string"):
            build_vhdl_domain_proposals(
                [f], "CpuCore", family="", repository_root=tmp_path,
            )

    def test_empty_family_for_files_raises(self, tmp_path):
        f = tmp_path / "f.vhd"
        f.write_text(_SIMPLE_ENTITY)
        with pytest.raises(ValueError, match="family must be a non-empty string"):
            build_vhdl_domain_proposals_for_files(
                [f], family="", repository_root=tmp_path,
            )


class TestRepositoryRootValidation:
    """File paths escaping the repository root are rejected."""

    def test_path_escapes_root_raises(self, tmp_path):
        f = tmp_path / "esc.vhd"
        f.write_text(_SIMPLE_ENTITY)
        # Use a different directory as root — f escapes it.
        other_root = tmp_path / "other"
        other_root.mkdir()
        with pytest.raises(ValueError, match="escapes repository root"):
            build_vhdl_domain_proposals(
                [f], "CpuCore", family=_make_family(), repository_root=other_root,
            )

    def test_symlink_target_escapes_root_raises(self, tmp_path):
        """Symlink targets escaping the root are also rejected."""
        root_dir = tmp_path / "root"
        root_dir.mkdir()
        esc_dir = tmp_path / "escape"
        esc_dir.mkdir()
        esc_file = esc_dir / "esc.vhd"
        esc_file.write_text(_SIMPLE_ENTITY)
        # Create symlink inside root pointing outside.
        link = root_dir / "link.vhd"
        link.symlink_to(esc_file)
        with pytest.raises(ValueError, match="escapes repository root"):
            build_vhdl_domain_proposals(
                [link], "CpuCore", family=_make_family(), repository_root=root_dir,
            )

    def test_path_inside_root_ok(self, tmp_path):
        f = tmp_path / "ok.vhd"
        f.write_text(_SIMPLE_ENTITY)
        result = _build(f, "CpuCore", tmp_path)
        assert result.entity_name == "CpuCore"


class TestDuplicateEntityAmbiguity:
    """Duplicate entity declarations with the same name require disambiguation."""

    def test_ambiguous_same_name_raises(self, tmp_path):
        f = tmp_path / "dup.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        with pytest.raises(ValueError, match="Ambiguous entity name"):
            _build(f, "CpuCore", tmp_path)

    def test_selected_file_disambiguates(self, tmp_path):
        f = tmp_path / "dup.vhd"
        g = tmp_path / "other.vhd"
        f.write_text('entity CpuCore is generic (N : integer := 1); end CpuCore;')
        g.write_text('entity CpuCore is generic (N : integer := 2); end CpuCore;')
        result = build_vhdl_domain_proposals(
            [f, g], "CpuCore", family=_make_family(),
            repository_root=tmp_path, selected_file=str(f.resolve()),
        )
        assert result.entity_name == "CpuCore"
        assert result.proposals[0].evidence.seed == 1

    def test_selected_file_still_ambiguous_raises(self, tmp_path):
        f = tmp_path / "dup.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        with pytest.raises(ValueError, match="still contains multiple"):
            _build(f, "CpuCore", tmp_path, selected_file=str(f.resolve()))

    def test_selected_file_not_found_raises(self, tmp_path):
        f = tmp_path / "dup.vhd"
        f.write_text(_MULTI_ENTITY_SAME_NAME)
        with pytest.raises(FileNotFoundError, match="selected_file"):
            _build(f, "CpuCore", tmp_path, selected_file="/no/such/file.vhd")


class TestTrialWindowDomainKind:
    """Trial-window candidates are labeled domain_kind='trial_window'."""

    def test_integer_no_range_is_trial_window(self, tmp_path):
        f = tmp_path / "tw.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : integer := 10);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        n = result.proposals[0]
        assert n.evidence.domain_kind == "trial_window"
        assert n.evidence.seed_evidence_ref == f"{n.source_file}:{n.line_number}"

    def test_natural_no_range_is_trial_window(self, tmp_path):
        f = tmp_path / "tw.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : natural := 5);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        n = result.proposals[0]
        assert n.evidence.domain_kind == "trial_window"

    def test_explicit_range_is_declared(self, tmp_path):
        f = tmp_path / "tw.vhd"
        f.write_text(
            'entity Test is\n'
            '  generic (N : integer range -10 to 10 := 0);\n'
            'end entity Test;\n'
        )
        result = _build(f, "Test", tmp_path)
        n = result.proposals[0]
        assert n.evidence.domain_kind == "declared"


def test_out_of_range_literal_default_fails_closed(tmp_path):
    f = tmp_path / "bad.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer range 0 to 10 := 20); end Cpu;')
    evidence = _build(f, "Cpu", tmp_path).proposals[0].evidence
    assert evidence.disposition == "unknown"
    assert evidence.candidates == ()
    assert evidence.seed is None
    assert "outside explicit subtype bounds" in evidence.reason


def test_unbounded_seed_precedes_adjacent_trials(tmp_path):
    f = tmp_path / "window.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer := 8); end Cpu;')
    evidence = _build(f, "Cpu", tmp_path).proposals[0].evidence
    assert evidence.domain_kind == "trial_window"
    assert evidence.candidates == (8, 7, 9)


def test_finite_range_keeps_bounds_and_obeys_cap(tmp_path):
    f = tmp_path / "finite.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer range 0 to 10 := 5); end Cpu;')
    evidence = build_vhdl_domain_proposals(
        [f], "Cpu", "vhdl_generic", tmp_path, candidate_cap=4,
    ).proposals[0].evidence
    assert (evidence.range_min, evidence.range_max) == (0, 10)
    assert evidence.domain_kind == "declared"
    assert evidence.candidates[0] == 5
    assert len(evidence.candidates) == 4
    assert len(set(evidence.candidates)) == 4
    assert all(0 <= value <= 10 for value in evidence.candidates)


def test_finite_range_without_default_is_sampled(tmp_path):
    f = tmp_path / "finite.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer range 0 to 10); end Cpu;')
    evidence = build_vhdl_domain_proposals(
        [f], "Cpu", "vhdl_generic", tmp_path, candidate_cap=4,
    ).proposals[0].evidence
    assert evidence.seed is None
    assert evidence.candidates == (0, 3, 6, 10)
    assert (evidence.range_min, evidence.range_max) == (0, 10)


@pytest.mark.parametrize("cap", [0, -1, True])
def test_candidate_cap_must_be_positive_integer(tmp_path, cap):
    f = tmp_path / "finite.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer range 0 to 10); end Cpu;')
    with pytest.raises(ValueError, match="candidate_cap"):
        build_vhdl_domain_proposals(
            [f], "Cpu", "vhdl_generic", tmp_path, candidate_cap=cap,
        )


@pytest.mark.parametrize("all_entities", [False, True])
def test_one_shot_source_iterable(tmp_path, all_entities):
    f = tmp_path / "oneshot.vhd"
    f.write_text('entity Cpu is generic (WIDTH : integer := 8); end Cpu;')
    paths = (path for path in [f])
    if all_entities:
        result = build_vhdl_domain_proposals_for_files(
            paths, "vhdl_generic", repository_root=tmp_path,
        )[0]
    else:
        result = build_vhdl_domain_proposals(
            paths, "Cpu", "vhdl_generic", repository_root=tmp_path,
        )
    assert result.proposals[0].evidence.seed == 8
