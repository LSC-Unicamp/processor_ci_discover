"""Pure Phase 8 parameter-domain and attempt evidence records.

These records describe candidates for execution. A declaration or catalog
default is never a selected value or proof that an HDL job succeeded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


Scalar = bool | int | str
_TYPES = frozenset({"bool", "int", "range", "enum", "unknown"})
_KINDS = frozenset({"declared", "catalog_correlated", "trial_window", "unknown"})
_DISPOSITIONS = frozenset({"searchable", "unsupported", "unknown"})
_OUTCOMES = frozenset({"validated", "rejected", "blocked", "untried"})


def _scalar(value: object) -> bool:
    return type(value) in (bool, int, str)


@dataclass(frozen=True)
class DomainEvidence:
    family: str
    name: str
    value_type: str
    domain_kind: str
    disposition: str
    evidence_refs: tuple[str, ...]
    candidates: tuple[Scalar, ...] = ()
    catalog_id: str | None = None
    source_sha256: str | None = None
    binding: Mapping[str, object] | None = None
    seed: Scalar | None = None
    seed_evidence_ref: str | None = None
    range_min: int | None = None
    range_max: int | None = None
    range_step: int | None = None
    reason: str | None = None

    def to_dict(self) -> dict:
        if not self.family or not self.name or self.value_type not in _TYPES:
            raise ValueError("parameter domain needs family, name and supported type")
        if self.domain_kind not in _KINDS or self.disposition not in _DISPOSITIONS:
            raise ValueError("invalid parameter domain kind or disposition")
        if not self.evidence_refs or any(not ref for ref in self.evidence_refs):
            raise ValueError("parameter domain requires evidence references")
        if any(not _scalar(value) for value in self.candidates):
            raise ValueError("parameter candidates must be typed scalars")
        if self.seed is not None and not _scalar(self.seed):
            raise ValueError("parameter seed must be a typed scalar")
        if self.seed is not None and not self.seed_evidence_ref:
            raise ValueError("parameter seed requires source or reviewed preset evidence")
        if self.disposition != "searchable" and not self.reason:
            raise ValueError("non-searchable parameter requires a reason")
        if self.disposition == "searchable" and not self.binding:
            raise ValueError("searchable parameter requires a binding")
        if any(bound is not None for bound in (self.range_min, self.range_max, self.range_step)):
            if self.value_type not in {"int", "range"}:
                raise ValueError("integer bounds require an integer domain")
            if any(bound is not None and type(bound) is not int
                   for bound in (self.range_min, self.range_max, self.range_step)):
                raise ValueError("integer bounds must be integers")
            if self.range_step is not None and self.range_step < 1:
                raise ValueError("integer range step must be positive")
            if self.range_min is not None and self.range_max is not None and self.range_min > self.range_max:
                raise ValueError("integer range minimum exceeds maximum")
        if self.source_sha256 is not None and (len(self.source_sha256) != 64
                                               or any(ch not in "0123456789abcdef" for ch in self.source_sha256)):
            raise ValueError("invalid source SHA-256")
        return {
            "family": self.family, "name": self.name,
            "value_type": self.value_type, "domain_kind": self.domain_kind,
            "disposition": self.disposition,
            "evidence_refs": list(self.evidence_refs),
            "candidates": list(self.candidates),
            **({"catalog_id": self.catalog_id} if self.catalog_id is not None else {}),
            **({"source_sha256": self.source_sha256} if self.source_sha256 is not None else {}),
            **({"binding": dict(self.binding)} if self.binding is not None else {}),
            **({"seed": self.seed, "seed_evidence_ref": self.seed_evidence_ref}
               if self.seed is not None else {}),
            **({"range_min": self.range_min} if self.range_min is not None else {}),
            **({"range_max": self.range_max} if self.range_max is not None else {}),
            **({"range_step": self.range_step} if self.range_step is not None else {}),
            **({"reason": self.reason} if self.reason is not None else {}),
        }


@dataclass(frozen=True)
class SearchAttemptEvidence:
    index: int
    selected_values: Mapping[str, Scalar]
    stage_defines: tuple[str, ...]
    outcome: str
    variant_id: str
    invocation_ids: tuple[str, ...] = ()
    reason: str | None = None

    def to_dict(self) -> dict:
        if type(self.index) is not int or self.index < 0 or self.outcome not in _OUTCOMES:
            raise ValueError("invalid search attempt index or outcome")
        if not self.variant_id or any(not isinstance(name, str) or not name or not _scalar(value)
                                  for name, value in self.selected_values.items()):
            raise ValueError("invalid search selection or variant identity")
        if any(not isinstance(item, str) or not item for item in (*self.stage_defines, *self.invocation_ids)):
            raise ValueError("invalid search define or invocation reference")
        if self.outcome != "validated" and not self.reason:
            raise ValueError("non-validated search attempt requires a reason")
        if self.outcome == "untried" and self.invocation_ids:
            raise ValueError("untried search attempt cannot reference an invocation")
        return {
            "index": self.index, "selected_values": dict(self.selected_values),
            "stage_defines": list(self.stage_defines), "outcome": self.outcome,
            "variant_id": self.variant_id,
            "invocation_ids": list(self.invocation_ids),
            **({"reason": self.reason} if self.reason is not None else {}),
        }


def validate_catalog_dispositions(records: Mapping[str, str], *, expected_ids: set[str]) -> None:
    """Check the frozen catalog denominator without executing a tool."""
    if len(expected_ids) != 179 or set(records) != expected_ids:
        raise ValueError("parameter disposition must cover exactly the frozen 179 catalog IDs")
    if any(value not in _DISPOSITIONS for value in records.values()):
        raise ValueError("invalid parameter disposition")
