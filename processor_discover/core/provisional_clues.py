"""Pure, evidence-only provisional clues for the DIS-03 report route.

An effective flat config is deliberately not an input: its compatibility
fallbacks are build inputs, not observed ISA or operational facts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

_KINDS = ("source", "top", "isa", "clock")
_ORIGINS = {"source_declaration", "user_claim", "lint"}


@dataclass(frozen=True)
class Observation:
    clue_type: str
    value: str
    origin: str
    evidence_reference: str
    source_revision: str


@dataclass(frozen=True)
class Clue:
    clue_type: str
    value: str | None
    origin: str
    status: str
    evidence_reference: str | None
    source_revision: str

    def to_dict(self) -> dict[str, str | None]:
        return {
            "clue_type": self.clue_type, "value": self.value,
            "origin": self.origin, "status": self.status,
            "evidence_reference": self.evidence_reference,
            "source_revision": self.source_revision,
        }


def build_provisional_clues(
    observations: Iterable[Observation], *, source_revision: str,
) -> tuple[Clue, ...]:
    """Retain each declaration and mark divergent top/ISA/clock values.

    Missing kinds yield explicit unknown records. Multiple source paths are
    expected; differing top, ISA or clock declarations remain conflicting.
    Every declared value needs a source/claim/lint origin, evidence reference
    and revision. Bootstrap assumptions are never accepted as observations.
    """
    if not source_revision:
        raise ValueError("source revision or explicit unavailable marker required")
    grouped: dict[str, list[Observation]] = {kind: [] for kind in _KINDS}
    for item in observations:
        if (item.clue_type not in grouped or item.origin not in _ORIGINS
                or not item.value or not item.evidence_reference
                or not item.source_revision):
            raise ValueError("incomplete or unsupported provisional observation")
        grouped[item.clue_type].append(item)
    result: list[Clue] = []
    for kind, items in grouped.items():
        if not items:
            result.append(Clue(kind, None, "unknown", "unknown", None, source_revision))
            continue
        conflicting = kind != "source" and len({item.value for item in items}) > 1
        for item in items:
            result.append(Clue(kind, item.value, item.origin,
                               "conflicting" if conflicting else "declared",
                               item.evidence_reference, item.source_revision))
    return tuple(result)
