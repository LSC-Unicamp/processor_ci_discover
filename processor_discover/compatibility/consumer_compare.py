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
    "inspector": "processor_ci_inspector/src/config.py:67-72; src/simulate.py:95-97; src/cocotb_makefile_creator.py:168",
    "ntv": "RV-Bench/src/rv_bench/integrations/ntv/bundle.py:35-36",
    "perf_asic": "processor_ci_perf/main.py:223-227",
    "perf_fpga": "processor_ci_perf/main.py:229-234",
    "rvbench": "RV-Bench/src/rv_bench/core/models.py:45-65; diagnostics/wrappers.py:200-239,421",
}


def consumer_rule_rows(raw: Mapping[str, Any], shadow: Any, key: str) -> list[dict[str, Any]]:
    """Compare native read-site rules with the accepted pure consumer APIs."""
    from processor_ci_configuration_contracts import (
        inspector_inputs, ntv_inputs, perf_inputs, rvbench_diagnostic_inputs,
    )
    rows: list[dict[str, Any]] = []

    def add(consumer: str, field: str, native: Any, expected: Any = None,
            *, available: bool = True, reason: str = "config-derived read-site input") -> None:
        rows.append({"consumer": consumer, "field": field,
                     "status": ("equal" if native == expected else "blocker") if available else "unavailable",
                     "native": native, "actual": native, "neutral": expected if available else None,
                     "evidence_kind": "independent_neutral_api" if available else "runtime_or_caller_context",
                     "read_site": CONSUMER_SITES[consumer], "reason": reason})

    files = raw.get("files") or raw.get("sim_files") or []
    flags = list(raw.get("extra_flags", [])) + list(raw.get("simulation_extra_flags", []))
    try:
        wrapper = shadow.wrapper_pre_discovery(processor=key)
    except Exception as exc:
        if key not in ("NOEL-V", "ReonV") or "unsupported_legacy_entry" not in str(exc):
            raise
        wrapper = None
    if wrapper is None:
        add("wrapper", "selected_rtl", files, None,
            reason="reviewed Wrapper library-object blocker")
        rows[-1]["status"] = "blocker"
        for field in ("selected_top", "simulation_flags", "generic_map", "include_dirs"):
            add("wrapper", field, None, available=False,
                reason="Wrapper projection stopped on reviewed library-object blocker")
    else:
        for field, native in (("selected_rtl", list(files)),
                              ("selected_top", raw.get("top_module", key)),
                              ("simulation_flags", flags),
                              ("generic_map", raw.get("generic_map")),
                              ("include_dirs", raw.get("include_dirs", []))):
            add("wrapper", field, native, wrapper[field], reason="default mode; accepted pre-discovery capture")
    add("wrapper", "override_hdl_type simulation_flags", None, available=False,
        reason="requires override mode and generated HDL")

    inspector = inspector_inputs(shadow, cpu_name=key)
    if raw.get("prefer_sim_files") and raw.get("sim_files"):
        normalized = list(raw["sim_files"])
    elif "files" not in raw and "sim_files" in raw:
        normalized = list(raw["sim_files"]) if raw["sim_files"] is not None else None
    else:
        normalized = raw.get("files", [])
    for field, native in (("normalized_files", normalized),
                          ("simulate_raw_files", raw.get("files", [])),
                          ("selected_top", raw.get("top_module", key)),
                          ("include_dirs", raw.get("include_dirs", [])),
                          ("extra_flags", raw.get("extra_flags", [])),
                          ("simulation_extra_flags", raw.get("simulation_extra_flags", [])),
                          ("rvbench_vhdl_generics", raw.get("rvbench_vhdl_generics"))):
        add("inspector", field, native, inspector[field],
            available=field not in inspector["unavailable"],
            reason=inspector["unavailable"].get(field, "config.py mutation or separate simulate.py reread"))
    # Every pinned legacy config omits this optional field. Inspector's
    # config.get() therefore takes its no-parameter branch, and the neutral
    # legacy document independently preserves that omission. A present value
    # still needs an approved typed projection before it can compare equal.
    verilog_param_state = field_state(raw, "rvbench_verilog_top_params")
    add("inspector", "rvbench_verilog_top_params", verilog_param_state,
        shadow.field_state("rvbench_verilog_top_params"),
        available=verilog_param_state == "omitted",
        reason=("omitted; Inspector config.get takes the no-parameter branch"
                if verilog_param_state == "omitted" else
                "neutral Inspector API omits effective Verilog top parameters"))
    add("inspector", "prepared_makefile_and_argv", None, available=False,
        reason="requires prepared files, simulator selection and runtime tools")

    ntv = ntv_inputs(shadow)
    detection = (raw.get("sim_files") if raw.get("prefer_sim_files") else None) or raw.get("files") or []
    all_entries = raw.get("sim_files") or raw.get("files") or []
    paths = [str(e.get("file", "")) if isinstance(e, dict) else str(e) for e in all_entries]
    has_vhdl = any(str(e.get("file", "") if isinstance(e, dict) else e).lower().endswith((".vhd", ".vhdl")) for e in detection)
    for field, native, expected in (("detection_entries", detection, ntv["detection_entries"]),
                                    ("all_files_entries", all_entries, ntv["all_files_entries"]),
                                    ("all_files_paths", paths, ntv["all_files_paths"]),
                                    ("detection_has_vhdl", has_vhdl, ntv["detection_has_vhdl"])):
        add("ntv", field, native, expected, reason="bundle.py detection or CoreConfig.all_files")
    add("ntv", "prepared_bundle_and_frontend_argv", None, available=False,
        reason="requires wrapper directory, prepared work tree and runtime tools")

    # These are explicit config-override contexts. The actual caller's CLI top,
    # mode and wrapper choice are not inferred from the config.
    for mode in ("asic", "fpga"):
        consumer = "perf_" + mode
        perf = perf_inputs(shadow, mode=mode, cli_top=None, use_config=True,
                           running_from_rvbench=False, use_pci_wrapper=False)
        for field, native in (("config_override", True),
                              ("selected_files", raw.get("files", [])),
                              ("include_dirs", raw.get("include_dirs", [])),
                              ("generic_map", raw.get("generic_map"))):
            add(consumer, field, native, perf[field], reason="explicit use_config=True branch")
        if "top_module" in raw:
            add(consumer, "selected_top", raw["top_module"], perf["selected_top"],
                reason="explicit config top override")
        else:
            add(consumer, "selected_top", None, available=False,
                reason="CLI top was not supplied; config omits top_module")
        add(consumer, "generated_job_and_argv", None, available=False,
            reason="requires actual mode, CLI flow options, prepared files and tools")
        add(consumer, "cli_top_params", None, available=False,
            reason="Perf top_params are supplied by caller, not config")

    normal = [x.get("file", "") if isinstance(x, dict) else str(x) for x in raw.get("files") or []]
    sim_entries = raw.get("sim_files") or raw.get("files") or []
    simulation = [x.get("file", "") if isinstance(x, dict) else str(x) for x in sim_entries]
    for field, native, expected in (("files", normal, shadow.rtl_paths()),
                                    ("all_files", simulation, shadow.rtl_paths("simulation")),
                                    ("source_files", [str(x) for x in raw.get("source_files") or []], shadow.authored_source_paths()),
                                    ("two_memory", bool(raw.get("two_memory", False)), shadow.compatibility_value("two_memory")[0])):
        add("rvbench", field, native, expected, reason="CoreConfig selection")
    diag = rvbench_diagnostic_inputs(shadow)
    excludes = {str(e.get("file", "") if isinstance(e, dict) else e) for e in raw.get("wrapper_exclude_files", [])}
    selected = [e for e in sim_entries if str(e.get("file", "") if isinstance(e, dict) else e) not in excludes]
    for field, native in (("source_entries", sim_entries), ("selected_entries", selected),
                          ("include_dirs", raw.get("include_dirs") or []),
                          ("configured_flags", list(raw.get("extra_flags") or []) + list(raw.get("simulation_extra_flags") or [])),
                          ("generic_map", raw.get("generic_map") or {}),
                          ("work_library", raw.get("work_library") or "work"),
                          ("two_memory", bool(raw.get("two_memory", False)))):
        add("rvbench", "diagnostic_" + field, native, diag[field],
            reason="diagnostics/wrappers.py before filesystem filtering")
    add("rvbench", "existing_sources_normalized_flags_and_argv", None, available=False,
        reason="requires repository filesystem, path normalization and frontend tools")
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
