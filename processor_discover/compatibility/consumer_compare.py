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
    "include_dirs", "generic_map",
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


# These are pre-execution read-site rules. The neutral side below is obtained
# through the accepted shadow API, independently of consumer_jobs(raw).
CONSUMER_SITES = {
    "wrapper": "processor_ci_wrapper/main.py:201-204,341,374-375",
    "inspector": "processor_ci_inspector/src/config.py:67-72; src/simulate.py:95-97; src/main.py:212-215",
    "ntv": "RV-Bench/src/rv_bench/integrations/ntv/bundle.py:35-36",
    "perf_asic": "processor_ci_perf/main.py:223-227",
    "perf_fpga": "processor_ci_perf/main.py:229-234",
    "rvbench": "RV-Bench/src/rv_bench/core/models.py:45-65; diagnostics/wrappers.py:200-239,421",
}


def consumer_rule_rows(raw: Mapping[str, Any], shadow: Any, key: str) -> list[dict[str, Any]]:
    """Native read-site rules against supported independent neutral methods.

    `shadow.raw` is deliberately never used as an expected effective value:
    it is only a copy of `raw`. Unsupported rule/mode combinations are
    unavailable, including direct pass-through fields without a neutral API.
    """
    rows: list[dict[str, Any]] = []

    def add(consumer: str, field: str, native: Any, expected: Any = None,
            *, available: bool = False, reason: str = "neutral API has no consumer-specific effective projection") -> None:
        rows.append({"consumer": consumer, "field": field,
                     "status": ("equal" if native == expected else "blocker") if available else "unavailable",
                     "native": native, "neutral": expected if available else None,
                     "evidence_kind": ("reviewed_consumer_blocker" if reason.startswith("reviewed Wrapper") else
                                       "independent_neutral_api" if available else "native_read_site_only"),
                     "read_site": CONSUMER_SITES[consumer], "reason": reason})

    files = raw.get("files") or raw.get("sim_files") or []
    source_is_vhdl = any(isinstance(x, str) and x.endswith((".vhd", ".vhdl")) for x in files)
    is_vhdl = source_is_vhdl  # default mode only; override mode is a separate unavailable stage.
    flags = list(raw.get("extra_flags", []) if is_vhdl or not source_is_vhdl else []) + list(raw.get("simulation_extra_flags", []))
    try:
        wrapper = shadow.wrapper_pre_discovery(processor=key)
    except Exception as exc:
        if key not in ("NOEL-V", "ReonV") or "unsupported_legacy_entry" not in str(exc):
            raise
        wrapper = None
    if wrapper is None:
        add("wrapper", "selected_rtl", files, available=True, expected=None,
            reason="reviewed Wrapper library-object blocker")
        for field in ("selected_top", "simulation_flags", "generic_map", "include_dirs"):
            add("wrapper", field, None,
                reason="Wrapper pre-discovery projection stopped on reviewed library-object blocker")
    else:
        for field, native in (("selected_rtl", list(files)),
                              ("selected_top", raw.get("top_module", key)),
                              ("simulation_flags", flags),
                              ("generic_map", raw.get("generic_map")),
                              ("include_dirs", raw.get("include_dirs", []))):
            add("wrapper", field, native, wrapper[field], available=True,
                reason="default mode; accepted Wrapper pre-discovery capture")
    add("wrapper", "override_hdl_type simulation_flags", None,
        reason="mode-specific generated HDL/call boundary unavailable except representative capture")

    inspector_files = (list(raw["sim_files"]) if raw.get("prefer_sim_files") and raw.get("sim_files") else
                       list(raw["sim_files"]) if "files" not in raw and "sim_files" in raw else raw.get("files"))
    add("inspector", "normalized_files", inspector_files,
        reason="config.py mutation has no neutral Inspector projection; null and empty files preserved")
    for field in ("include_dirs", "extra_flags", "rvbench_vhdl_generics", "rvbench_verilog_top_params"):
        add("inspector", field, raw.get(field), reason="direct pass-through; no neutral Inspector effective-job API")

    ntv_detect = (raw.get("sim_files") if raw.get("prefer_sim_files") else None) or raw.get("files") or []
    add("ntv", "native_vhdl_wrapper_detection_files", ntv_detect,
        reason="bundle.py detection only; wrapper availability and bundle stage unavailable")
    add("ntv", "bundle_all_files", [x.get("file", "") if isinstance(x, dict) else str(x)
                                    for x in (raw.get("sim_files") or raw.get("files") or [])],
        reason="CoreConfig.all_files selection; prepared bundle unavailable")

    for consumer in ("perf_asic", "perf_fpga"):
        add(consumer, "config_files", raw.get("files", []),
            reason="direct pass-through; neutral API has paths only, not Perf mode/staging")
        add(consumer, "config_include_dirs", raw.get("include_dirs", []),
            reason="direct pass-through; generated job unavailable")
        add(consumer, "effective_top", raw.get("top_module"),
            reason="CLI top or processorci_top precedes config override; use_pci_wrapper forces fpga_top; mode unavailable")

    normal = [x.get("file", "") if isinstance(x, dict) else str(x) for x in raw.get("files") or []]
    sim_entries = raw.get("sim_files") or raw.get("files") or []
    simulation = [x.get("file", "") if isinstance(x, dict) else str(x) for x in sim_entries]
    add("rvbench", "files", normal, shadow.rtl_paths(), available=True,
        reason="CoreConfig.files and neutral rtl_paths; ordered library objects retained in raw")
    add("rvbench", "all_files", simulation, shadow.rtl_paths("simulation"), available=True,
        reason="CoreConfig.all_files and neutral rtl_paths(simulation)")
    add("rvbench", "source_files", [str(x) for x in raw.get("source_files") or []],
        shadow.authored_source_paths(), available=True, reason="CoreConfig.source_files")
    add("rvbench", "two_memory", bool(raw.get("two_memory", False)),
        shadow.compatibility_value("two_memory")[0], available=True, reason="CoreConfig.two_memory")
    for field, value in (("diagnostic_files", sim_entries),
                         ("diagnostic_flags", list(raw.get("extra_flags") or []) + list(raw.get("simulation_extra_flags") or [])),
                         ("diagnostic_generic_map", raw.get("generic_map") or {})):
        add("rvbench", field, value,
            reason="diagnostics/wrappers.py pre-execution rule; no neutral diagnostics projection")
    return rows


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
