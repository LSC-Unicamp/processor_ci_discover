"""D5-B default/claim provenance adapter tests.

Focused cases covering:
  1. Legacy defaults remain bootstrap_assumption with declared status.
  2. Explicit user claims take precedence over defaults but stay declared.
  3. Omitted, explicit null and explicit value remain distinct.
  4. Conflicting evidence stays visible with conflicting status.
"""

import pytest

from processor_discover.reporting.default_provenance import (
    PropertyRecord,
    build_provenance_report,
    property_records_to_dict,
    _BOOTSTRAP_DEFAULTS,
    _KNOWN_PROPERTIES,
)


class TestBootstrapDefaults:
    """Legacy defaults are effective but labelled bootstrap_assumption."""

    def test_empty_config_yields_bootstrap_defaults(self):
        """An empty config produces bootstrap assumptions for both properties."""
        records = build_provenance_report(config={})

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv32i"
        assert march.origin == "bootstrap_assumption"
        assert march.status == "declared"
        assert march.evidence_reference is None

        two_mem = next(r for r in records if r.property == "two_memory")
        assert two_mem.value is False
        assert two_mem.origin == "bootstrap_assumption"
        assert two_mem.status == "declared"
        assert two_mem.evidence_reference is None

    def test_known_properties_order(self):
        """Records are ordered by property name."""
        records = build_provenance_report(config={})
        names = [r.property for r in records]
        assert names == sorted(names)


class TestExplicitClaims:
    """Explicit user claims take precedence but status stays declared."""

    def test_user_claim_overrides_default_march(self):
        """An explicit RV64 claim replaces the rv32i bootstrap default."""
        records = build_provenance_report(
            config={},
            user_claims={"march": "rv64i"},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv64i"
        assert march.origin == "user_claim"
        assert march.status == "declared"
        assert march.evidence_reference is None

        # two_mem should still be bootstrap.
        two_mem = next(r for r in records if r.property == "two_memory")
        assert two_mem.origin == "bootstrap_assumption"
        assert two_mem.value is False

    def test_config_explicit_value_overrides_bootstrap(self):
        """A value present in the config is explicit_claim, not bootstrap."""
        records = build_provenance_report(
            config={"march": "rv32imac", "two_memory": True},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv32imac"
        assert march.origin == "explicit_claim"
        assert march.status == "declared"

        two_mem = next(r for r in records if r.property == "two_memory")
        assert two_mem.value is True
        assert two_mem.origin == "explicit_claim"

    def test_user_claim_and_config_both_present(self):
        """User claim takes precedence over config value."""
        records = build_provenance_report(
            config={"march": "rv32i"},
            user_claims={"march": "rv64i"},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv64i"
        assert march.origin == "user_claim"


class TestNullAndOmission:
    """Omitted, explicit null and explicit value remain distinct."""

    def test_omitted_property_keeps_bootstrap(self):
        """A missing key falls through to the bootstrap default."""
        records = build_provenance_report(config={})
        march = next(r for r in records if r.property == "march")
        assert march.origin == "bootstrap_assumption"
        assert march.value == "rv32i"

    def test_explicit_null_in_config(self):
        """march=None in config is explicit_claim with value None."""
        records = build_provenance_report(config={"march": None})

        march = next(r for r in records if r.property == "march")
        assert march.value is None
        assert march.origin == "explicit_claim"
        assert march.status == "unknown"

    def test_explicit_null_in_user_claims(self):
        """User explicitly claims null, distinct from omission."""
        records = build_provenance_report(
            config={},
            user_claims={"march": None},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value is None
        assert march.origin == "user_claim"
        assert march.status == "unknown"

    def test_omission_vs_null_vs_explicit_value(self):
        """Three states produce distinct origin and value."""
        # Omitted -> bootstrap
        recs_omit = build_provenance_report(config={})
        o = next(r for r in recs_omit if r.property == "march")
        assert o.origin == "bootstrap_assumption"
        assert o.value == "rv32i"

        # Explicit null -> explicit_claim, value None
        recs_null = build_provenance_report(config={"march": None})
        n = next(r for r in recs_null if r.property == "march")
        assert n.origin == "explicit_claim"
        assert n.value is None

        # Explicit value -> explicit_claim
        recs_val = build_provenance_report(config={"march": "rv32e"})
        v = next(r for r in recs_val if r.property == "march")
        assert v.origin == "explicit_claim"
        assert v.value == "rv32e"

        # Omission has different origin (bootstrap) from explicit.
        assert o.origin != n.origin
        # Null and explicit value have same origin but different value.
        assert n.origin == v.origin
        assert n.value is None
        assert v.value == "rv32e"
        # Omission value differs from both null and explicit.
        assert o.value == "rv32i"


class TestConflictingEvidence:
    """Conflicting evidence stays visible with conflicting status."""

    def test_evidence_conflicts_with_user_claim(self):
        """Evidence pointing to RV64 conflicts with RV32 claim."""
        records = build_provenance_report(
            config={"march": "rv32i"},
            user_claims={"march": "rv64i"},
            evidence_references={"march": {"reference": "source:isa", "observed_value": "rv32i"}},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv64i"  # user claim wins for value
        assert march.origin == "user_claim"
        assert march.status == "conflicting"
        assert march.evidence_reference == "source:isa"

    def test_evidence_conflicts_with_config_value(self):
        """Evidence conflicts with config value, status is conflicting."""
        records = build_provenance_report(
            config={"march": "rv32i"},
            evidence_references={"march": {"reference": "source:isa", "observed_value": "rv64i"}},
        )

        march = next(r for r in records if r.property == "march")
        assert march.value == "rv32i"  # config value preserved
        assert march.origin == "explicit_claim"
        assert march.status == "conflicting"
        assert march.evidence_reference == "source:isa"

    def test_evidence_no_conflict(self):
        """Non-conflicting evidence keeps status declared."""
        records = build_provenance_report(
            config={"march": "rv32i"},
            evidence_references={"march": "some-document-uri"},
        )

        march = next(r for r in records if r.property == "march")
        assert march.status == "declared"
        assert march.evidence_reference == "some-document-uri"

    def test_reference_text_is_not_a_topology_or_isa_verdict(self):
        records = build_provenance_report(
            config={"march": "rv32i", "two_memory": False},
            evidence_references={"march": "rv64i", "two_memory": "split_bus"},
        )
        assert all(record.status == "declared" for record in records)

    def test_evidence_on_bootstrap_value(self):
        """Bootstrap value with non-conflicting evidence."""
        records = build_provenance_report(
            config={},
            evidence_references={"march": "legacy-spec"},
        )

        march = next(r for r in records if r.property == "march")
        assert march.origin == "bootstrap_assumption"
        assert march.status == "declared"
        assert march.evidence_reference == "legacy-spec"

    def test_two_memory_evidence_conflict(self):
        """Split bus evidence conflicts with two_memory=false."""
        records = build_provenance_report(
            config={"two_memory": False},
            evidence_references={"two_memory": {"reference": "source:bus", "observed_value": True}},
        )

        two_mem = next(r for r in records if r.property == "two_memory")
        assert two_mem.value is False
        assert two_mem.status == "conflicting"
        assert two_mem.evidence_reference == "source:bus"


class TestSerialization:
    """Property records serialize to plain dicts for report consumers."""

    def test_records_to_dict(self):
        records = build_provenance_report(
            config={"march": "rv32i"},
            user_claims={"march": "rv64i"},
        )
        dicts = property_records_to_dict(records)

        assert isinstance(dicts, list)
        march_dict = next(d for d in dicts if d["property"] == "march")
        assert march_dict["value"] == "rv64i"
        assert march_dict["origin"] == "user_claim"
        assert march_dict["status"] == "declared"
        assert march_dict["evidence_reference"] is None

    def test_serialization_roundtrip(self):
        """Dicts can be round-tripped through json."""
        import json

        records = build_provenance_report(
            config={"march": "rv32i", "two_memory": False},
            evidence_references={"march": {"reference": "source:isa", "observed_value": "rv64i"}},
        )
        text = json.dumps(property_records_to_dict(records))
        loaded = json.loads(text)

        march = next(d for d in loaded if d["property"] == "march")
        assert march["status"] == "conflicting"
        assert march["evidence_reference"] == "source:isa"
