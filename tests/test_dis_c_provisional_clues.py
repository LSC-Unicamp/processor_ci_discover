"""DIS-C / DIS-03 provisional operational clues tests.

Focused cases covering:
  1. RV64 / RV32E / extensions remain provisional or conflicting,
     never a validated ISA from ``rv32i`` fallback.
  2. Missing clock is unknown; no bootstrap value is invented.
  3. Clues cite origin, evidence reference and source revision.
  4. No boot / memory / topology / pipeline validation claim exists.
  5. Conflicting ISA evidence is preserved as ``conflicting``.
  6. Small static fixtures exercise conflict / unknown / revision /
     provenance paths.
"""

import json
import pytest

from processor_discover.core.provisional_clues import (
    Clue,
    build_provisional_clues,
    clue_to_dict,
    clues_to_dict_list,
    validate_clue_types,
    clues_from_config,
    _ALLOWED_CLUE_TYPES,
    _ISA_VARIANTS,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SINGLE_ISA_CLAIMS = {"rv32i": True}
_RV32E_CLAIMS = {"rv32e": True}
_RV64_CLAIMS = {"rv64i": True}
_CONFLICTING_CLAIMS = {"rv32i": True, "rv64i": True}
_EXTENSION_CONFLICT = {"rv32i": True, "rv32imac": True}
_MULTI_CONFLICT = {"rv32e": True, "rv64i": True, "rv32imac": True}
_EMPTY_CLAIMS: dict = {}
_SINGLE_TOP = {"cpu_top": {"file": "rtl/cpu_top.v"}}
_EMPTY_TOP: dict = {}
_SINGLE_SOURCE = {"rtl/cpu_top.v": {"top_module": "cpu_top"}}
_EMPTY_SOURCE: dict = {}
_CLOCK_50MHZ = "50 MHz"


# ---------------------------------------------------------------------------
# Source clue tests
# ---------------------------------------------------------------------------

class TestSourceClue:
    """Source clue: declared when sources present, unknown otherwise."""

    def test_sources_present_yields_declared(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        source = next(c for c in clues if c.clue_type == "source")
        assert source.value == "1"
        assert source.origin == "declared"
        assert source.status == "declared"
        assert source.source_revision == "abc123"

    def test_no_sources_yields_unknown(self):
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        source = next(c for c in clues if c.clue_type == "source")
        assert source.value is None
        assert source.origin == "unknown"
        assert source.status == "unknown"

    def test_multiple_sources_counted(self):
        sources = {
            "rtl/a.v": {},
            "rtl/b.v": {},
            "rtl/c.v": {},
        }
        clues = build_provisional_clues(
            source_declarations=sources,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
        )
        source = next(c for c in clues if c.clue_type == "source")
        assert source.value == "3"
        assert source.status == "declared"


# ---------------------------------------------------------------------------
# Top clue tests
# ---------------------------------------------------------------------------

class TestTopClue:
    """Top clue: declared when top present, unknown otherwise."""

    def test_top_present_yields_declared(self):
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        top = next(c for c in clues if c.clue_type == "top")
        assert top.value == "cpu_top"
        assert top.origin == "declared"
        assert top.status == "declared"
        assert top.source_revision == "abc123"

    def test_no_top_yields_unknown(self):
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        top = next(c for c in clues if c.clue_type == "top")
        assert top.value is None
        assert top.origin == "unknown"
        assert top.status == "unknown"

    def test_multiple_tops_sorted(self):
        tops = {
            "soc_top": {"file": "rtl/soc.v"},
            "cpu_top": {"file": "rtl/cpu.v"},
        }
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=tops,
            isa_claims=_EMPTY_CLAIMS,
        )
        top = next(c for c in clues if c.clue_type == "top")
        # Sorted alphabetically: cpu_top < soc_top
        assert top.value == "cpu_top"


# ---------------------------------------------------------------------------
# ISA clue tests — the core DIS-03 invariants
# ---------------------------------------------------------------------------

class TestISAClue:
    """ISA clue: never validated from rv32i default; conflicts preserved."""

    def test_single_isa_declared(self):
        """A single ISA variant is declared."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value == "rv32i"
        assert isa.origin == "declared"
        assert isa.status == "declared"
        assert isa.source_revision == "abc123"

    def test_no_isa_is_unknown_not_rv32i(self):
        """No ISA evidence → unknown, NOT rv32i default."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value is None
        assert isa.origin == "unknown"
        assert isa.status == "unknown"
        assert isa.value != "rv32i"

    def test_rv32i_default_not_promoted_to_validated(self):
        """rv32i from a config default must never become validated ISA."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims={"rv32i": True},  # simulating a default
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        # Even when rv32i is present, status is declared (from evidence),
        # never "validated". The adapter does not produce a "validated" status.
        assert isa.status != "validated"
        assert isa.status == "declared"

    def test_rv32e_alone_is_declared(self):
        """RV32E alone is declared, not a fallback."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_RV32E_CLAIMS,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value == "rv32e"
        assert isa.status == "declared"

    def test_rv64_alone_is_declared(self):
        """RV64 alone is declared, not a fallback."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_RV64_CLAIMS,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value == "rv64i"
        assert isa.status == "declared"

    def test_rv32i_plus_rv64_conflicting(self):
        """RV32I + RV64 → conflicting."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_CONFLICTING_CLAIMS,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.status == "conflicting"
        assert isa.origin == "conflicting"
        # Value lists all observed variants sorted.
        assert isa.value == "rv32i,rv64i"

    def test_extension_conflict_preserved(self):
        """RV32I + RV32IMAC → conflicting."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EXTENSION_CONFLICT,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.status == "conflicting"
        assert isa.value == "rv32i,rv32imac"

    def test_multi_conflict_preserved(self):
        """RV32E + RV64I + RV32IMAC → conflicting."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_MULTI_CONFLICT,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.status == "conflicting"
        assert isa.value == "rv32e,rv32imac,rv64i"

    def test_no_validated_status_ever(self):
        """Discover never emits validated ISA status."""
        for variant in _ISA_VARIANTS:
            clues = build_provisional_clues(
                source_declarations=_EMPTY_SOURCE,
                top_declarations=_EMPTY_TOP,
                isa_claims={variant: True},
            )
            isa = next(c for c in clues if c.clue_type == "isa")
            assert isa.status != "validated", f"{variant} should not be validated"


# ---------------------------------------------------------------------------
# Clock clue tests
# ---------------------------------------------------------------------------

class TestClockClue:
    """Clock clue: missing clock is unknown; no bootstrap value."""

    def test_present_clock_declared(self):
        """A clock declaration is declared."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        clock = next(c for c in clues if c.clue_type == "clock")
        assert clock.value == "50 MHz"
        assert clock.origin == "declared"
        assert clock.status == "declared"
        assert clock.source_revision == "abc123"

    def test_missing_clock_unknown(self):
        """No clock evidence → unknown."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            clock_declaration=None,
            source_revision="abc123",
        )
        clock = next(c for c in clues if c.clue_type == "clock")
        assert clock.value is None
        assert clock.origin == "unknown"
        assert clock.status == "unknown"

    def test_empty_string_clock_treated_as_missing(self):
        """Empty string clock is falsy → unknown."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            clock_declaration="",
            source_revision="abc123",
        )
        clock = next(c for c in clues if c.clue_type == "clock")
        assert clock.value is None
        assert clock.status == "unknown"


# ---------------------------------------------------------------------------
# Evidence reference tests
# ---------------------------------------------------------------------------

class TestEvidenceReference:
    """Clues cite evidence references when provided."""

    def test_string_evidence_reference(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
            evidence_references={
                "source": "source:manifest.yml",
                "top": "source:top.v:10",
                "isa": "source:parameters.v:42",
                "clock": "source:clock.v:1",
            },
        )
        for clue in clues:
            assert clue.evidence_reference is not None

    def test_mapping_evidence_reference(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
            evidence_references={
                "source": {"reference": "source:manifest.yml", "observed_value": 1},
                "top": {"reference": "source:top.v:10"},
                "isa": {"reference": "source:parameters.v:42"},
                "clock": {"reference": "source:clock.v:1"},
            },
        )
        for clue in clues:
            assert clue.evidence_reference is not None

    def test_no_evidence_yields_none_reference(self):
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
        )
        for clue in clues:
            assert clue.evidence_reference is None

    def test_missing_type_yields_none_reference(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            source_revision="abc123",
            evidence_references={
                "isa": "isa:spec",
            },
        )
        source = next(c for c in clues if c.clue_type == "source")
        top = next(c for c in clues if c.clue_type == "top")
        assert source.evidence_reference is None
        assert top.evidence_reference is None


# ---------------------------------------------------------------------------
# Source revision tests
# ---------------------------------------------------------------------------

class TestSourceRevision:
    """Clues carry source revision when provided."""

    def test_revision_propagated(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="def456",
        )
        for clue in clues:
            assert clue.source_revision == "def456"

    def test_no_revision_yields_none(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision=None,
        )
        for clue in clues:
            assert clue.source_revision is None


# ---------------------------------------------------------------------------
# No validated claims tests
# ---------------------------------------------------------------------------

class TestNoValidatedClaims:
    """Discover never emits validated ISA, boot, memory, topology, or pipeline."""

    def test_no_validated_isa(self):
        """ISA status is never "validated"."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.status != "validated"

    def test_no_boot_clue(self):
        """No boot clue type exists."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        types = [c.clue_type for c in clues]
        assert "boot" not in types
        assert "memory" not in types
        assert "topology" not in types
        assert "pipeline" not in types

    def test_no_topology_clue(self):
        """No topology clue type exists."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        types = [c.clue_type for c in clues]
        assert "topology" not in types

    def test_no_pipeline_clue(self):
        """No pipeline clue type exists."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        types = [c.clue_type for c in clues]
        assert "pipeline" not in types

    def test_no_memory_clue(self):
        """No memory clue type exists."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        types = [c.clue_type for c in clues]
        assert "memory" not in types


# ---------------------------------------------------------------------------
# Serialization tests
# ---------------------------------------------------------------------------

class TestSerialization:
    """Clues serialize to plain dicts for report consumers."""

    def test_clue_to_dict(self):
        clue = Clue(
            clue_type="isa",
            value="rv32i",
            origin="declared",
            status="declared",
            evidence_reference="source:isa",
            source_revision="abc123",
        )
        d = clue_to_dict(clue)
        assert d["clue_type"] == "isa"
        assert d["value"] == "rv32i"
        assert d["origin"] == "declared"
        assert d["status"] == "declared"
        assert d["evidence_reference"] == "source:isa"
        assert d["source_revision"] == "abc123"

    def test_clues_to_dict_list(self):
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        dicts = clues_to_dict_list(clues)
        assert len(dicts) == 4
        assert all(isinstance(d, dict) for d in dicts)

    def test_serialization_roundtrip(self):
        """Dicts can be round-tripped through json."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_CONFLICTING_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        dicts = clues_to_dict_list(clues)
        text = json.dumps(dicts)
        loaded = json.loads(text)
        assert len(loaded) == 4
        isa = next(d for d in loaded if d["clue_type"] == "isa")
        assert isa["status"] == "conflicting"
        assert isa["value"] == "rv32i,rv64i"


# ---------------------------------------------------------------------------
# Validation tests
# ---------------------------------------------------------------------------

class TestValidation:
    """validate_clue_types catches invalid clue types."""

    def test_valid_types_pass(self):
        clues = [
            Clue(clue_type="source"),
            Clue(clue_type="top"),
            Clue(clue_type="isa"),
            Clue(clue_type="clock"),
        ]
        invalid = validate_clue_types(clues)
        assert invalid == []

    def test_invalid_type_detected(self):
        clues = [
            Clue(clue_type="isa"),
            Clue(clue_type="boot"),
            Clue(clue_type="memory"),
        ]
        invalid = validate_clue_types(clues)
        assert "boot" in invalid
        assert "memory" in invalid
        assert "isa" not in invalid

    def test_allowed_types_list(self):
        assert set(_ALLOWED_CLUE_TYPES) == {"source", "top", "isa", "clock"}


# ---------------------------------------------------------------------------
# Clues from config convenience adapter
# ---------------------------------------------------------------------------

class TestCluesFromConfig:
    """clues_from_config extracts clues from a flat config dict."""

    def test_minimal_config(self):
        config = {
            "march": "rv32i",
            "top_module": "cpu_top",
            "source_files": ["rtl/cpu_top.v"],
        }
        clues = clues_from_config(config, source_revision="abc123")
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value == "rv32i"
        assert isa.status == "declared"
        top = next(c for c in clues if c.clue_type == "top")
        assert top.value == "cpu_top"
        source = next(c for c in clues if c.clue_type == "source")
        assert source.value == "1"

    def test_config_without_isa(self):
        config = {
            "top_module": "cpu_top",
            "source_files": ["rtl/cpu_top.v"],
        }
        clues = clues_from_config(config, source_revision="abc123")
        isa = next(c for c in clues if c.clue_type == "isa")
        assert isa.value is None
        assert isa.status == "unknown"

    def test_config_without_top(self):
        config = {
            "march": "rv32i",
            "source_files": ["rtl/cpu_top.v"],
        }
        clues = clues_from_config(config, source_revision="abc123")
        top = next(c for c in clues if c.clue_type == "top")
        assert top.value is None
        assert top.status == "unknown"

    def test_config_with_clock(self):
        config = {
            "march": "rv32i",
            "top_module": "cpu_top",
            "source_files": ["rtl/cpu_top.v"],
            "clock": "100 MHz",
        }
        clues = clues_from_config(config, source_revision="abc123")
        clock = next(c for c in clues if c.clue_type == "clock")
        assert clock.value == "100 MHz"
        assert clock.status == "declared"


# ---------------------------------------------------------------------------
# Full integration: all four clue types together
# ---------------------------------------------------------------------------

class TestFullIntegration:
    """Full integration with all four clue types."""

    def test_all_declared(self):
        """All clues declared when all evidence present."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
            evidence_references={
                "source": "source:manifest.yml",
                "top": "source:top.v:10",
                "isa": "source:parameters.v:42",
                "clock": "source:clock.v:1",
            },
        )
        assert len(clues) == 4
        for clue in clues:
            assert clue.status == "declared"
            assert clue.origin == "declared"
            assert clue.source_revision == "abc123"
            assert clue.evidence_reference is not None

    def test_all_unknown(self):
        """All clues unknown when no evidence present."""
        clues = build_provisional_clues(
            source_declarations=_EMPTY_SOURCE,
            top_declarations=_EMPTY_TOP,
            isa_claims=_EMPTY_CLAIMS,
            clock_declaration=None,
            source_revision=None,
        )
        assert len(clues) == 4
        for clue in clues:
            assert clue.status == "unknown"
            assert clue.origin == "unknown"
            assert clue.value is None
            assert clue.source_revision is None
            assert clue.evidence_reference is None

    def test_ordering_is_by_clue_type(self):
        """Clues are ordered by clue type: source, top, isa, clock."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_SINGLE_ISA_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
        )
        types = [c.clue_type for c in clues]
        assert types == ["source", "top", "isa", "clock"]

    def test_conflicting_isa_with_other_declared(self):
        """ISA conflicting but source/top/clock declared."""
        clues = build_provisional_clues(
            source_declarations=_SINGLE_SOURCE,
            top_declarations=_SINGLE_TOP,
            isa_claims=_CONFLICTING_CLAIMS,
            clock_declaration=_CLOCK_50MHZ,
            source_revision="abc123",
        )
        source = next(c for c in clues if c.clue_type == "source")
        top = next(c for c in clues if c.clue_type == "top")
        isa = next(c for c in clues if c.clue_type == "isa")
        clock = next(c for c in clues if c.clue_type == "clock")

        assert source.status == "declared"
        assert top.status == "declared"
        assert isa.status == "conflicting"
        assert clock.status == "declared"
