"""Project a validated Discover candidate into the neutral core-config/v1 shape.

The document describes the selected HDL input. Run outcomes, commands, and
compatibility assumptions remain in the separate discovery report.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "core-config-v1.1.json"


def project_neutral_core(
    flat: dict[str, Any], *, config_key: str,
    family: str | None = None, selected_values: dict[str, Any] | None = None,
    vhdl: dict[str, Any] | None = None,
    tool_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe the validated source closure without inventing other stages.

    Only the successful candidate's effective ``sim_files`` list is known to
    have passed this run's HDL validation. A broader flat ``files`` list is
    retained in the report, not promoted as another validated source stage.
    Separately reviewed multi-stage publications can use neutral stage deltas.
    """
    simulation = flat.get("sim_files")
    if not isinstance(simulation, list) or not simulation:
        raise ValueError("neutral output requires a validated HDL source list")
    if any(not isinstance(path, str) or not path for path in simulation) or \
            len(simulation) != len(set(simulation)):
        raise ValueError("neutral core-config/v1 validation failed: invalid or duplicate selected source")
    if not isinstance(config_key, str) or not config_key:
        raise ValueError("neutral output requires a config key")

    library_by_file = dict((vhdl or {}).get("library_overrides", {}))
    default_library = (vhdl or {}).get("default_library", "work")
    if library_by_file.keys() - set(simulation):
        raise ValueError("VHDL library evidence references an unselected source")
    source_entries = [
        {"file": path, "library": library_by_file.get(path, default_library)}
        if vhdl and Path(path).suffix.lower() in {".vhd", ".vhdl"} else path
        for path in simulation
    ]
    source_sets: dict[str, Any] = {"files": source_entries}
    if "include_dirs" in flat:
        source_sets["include_dirs"] = list(flat["include_dirs"])
    if "source_files" in flat:
        source_sets["source_files"] = list(flat["source_files"])
    if vhdl:
        source_sets["vhdl"] = {"default_library": default_library}

    document: dict[str, Any] = {
        "kind": "core-config",
        "schema_version": "1.1.0",
        "config_key": config_key,
        "name": flat.get("name"),
        "folder": flat.get("folder"),
        "repository": flat.get("repository"),
        "source_sets": source_sets,
        "elaboration": {"top": flat.get("top_module")},
    }
    if tool_options:
        document["tool_options"] = json.loads(json.dumps(tool_options, allow_nan=False))
    if flat.get("pre_script"):
        # Preserve the declared preparation recipe as data. The report holds
        # the command that actually ran; consumers must review a recipe before
        # executing it in their own environment.
        document["preparation"] = {"generator": {"command": flat["pre_script"]}}
    if flat.get("preparation"):
        if not isinstance(flat["preparation"], dict):
            raise ValueError("neutral output requires structured preparation evidence")
        prepared = json.loads(json.dumps(flat["preparation"], allow_nan=False))
        overlap = set(document.get("preparation", {})).intersection(prepared)
        if overlap:
            raise ValueError("neutral preparation evidence conflicts with generated recipe")
        document.setdefault("preparation", {}).update(prepared)
    if flat.get("source_revision"):
        document["source_revision"] = flat["source_revision"]
    if selected_values is not None or family is not None:
        design: dict[str, Any] = {}
        if family is not None:
            design["family"] = family
        if selected_values is not None:
            design["selected_values"] = json.loads(json.dumps(selected_values, allow_nan=False))
        document["design"] = design

    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    error = next(iter(Draft202012Validator(schema).iter_errors(document)), None)
    if error is not None:
        path = "$" + "".join(f"[{part!r}]" for part in error.absolute_path)
        raise ValueError(f"neutral core-config/v1 validation failed at {path}: {error.message}")
    return document
