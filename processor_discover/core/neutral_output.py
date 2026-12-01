"""Project a validated Discover candidate into the neutral core-config/v1 shape.

The document describes the selected HDL input. Run outcomes, commands, and
compatibility assumptions remain in the separate discovery report.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator


_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "core-config-v1.json"


def project_neutral_core(
    flat: dict[str, Any], *, config_key: str,
    family: str | None = None, selected_values: dict[str, Any] | None = None,
    vhdl: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe the validated source closure without inventing other stages.

    A flat ``files`` base is preserved when an exact simulation delta can
    express the validated ``sim_files`` selection. Otherwise the validated
    list itself becomes the neutral base. The flat report retains the other
    list; no unreviewed ordered_override is invented.
    """
    simulation = flat.get("sim_files")
    if not isinstance(simulation, list) or not simulation:
        raise ValueError("neutral output requires a validated HDL source list")
    if not isinstance(config_key, str) or not config_key:
        raise ValueError("neutral output requires a config key")

    base = flat.get("files") or simulation
    if not isinstance(base, list):
        raise ValueError("neutral output requires a list for flat files")
    source_sets: dict[str, Any] = {"files": list(base)}
    if simulation != base:
        base_set, sim_set = set(base), set(simulation)
        exclude = [path for path in base if path not in sim_set]
        include = [path for path in simulation if path not in base_set]
        if [path for path in base if path in sim_set] + include != simulation:
            source_sets["files"] = list(simulation)
        else:
            source_sets["stages"] = {"simulation": {"exclude": exclude, "include": include}}
    if "include_dirs" in flat:
        source_sets["include_dirs"] = list(flat["include_dirs"])
    if "source_files" in flat:
        source_sets["source_files"] = list(flat["source_files"])
    if vhdl:
        source_sets["vhdl"] = json.loads(json.dumps(vhdl, allow_nan=False))

    document: dict[str, Any] = {
        "kind": "core-config",
        "schema_version": "1.0.0",
        "config_key": config_key,
        "name": flat.get("name"),
        "folder": flat.get("folder"),
        "repository": flat.get("repository"),
        "source_sets": source_sets,
        "elaboration": {"top": flat.get("top_module")},
    }
    if flat.get("pre_script"):
        # Preserve the declared preparation recipe as data. The report holds
        # the command that actually ran; consumers must review a recipe before
        # executing it in their own environment.
        document["preparation"] = {"generator": {"command": flat["pre_script"]}}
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
