import json
from pathlib import Path

import pytest

from processor_discover.reporting.wrapper_source_publication import (
    build_ibex_wrapper_document,
)


ROOT = Path(__file__).resolve().parents[1]


def test_published_wrapper_stage_has_complete_reviewed_sources() -> None:
    base = json.loads((ROOT / "published/core-config/v1/ibex.json").read_text())
    evidence = json.loads((ROOT / "docs/evidence/cfg02-ibex/wrapper-prepared-source-order.json").read_text())
    published = json.loads((ROOT / "published/core-config/wrapper/v1/ibex.json").read_text())
    ordered = evidence["ordered_files"]

    assert build_ibex_wrapper_document(base, ordered, ordered) == published
    assert len(published["source_sets"]["files"]) == 58
    assert len(published["source_sets"]["stages"]["wrapper_validation"]
               ["ordered_override"]["files"]) == 65
    changed = ordered.copy()
    changed[-1], changed[-2] = changed[-2], changed[-1]
    with pytest.raises(ValueError, match="reviewed order"):
        build_ibex_wrapper_document(base, ordered, changed[:-1])
