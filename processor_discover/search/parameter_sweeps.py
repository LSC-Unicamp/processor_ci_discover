"""Pure planner for explicitly authored, bounded selections.

Each entry is one complete selection, never an axis for Cartesian expansion.
The returned schedule is only a plan; it makes no claim that a tool ran or
that a candidate compiled. Call this before invoking any discovery tool.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from processor_discover.search.variants import variant_id


@dataclass(frozen=True)
class PlannedSelection:
    source_index: int
    variant: dict[str, Any]
    projection: dict[str, Any]
    identity: str


@dataclass(frozen=True)
class SweepPlan:
    scheduled: tuple[PlannedSelection, ...]
    untried: tuple[PlannedSelection, ...]
    duplicate_indices: tuple[int, ...]


def _selected_values(entry: Mapping[str, Any], index: int) -> dict[str, Any]:
    if set(entry) - {"preset_id", "selected_values", "choices"}:
        raise ValueError(f"selection {index}: unknown field")
    if ("selected_values" in entry) == ("choices" in entry):
        raise ValueError(f"selection {index}: provide exactly one of selected_values or choices")
    if "preset_id" in entry and (not isinstance(entry["preset_id"], str)
                                  or not entry["preset_id"].strip()):
        raise ValueError(f"selection {index}: preset_id must be nonempty text")
    if "selected_values" in entry:
        values = entry["selected_values"]
        if not isinstance(values, dict):
            raise ValueError(f"selection {index}: selected_values must be an object")
        selected = dict(values)
    else:
        choices = entry["choices"]
        if not isinstance(choices, list):
            raise ValueError(f"selection {index}: choices must be an ordered array")
        selected = {}
        for position, choice in enumerate(choices):
            if not isinstance(choice, dict) or set(choice) != {"name", "value"}:
                raise ValueError(f"selection {index} choice {position}: name and value required")
            name = choice["name"]
            if not isinstance(name, str) or not name:
                raise ValueError(f"selection {index} choice {position}: invalid name")
            if name in selected:
                raise ValueError(f"selection {index}: duplicate or conflicting choice {name}")
            selected[name] = choice["value"]
    if any(not isinstance(name, str) or not name for name in selected):
        raise ValueError(f"selection {index}: selected names must be nonempty text")
    if any(type(value) not in (str, int, float, bool) for value in selected.values()):
        raise ValueError(f"selection {index}: selected values must be typed scalars")
    # Preserve {} as an authored empty selection. Null is invalid, and an
    # omitted selected_values/choices field was rejected above.
    json.dumps(selected, allow_nan=False)
    return selected


def plan_parameter_sweep(
    entries: Sequence[Mapping[str, Any]], *, family: str, catalog: dict[str, Any],
    original_top: str, max_attempts: int,
) -> SweepPlan:
    """Validate all entries, deduplicate typed selections, then apply the cap.

    ``entries`` is an ordered list of authored presets (``preset_id`` plus
    ``selected_values``) or explicit ``choices`` lists. Catalog defaults are
    never read into a selection. Every entry, including those past the cap,
    receives neutral contract validation before the plan is returned.
    """
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if not isinstance(entries, (list, tuple)) or not entries:
        raise ValueError("entries must be a nonempty ordered array")
    if not isinstance(original_top, str) or not original_top.strip():
        raise ValueError("original_top must be nonempty text")
    try:
        from processor_ci_configuration_contracts import project_selected_values
    except ImportError as exc:
        raise ValueError("neutral_contract_unavailable for selected values") from exc

    unique: list[PlannedSelection] = []
    duplicates: list[int] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"selection {index}: expected an object")
        selected = _selected_values(entry, index)
        # The neutral package is the sole source of catalog types and binding
        # validation. Its result also supplies the binding evidence to callers.
        projection = project_selected_values(
            family=family, selected_values=selected, catalog=catalog,
            original_top=original_top,
        )
        targets: set[tuple[str, str]] = set()
        for binding in projection["bindings"].values():
            if binding["kind"] not in {"verilog_top_param", "vhdl_generic"}:
                continue
            target = (binding["kind"], binding["target"])
            if target in targets:
                raise ValueError(f"selection {index}: conflicting binding target {target[1]}")
            targets.add(target)
        key = json.dumps(selected, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
        if key in seen:
            duplicates.append(index)
            continue
        seen.add(key)
        variant = {"family": family, "catalog": deepcopy(catalog),
                   "top_module": original_top, "selected_values": deepcopy(selected)}
        if "preset_id" in entry:
            variant["preset_id"] = entry["preset_id"]
        unique.append(PlannedSelection(index, variant, projection, variant_id(variant)))
    return SweepPlan(tuple(unique[:max_attempts]), tuple(unique[max_attempts:]),
                     tuple(duplicates))
