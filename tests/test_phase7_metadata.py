"""Focused Phase 7F metadata proposal tests.

Covers exact text preservation, source/location tracking, conflicting ISA
claims, unknown disposition, and validation rejections.  Does not exercise
the 247-row ledger, report wiring, or neutral v1 publication.
"""

import pytest

from processor_discover.core.phase7_metadata import (
    IsaHint,
    MetadataProposal,
    TextClaim,
    extract_metadata_proposals,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def claim(kind: str, value: str, ref: str, origin: str = "source_declaration") -> TextClaim:
    return TextClaim(kind=kind, value=value, source_ref=ref, origin=origin, source_revision="rev001")


def isa(value: str | None, ref: str | None, origin: str = "source_declaration",
        status: str = "declared") -> IsaHint:
    return IsaHint(
        value=value, source_ref=ref, origin=origin,
        source_revision="rev001", status=status,
    )


# ---------------------------------------------------------------------------
# Exact text and location
# ---------------------------------------------------------------------------

def test_description_preserves_exact_text_and_location():
    result = extract_metadata_proposals(
        [claim("description", "RISC-V processor for embedded systems", "README.md:5")],
        [],
        source_revision="rev001",
    )
    assert result.description == "RISC-V processor for embedded systems"
    assert result.description_source == "README.md:5"
    assert result.source_revision == "rev001"


def test_license_preserves_exact_spdx_and_location():
    result = extract_metadata_proposals(
        [claim("license", "MIT", "LICENSE:1", origin="lint")],
        [],
        source_revision="rev001",
    )
    assert result.license == "MIT"
    assert result.license_source == "LICENSE:1"


def test_notes_preserve_order_and_sources():
    result = extract_metadata_proposals(
        [
            claim("notes", "Built with Chisel 4", "README.md:10"),
            claim("notes", "Target: FPGA", "README.md:11"),
        ],
        [],
        source_revision="rev001",
    )
    assert result.notes == ("Built with Chisel 4", "Target: FPGA")
    assert result.notes_sources == ("README.md:10", "README.md:11")


def test_multiple_kinds_in_single_call():
    result = extract_metadata_proposals(
        [
            claim("description", "A RISC-V core", "README.md:1"),
            claim("license", "Apache-2.0", "LICENSE:1"),
            claim("notes", "Experimental", "README.md:20"),
        ],
        [],
        source_revision="rev001",
    )
    assert result.description == "A RISC-V core"
    assert result.license == "Apache-2.0"
    assert result.notes == ("Experimental",)


# ---------------------------------------------------------------------------
# Conflicting ISA hints
# ---------------------------------------------------------------------------

def test_conflicting_isa_hints_marked_conflicting():
    result = extract_metadata_proposals(
        [],
        [
            isa("rv32imac", "rtl/cpu.sv:42"),
            isa("rv64imafdc", "rtl/cpu.sv:43"),
        ],
        source_revision="rev001",
    )
    assert len(result.isa_hints) == 2
    assert all(h.status == "conflicting" for h in result.isa_hints)
    assert result.isa_hints[0].value == "rv32imac"
    assert result.isa_hints[1].value == "rv64imafdc"


def test_single_isa_hint_keeps_declared_status():
    result = extract_metadata_proposals(
        [],
        [isa("rv32i", "rtl/cpu.sv:42")],
        source_revision="rev001",
    )
    assert result.isa_hints[0].status == "declared"
    assert result.isa_hints[0].value == "rv32i"


def test_unknown_isa_hint_preserved():
    result = extract_metadata_proposals(
        [],
        [isa(None, None, origin="source_declaration", status="unknown")],
        source_revision="rev001",
    )
    assert result.isa_hints[0].status == "unknown"
    assert result.isa_hints[0].value is None


def test_mixed_declared_and_unknown_keeps_each_status():
    result = extract_metadata_proposals(
        [],
        [
            isa("rv32i", "rtl/cpu.sv:42"),
            isa(None, None, status="unknown"),
        ],
        source_revision="rev001",
    )
    assert result.isa_hints[0].status == "declared"
    assert result.isa_hints[1].status == "unknown"


def test_no_isa_hints_yields_empty_tuple():
    result = extract_metadata_proposals([], [], source_revision="rev001")
    assert result.isa_hints == ()


# ---------------------------------------------------------------------------
# Unknown / absent metadata
# ---------------------------------------------------------------------------

def test_absent_description_and_license_are_none():
    result = extract_metadata_proposals([], [], source_revision="rev001")
    assert result.description is None
    assert result.license is None
    assert result.notes == ()


def test_distinct_descriptions_remain_unresolved_with_both_claims():
    result = extract_metadata_proposals(
        [
            claim("description", "First description", "README.md:1"),
            claim("description", "Second description", "README.md:2"),
        ],
        [],
        source_revision="rev001",
    )
    assert result.description is None
    assert result.description_source is None
    assert [item.value for item in result.text_claims] == ["First description", "Second description"]


# ---------------------------------------------------------------------------
# to_dict serialisation
# ---------------------------------------------------------------------------

def test_to_dict_contains_all_fields():
    result = extract_metadata_proposals(
        [claim("description", "desc", "f:1"), claim("license", "MIT", "L:1")],
        [isa("rv32i", "f:5")],
        source_revision="rev001",
    )
    d = result.to_dict()
    assert d["description"] == "desc"
    assert d["description_source"] == "f:1"
    assert d["license"] == "MIT"
    assert d["license_source"] == "L:1"
    assert d["notes"] == []
    assert [item["source_ref"] for item in d["text_claims"]] == ["f:1", "L:1"]
    assert d["isa_hints"] == [{"value": "rv32i", "source_ref": "f:5",
                               "origin": "source_declaration",
                               "source_revision": "rev001",
                               "status": "declared"}]
    assert d["source_revision"] == "rev001"


# ---------------------------------------------------------------------------
# Validation rejections
# ---------------------------------------------------------------------------

def test_empty_source_revision_rejected():
    with pytest.raises(ValueError, match="source revision"):
        extract_metadata_proposals([], [], source_revision="")


def test_unsupported_kind_rejected():
    with pytest.raises(ValueError, match="unsupported metadata kind"):
        extract_metadata_proposals(
            [TextClaim(kind="pipeline", value="5-stage", source_ref="f:1",
                       origin="source_declaration", source_revision="r")],
            [],
            source_revision="r",
        )


def test_unsupported_origin_rejected():
    with pytest.raises(ValueError, match="unsupported origin"):
        extract_metadata_proposals(
            [claim("description", "text", "f:1", origin="bootstrap_assumption")],
            [],
            source_revision="r",
        )


def test_empty_value_rejected():
    with pytest.raises(ValueError, match="non-empty"):
        extract_metadata_proposals(
            [TextClaim(kind="description", value="", source_ref="f:1",
                       origin="source_declaration", source_revision="r")],
            [],
            source_revision="r",
        )


def test_empty_source_ref_rejected():
    with pytest.raises(ValueError, match="source_ref must be non-empty"):
        extract_metadata_proposals(
            [TextClaim(kind="description", value="text", source_ref="",
                       origin="source_declaration", source_revision="r")],
            [],
            source_revision="r",
        )


def test_invalid_isa_status_rejected():
    with pytest.raises(ValueError, match="unsupported ISA status"):
        extract_metadata_proposals(
            [],
            [isa("rv32i", "f:1", status="validated")],
            source_revision="r",
        )


def test_empty_isa_value_rejected():
    with pytest.raises(ValueError, match="non-empty when present"):
        extract_metadata_proposals(
            [],
            [IsaHint(value="", source_ref="f:1", origin="source_declaration",
                     source_revision="r", status="declared")],
            source_revision="r",
        )


def test_neutral_v1_never_automatically_published():
    """Lint success does not promote unreviewed metadata into neutral v1."""
    result = extract_metadata_proposals(
        [claim("description", "unreviewed", "README.md:1")],
        [isa("rv32i", "f:1")],
        source_revision="rev001",
    )
    # The proposal exists but contains no neutral v1 publication.
    # Neutral v1 publication is handled by a separate projector; this module
    # only produces the proposal.  Verify the proposal is purely evidence.
    d = result.to_dict()
    assert "kind" not in d  # No neutral-config kind field
    assert "schema_version" not in d  # No schema version
    assert d["description"] == "unreviewed"  # Raw text preserved


def test_isa_never_validated_by_lint():
    """ISA status is never auto-promoted to 'validated' by lint."""
    result = extract_metadata_proposals(
        [],
        [isa("rv32i", "f:1", origin="lint", status="declared")],
        source_revision="rev001",
    )
    assert result.isa_hints[0].status == "declared"
    assert result.isa_hints[0].status != "validated"


def test_generator_inputs_are_retained_after_validation():
    result = extract_metadata_proposals(
        (claim("notes", value, f"f:{index}") for index, value in enumerate(("one", "two"), 1)),
        (isa(value, f"f:{index}") for index, value in enumerate(("rv32i", "rv64i"), 1)),
        source_revision="rev001",
    )
    assert result.notes == ("one", "two")
    assert [hint.status for hint in result.isa_hints] == ["conflicting", "conflicting"]


def test_repeated_isa_value_all_marked_when_third_conflicts():
    result = extract_metadata_proposals([], [isa("rv32i", "f:1"), isa("rv32i", "f:2"),
                                             isa("rv64i", "f:3")], source_revision="rev001")
    assert [hint.status for hint in result.isa_hints] == ["conflicting"] * 3


def test_claim_revision_must_match_scanned_revision():
    with pytest.raises(ValueError, match="source revision differs"):
        extract_metadata_proposals([claim("notes", "old", "f:1")], [], source_revision="new")
