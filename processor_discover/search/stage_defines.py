"""Pure projection of reviewed simulation macros.

The output is for ``generate_processor_config(define_mode="strict",
explicit_defines=...)``.  Callers must keep handled names out of neutral HDL
selection and ``design.selected_values``; Phase 8F owns that integration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from processor_discover.sources.define_policy import parse_define
from processor_discover.search.catalog_parameters import CatalogParameter
from processor_discover.search.bindings import BindingDisposition


# Frozen reviewed 8C identities, including the scalar type from the catalog.
# Keeping this boundary local prevents a caller-supplied binding from granting
# an arbitrary compiler input.  The binding row must still match exactly.
_APPROVED = {
    "parameter:144": ("darkriscv", "__BIG__", "bool"),
    "parameter:147": ("darkriscv", "__FLEXBUZZ__", "bool"),
    "parameter:153": ("darkriscv", "__UARTSPEED__", "int"),
    "parameter:166": ("grande-risco-5", "ENABLE_FPU", "bool"),
    "parameter:167": ("grande-risco-5", "ENABLE_BMU", "bool"),
}


@dataclass(frozen=True)
class StageDefineProjection:
    explicit_defines: tuple[str, ...]
    handled_names: tuple[str, ...]


def project_stage_defines(
    *, family: str, selected_values: Mapping[str, Any],
    catalog_parameters: Sequence[CatalogParameter],
    binding_rows: Sequence[BindingDisposition],
) -> StageDefineProjection:
    """Return strict-route define tokens in catalog order, or fail closed.

    Only reviewed simulation stage macros are accepted.  A false boolean is
    handled but emits no token; integers retain their exact decimal value.
    """
    if not isinstance(family, str) or not family:
        raise ValueError("family is required")
    if not isinstance(selected_values, Mapping) or any(
        not isinstance(name, str) for name in selected_values
    ):
        raise ValueError("selected_values must map names to typed values")

    selected = set(selected_values)
    catalog: dict[str, CatalogParameter] = {}
    ordered: list[str] = []
    for row in catalog_parameters:
        if not isinstance(row, CatalogParameter):
            raise ValueError("catalog type evidence must contain CatalogParameter rows")
        if row.family != family or row.parameter not in selected:
            continue
        if row.parameter in catalog:
            raise ValueError(f"duplicate catalog name: {row.parameter}")
        catalog[row.parameter] = row
        ordered.append(row.parameter)
    if selected - catalog.keys():
        raise ValueError(f"unknown catalog selection: {sorted(selected - catalog.keys())}")

    bindings: dict[str, BindingDisposition] = {}
    for row in binding_rows:
        if not isinstance(row, BindingDisposition):
            raise ValueError("binding evidence must contain BindingDisposition rows")
        if row.family != family or row.name not in selected:
            continue
        if row.name in bindings:
            raise ValueError(f"duplicate binding name: {row.name}")
        bindings[row.name] = row
    if selected - bindings.keys():
        raise ValueError(f"unknown binding selection: {sorted(selected - bindings.keys())}")

    tokens: list[str] = []
    targets: set[str] = set()
    for name in ordered:
        param, row = catalog[name], bindings[name]
        approved = _APPROVED.get(row.catalog_id)
        if approved != (family, name, param.catalog_type) or param.id != row.catalog_id:
            raise ValueError(f"unapproved stage define or catalog type: {name}")
        if param.binding_kind != "unbound" or not param.is_unbound:
            raise ValueError(f"conflicting HDL and stage define binding: {name}")
        if not isinstance(row.binding, Mapping):
            raise ValueError(f"invalid reviewed simulation binding: {name}")
        target = row.binding.get("target")
        # parse_define is the same spelling policy used by the strict route.
        parse_define(target)
        if target in targets:
            raise ValueError(f"duplicate macro target: {target}")
        targets.add(target)
        expected = {"kind": "stage_define", "stage": "simulation", "target": name,
                    "neutral_path": "tool_options.simulation.defines"}
        if (row.status != "searchable" or row.input_class != "stage_macro"
                or row.binding != expected):
            raise ValueError(f"invalid reviewed simulation binding: {name}")
        value = selected_values[name]
        if param.catalog_type == "bool" and type(value) is bool:
            if value:
                tokens.append(target)
        elif param.catalog_type == "int" and type(value) is int:
            token = f"{target}={value}"
            parse_define(token)
            tokens.append(token)
        else:
            raise ValueError(f"unsupported scalar encoding for {name}: {value!r}")
    return StageDefineProjection(tuple(tokens), tuple(ordered))
