"""Read-only, bounded CFG-02 comparison of legacy effective inputs.

The neutral document is supplied by the caller. This module never imports a
partner checkout or writes a configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


FIELDS = (
    "normal_rtl", "simulation_rtl", "authored_sources", "top_module",
    "march", "two_memory", "wrapper_rtl", "wrapper_top", "wrapper_flags",
    "include_dirs", "generic_map", "wrapper_job", "inspector_job",
    "ntv_source_job", "perf_asic_job", "perf_fpga_job", "rvbench_job",
)
RAW_FIELDS = (
    "files", "sim_files", "source_files", "top_module", "extra_flags",
    "simulation_extra_flags", "include_dirs", "generic_map", "march",
    "two_memory", "prefer_sim_files", "rvbench_vhdl_generics",
)


@dataclass(frozen=True)
class Disposition:
    field: str
    status: str
    legacy: Any
    proposed: Any
    reason: str


def field_state(raw: Mapping[str, Any], name: str) -> str:
    if name not in raw:
        return "omitted"
    return "null" if raw[name] is None else "present"


def _paths(entries: Any) -> list[str]:
    return [entry["file"] if isinstance(entry, dict) else entry for entry in entries]


def consumer_jobs(raw: Mapping[str, Any], key: str) -> dict[str, Any]:
    """Config-derived inputs at current partner read sites, before filesystem work.

    Lists retain order and values retain null. The raw state rows in compare()
    separately distinguish omitted fields from explicit nulls.
    """
    files = raw.get("files")
    sim = raw.get("sim_files")
    selected = files or sim or []
    inspector = list(sim) if raw.get("prefer_sim_files") and sim else (
        list(sim) if "files" not in raw and "sim_files" in raw else files)
    ntv = (sim if raw.get("prefer_sim_files") else None) or files or []
    common = {"files": files if files is not None else [],
              "include_dirs": raw.get("include_dirs", []),
              "top": raw.get("top_module", key)}
    return {
        "wrapper_job": {"files": list(selected), "top": common["top"],
                        "include_dirs": common["include_dirs"],
                        "extra_flags": raw.get("extra_flags", []),
                        "simulation_extra_flags": raw.get("simulation_extra_flags", []),
                        "generic_map": raw.get("generic_map", {})},
        "inspector_job": {"files": inspector, "top": common["top"],
                          "include_dirs": common["include_dirs"],
                          "extra_flags": raw.get("extra_flags", []),
                          "vhdl_generics": raw.get("rvbench_vhdl_generics") or {},
                          "verilog_params": raw.get("rvbench_verilog_top_params") or {}},
        "ntv_source_job": {"files": list(ntv), "top": common["top"],
                           "two_memory": raw.get("two_memory", False)},
        "perf_asic_job": dict(common),
        "perf_fpga_job": dict(common),
        "rvbench_job": {"normal_files": _paths(files or []),
                        "simulation_files": _paths(sim or files or []),
                        "top": common["top"],
                        "extra_flags": raw.get("extra_flags", []),
                        "simulation_extra_flags": raw.get("simulation_extra_flags", []),
                        "include_dirs": common["include_dirs"],
                        "two_memory": raw.get("two_memory", False),
                        "generic_map": raw.get("generic_map", {})},
    }


def legacy_projection(raw: Mapping[str, Any], key: str) -> dict[str, Any]:
    """Small native projection; preserves source order and consumer precedence."""
    files = raw.get("files") or []
    sim = raw.get("sim_files") or files
    wrapper = files or raw.get("sim_files") or []
    return {
        "normal_rtl": _paths(files),
        "simulation_rtl": _paths(sim),
        "authored_sources": raw.get("source_files") or [],
        "top_module": raw.get("top_module", key),
        "march": raw.get("march", "rv32i"),
        "two_memory": bool(raw.get("two_memory", False)),
        "wrapper_rtl": list(wrapper),
        "wrapper_top": raw.get("top_module", key),
        "wrapper_flags": list(raw.get("extra_flags", [])) +
                         list(raw.get("simulation_extra_flags", [])),
        "include_dirs": raw.get("include_dirs", []),
        "generic_map": raw.get("generic_map"),
        **consumer_jobs(raw, key),
    }


def neutral_projection(shadow: Any, key: str) -> dict[str, Any]:
    wrapper = shadow.wrapper_pre_discovery(processor=key)
    return {
        "normal_rtl": shadow.rtl_paths(),
        "simulation_rtl": shadow.rtl_paths("simulation"),
        "authored_sources": shadow.authored_source_paths(),
        "top_module": shadow.raw.get("top_module", key),
        "march": shadow.compatibility_value("march")[0],
        "two_memory": shadow.compatibility_value("two_memory")[0],
        "wrapper_rtl": wrapper["selected_rtl"],
        "wrapper_top": wrapper["selected_top"],
        "wrapper_flags": wrapper["simulation_flags"],
        "include_dirs": wrapper["include_dirs"],
        "generic_map": wrapper["generic_map"],
        **consumer_jobs(shadow.raw, key),
    }


def compare(raw: Mapping[str, Any], shadow: Any, key: str) -> list[Disposition]:
    """Every difference is a blocker until an external review records it."""
    old = legacy_projection(raw, key)
    new = neutral_projection(shadow, key)
    result = []
    for name in RAW_FIELDS:
        left, right = field_state(raw, name), shadow.field_state(name)
        result.append(Disposition(f"{name}.state", "equal" if left == right else "blocker",
                                  left, right, "raw omission/null/presence"))
    for name in FIELDS:
        left, right = old[name], new[name]
        result.append(Disposition(name, "equal" if left == right else "blocker",
                                  left, right, "ordered effective value"))
    return result
