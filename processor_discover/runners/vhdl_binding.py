"""Read-only opt-in VHDL source binding over the neutral core contract."""

from pathlib import Path


def resolve_binding(document: dict, root: str, top_file: str) -> dict:
    from processor_ci_configuration_contracts import resolve_core_sources

    selected = resolve_core_sources(document, stage="normal", source_root=Path(root))
    files = selected["rtl_files"]
    libraries = selected["vhdl_libraries"]
    overrides = document.get("source_sets", {}).get("vhdl", {}).get("library_overrides", {})
    if any(path not in libraries for path in overrides):
        raise ValueError("invalid_library_override: override requires an effective VHDL file")
    if any(path not in libraries for path in files):
        raise ValueError("non_vhdl_source: VHDL binding requires a VHDL-only closure")
    normalized_top = Path(top_file).as_posix()
    if normalized_top not in libraries:
        raise ValueError("unknown_top_file: top must be in the effective VHDL closure")
    return {"files": files, "libraries": libraries, "top_library": libraries[normalized_top]}
