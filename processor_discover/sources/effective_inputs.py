"""Selected-job compilation inputs, kept as report evidence only."""

from __future__ import annotations

from pathlib import Path

from processor_discover.sources.sv_switches import classify_switch
from processor_discover.sources.vhdl_inputs import extract_ghdl_analyze_argv


_SV_CONTROLS = {"verilator", "--lint-only", "-Wall", "-Wno-fatal",
                "--no-timing", "-Wno-PROCASSWIRE", "--relative-includes",
                "--language", "--sv", "--top-module"}
_GHDL_CONTROLS = {"ghdl", "-a", "--warn-error=binding", "-Wno-hide"}


def _sv_job(inv, authored):
    argv = list(inv.argv)
    controls = set(_SV_CONTROLS)
    controls.update(arg for arg in argv if arg.startswith("--language="))
    records = classify_switch(
        argv, authored_include_dirs=authored["include_dirs"],
        authored_defines=authored["defines"],
        authored_source_files=authored["files"],
        discover_control_flags=controls,
    )
    switches = []
    for index, record in enumerate(records):
        if not record.observed:
            continue
        origin = record.provenance
        # The runner owns these option values as well as their option tokens.
        if index and argv[index - 1] in ("--top-module", "--language"):
            origin = "discover_control"
        if record.switch in ("-DEN_EXCEPT", "-DEN_RVZICSR"):
            origin = "discover_control"
        if record.switch.startswith("-I") and record.switch[2:] not in authored["include_dirs"]:
            origin = "unknown"
        if (record.switch.startswith(("-D", "+define+"))
                and record.switch not in authored["define_flags"]
                and record.switch not in ("-DEN_EXCEPT", "-DEN_RVZICSR")):
            origin = "unknown"
        switches.append({"token": record.switch, "kind": record.origin,
                         "origin": origin, "status": "confirmed" if origin != "unknown" else "unknown"})
    files = [item["token"] for item in switches if item["kind"] == "source_file"]
    includes = [arg[2:] for arg in argv if arg.startswith("-I") and len(arg) > 2]
    defines = [arg for arg in argv if arg.startswith(("-D", "+define+"))]
    language = [arg for i, arg in enumerate(argv) if arg.startswith("--language=")
                or arg == "--language" or (i and argv[i - 1] == "--language") or arg == "--sv"]
    return {"invocation_id": inv.invocation_id, "outcome": inv.outcome,
            "argv": argv, "source_files": files, "include_dirs": includes,
            "defines": defines, "language": language, "libraries": [],
            "switches": switches,
            "unmatched_authored": [r.switch for r in records if not r.observed]}


def _vhdl_job(inv, authored):
    argv = list(inv.argv)
    parsed = extract_ghdl_analyze_argv([inv])[0]
    switches = []
    files = parsed["source_files"]
    standard_seen = False
    for arg in argv:
        if arg in files:
            kind, origin = "source_file", ("authored_selection" if arg in authored["files"] else "unknown")
        elif arg.startswith(("-I", "-P")) and len(arg) > 2:
            kind = "include_dir"
            workdir = next((token[10:] for token in argv if token.startswith("--workdir=")), None)
            origin = ("discover_control" if arg.startswith("-P") and arg[2:] == workdir
                      else "authored_selection" if arg[2:] in authored["include_dirs"] else "unknown")
        elif arg.startswith("--work="):
            kind, origin = "library", ("authored_selection" if authored["libraries"].get(files[0] if files else "") == arg[7:] else "unknown")
        elif arg.startswith("--std="):
            kind = "language"
            # The runner contributes the first --std=08. Any later occurrence
            # came from extra flags and has no separately recorded origin.
            origin = "discover_control" if arg == "--std=08" and not standard_seen else "unknown"
            standard_seen = True
        elif arg.startswith("--workdir=") or arg in _GHDL_CONTROLS:
            kind, origin = "control", "discover_control"
        else:
            kind, origin = "other", "unknown"
        switches.append({"token": arg, "kind": kind, "origin": origin,
                         "status": "confirmed" if origin != "unknown" else "unknown"})
    explicit_libraries = [arg[7:] for arg in argv if arg.startswith("--work=")]
    library = explicit_libraries[0] if len(explicit_libraries) == 1 else None
    # GHDL's omitted --work is an implicit default, without independent
    # versioned documentation here. Record the observed absence, not a default claim.
    libraries = [{"source_file": path, "library": library,
                  "origin": "authored_selection" if library and authored["libraries"].get(path) == library else "unknown"}
                 for path in files]
    return {"invocation_id": inv.invocation_id, "outcome": inv.outcome,
            "argv": argv, "source_files": files, "include_dirs": parsed["include_dirs"],
            "defines": [], "language": [arg for arg in argv if arg.startswith("--std=")],
            "libraries": libraries, "switches": switches,
            "unmatched_authored": []}


def assemble_effective_inputs(report, vhdl_contract=None):
    """Compare the selected plan at the actual selected HDL invocation boundary."""
    candidate = report.successful_candidate
    if candidate is None:
        return {"status": "unavailable", "candidate_id": None, "reason": "no selected successful candidate",
                "authored": None, "jobs": [], "tool_defaults": [], "issues": ["no selected successful job"]}
    plan = report.source_plan or {}
    manifest = report.manifest_selection or {}
    authored_plan = manifest.get("status") == "supported" or plan.get("source_origin") == "caller_vhdl_source_contract"
    files = list(plan.get("effective_files", [])) if authored_plan else []
    includes = list(plan.get("ordered_include_dirs", [])) if manifest.get("status") == "supported" else []
    defines = list(plan.get("ordered_defines", [])) if manifest.get("status") == "supported" else []
    binding = (vhdl_contract or {}).get("source_sets", {}).get("vhdl", {})
    if not binding:
        binding = candidate.build_context.get("vhdl_binding") or {}
    default_library = binding.get("default_library", "work")
    overrides = binding.get("library_overrides", binding.get("libraries", {}))
    libraries = {path: overrides.get(path, default_library) for path in files if Path(path).suffix.lower() in {".vhd", ".vhdl"}}
    authored = {"files": files, "include_dirs": includes, "defines": defines,
                "define_flags": ["+define+" + name for name in defines], "libraries": libraries,
                "source_ref": "manifest_selection" if manifest.get("status") == "supported" else
                              ("source_plan" if authored_plan else None)}
    jobs = []
    for inv in candidate.invocations:
        if inv.command == "verilator" and inv.argv:
            jobs.append(_sv_job(inv, authored))
        elif inv.command == "ghdl" and len(inv.argv) > 1 and inv.argv[1] == "-a":
            jobs.append(_vhdl_job(inv, authored))
    issues = []
    contradictions = []
    if not authored_plan:
        issues.append("selected authored source plan unavailable")
    if not jobs:
        issues.append("selected HDL invocation unavailable")
    for job in jobs:
        if job["outcome"] != "success":
            issues.append("invocation " + job["invocation_id"] + " did not succeed")
        if authored_plan and job["source_files"] != files and job["argv"][0] == "verilator":
            contradictions.append("source order differs from authored plan")
        if job["unmatched_authored"]:
            issues.append("authored switches absent from argv")
        observed_authored_includes = [path for path in job["include_dirs"] if path in includes]
        if manifest.get("status") == "supported" and observed_authored_includes != includes:
            contradictions.append("include order differs from authored plan")
        if manifest.get("status") == "supported" and [d for d in job["defines"] if d.startswith("+define+")] != authored["define_flags"]:
            contradictions.append("define order differs from authored plan")
        for item in job["libraries"]:
            if item["library"] is not None and item["library"] != libraries.get(item["source_file"]):
                contradictions.append("library differs from authored plan: " + item["source_file"])
    ghdl = [job for job in jobs if job["argv"][0] == "ghdl"]
    if ghdl and [path for job in ghdl for path in job["source_files"]] != files:
        contradictions.append("GHDL analyze source order differs from authored plan")
    if ghdl and any(job["libraries"] and any(item["library"] is None for item in job["libraries"]) for job in ghdl):
        issues.append("GHDL implicit work library lacks independent default evidence")
    if ghdl and any(sum(arg.startswith("--std=") for arg in job["argv"]) > 1 for job in ghdl):
        issues.append("repeated GHDL standard flag")
    # Unknown origins remain visible even if the comparable dimensions agree.
    if any(s["origin"] == "unknown" for job in jobs for s in job["switches"]):
        issues.append("captured switches have unknown origin")
    issues = contradictions + issues
    status = ("unavailable" if not jobs or any(j["outcome"] != "success" for j in jobs)
              else "unsupported" if contradictions else "unknown" if issues else "supported")
    return {"status": status, "candidate_id": candidate.candidate_id,
            "reason": "" if not issues else issues[0], "authored": authored,
            "jobs": jobs, "tool_defaults": [], "issues": list(dict.fromkeys(issues))}
