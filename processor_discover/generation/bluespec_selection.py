"""Explicit, bounded BSC variant inputs kept separate from reference configs."""

from __future__ import annotations

from pathlib import Path
import re

from processor_discover.generation.preparation_isolation import digest_preparation_artifact


_DEFINE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*(?:=[A-Za-z_0-9]+)?\Z")
_CODE = re.compile(r"G[0-9]{4}\Z")
_FLUTE_KEYS = {"BTB_Num_Sets", "RAS_Capacity", "TLB0_Size", "KB_per_Cache", "Ways_per_CSet"}
_FLUTE_INPUTS = {
    "src_Core/CPU/Branch_Predictor.bsv": "9ee108b45a0b606217160b2b4d40e6f5c094ee3c07bed44983061f572f0b24d2",
    "src_Core/Near_Mem_VM_WB_L1/TLB.bsv": "52a3e1fd2df0130f37dfcf64de4fbc838f5c36dbafad0f356c15bbc916266f63",
    "src_Core/Cache_Config/Gen_BSV_Cache_Decls.py": "e93cae8050508b0851bfc649d1601cc709753f4ca3d6b6ae81f8fecdc5d7fb3b",
    "src_Core/Cache_Config/RV64_8KB_2way_args.yaml": "386f6e9122fba4dd455bdb70c65ac4457a71996d81a4bdff7d3416c3c30d5b5f",
    "src_Core/Cache_Config/RV64_Sv39_8KB_2way_args.yaml": "aa565b58c6c9ce007437de0138a1dbc093922fb7e59940b9827c73eebc40ce18",
}


def parse_bsc_selection(raw: object) -> dict:
    """Validate a caller's exact BSC macro and package-path selection."""
    if not isinstance(raw, dict) or set(raw) - {"schema_version", "defines", "search_paths", "demote_errors", "source_parameters"}:
        raise ValueError("unsupported BSC selection fields")
    if raw.get("schema_version") != "1.0":
        raise ValueError("BSC selection requires schema_version 1.0")
    defines = raw.get("defines")
    paths = raw.get("search_paths")
    demote = raw.get("demote_errors", [])
    if (not isinstance(defines, list) or not defines or len(defines) > 128
            or any(not isinstance(x, str) or not _DEFINE.fullmatch(x) for x in defines)):
        raise ValueError("BSC defines must be a bounded list of literal NAME[=VALUE] tokens")
    names = [token.partition("=")[0] for token in defines]
    if len(names) != len(set(names)) or {"RV32", "RV64"} <= set(names):
        raise ValueError("duplicate or conflicting BSC defines")
    if (not isinstance(paths, list) or not paths or len(paths) > 128
            or any(not isinstance(x, str) or not x or ":" in x or "\\" in x or "\x00" in x
                   for x in paths) or len(paths) != len(set(paths))):
        raise ValueError("BSC search_paths must be distinct literal paths")
    if (not isinstance(demote, list) or len(demote) > 32
            or any(not isinstance(x, str) or not _CODE.fullmatch(x) for x in demote)
            or len(demote) != len(set(demote))):
        raise ValueError("BSC demote_errors must be distinct Gnnnn codes")
    source_parameters = raw.get("source_parameters", {})
    if (not isinstance(source_parameters, dict) or set(source_parameters) - _FLUTE_KEYS
            or any(type(value) is not int or value < 1 or value > 4096
                   for value in source_parameters.values())):
        raise ValueError("unsupported BSC source parameter selection")
    if ("KB_per_Cache" in source_parameters) != ("Ways_per_CSet" in source_parameters):
        raise ValueError("cache size and ways must be selected together")
    if source_parameters and ("RV64" not in names or "src_Core/Near_Mem_VM_WB_L1" not in paths):
        raise ValueError("reviewed source parameters require RV64 WB_L1 selection")
    return {"defines": list(defines), "search_paths": list(paths),
            "demote_errors": list(demote), "source_parameters": dict(source_parameters)}


def validate_bsc_selection_paths(selection: dict, source_root: Path) -> None:
    """Bind package paths to the staged checkout without following symlinks."""
    root = source_root.resolve(strict=True)
    for item in selection["search_paths"]:
        if item == "%/Libraries":
            continue
        path = Path(item)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("BSC package path must be repository-relative")
        current = root
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("BSC package path contains a symlink")
        if not current.is_dir() or not current.resolve().is_relative_to(root):
            raise ValueError("BSC package path is unavailable or escapes checkout")


def apply_reviewed_source_parameters(stage: Path, selection: dict) -> list[str]:
    """Apply the pinned Flute BSV typedef inputs only in a disposable stage."""
    values = selection["source_parameters"]
    if not values:
        return []
    required = ["src_Core/CPU/Branch_Predictor.bsv",
                "src_Core/Near_Mem_VM_WB_L1/TLB.bsv"]
    if "KB_per_Cache" in values:
        required.extend(["src_Core/Cache_Config/Gen_BSV_Cache_Decls.py",
                         "src_Core/Cache_Config/RV64_8KB_2way_args.yaml",
                         "src_Core/Cache_Config/RV64_Sv39_8KB_2way_args.yaml"])
    for rel in required:
        if digest_preparation_artifact(stage, rel, max_bytes=1024 * 1024) != _FLUTE_INPUTS[rel]:
            raise ValueError(f"reviewed BSC source input changed: {rel}")
    edits = {
        "src_Core/CPU/Branch_Predictor.bsv": [
            ("typedef  512  BTB_Num_Sets;", "BTB_Num_Sets"),
            ("typedef  16  RAS_Capacity;", "RAS_Capacity"),
        ],
        "src_Core/Near_Mem_VM_WB_L1/TLB.bsv": [
            ("typedef  16                    TLB0_Size;", "TLB0_Size"),
        ],
    }
    changed = []
    for rel, replacements in edits.items():
        path = stage / rel
        text = path.read_text(encoding="utf-8")
        original = text
        for literal, name in replacements:
            if name in values:
                if text.count(literal) != 1:
                    raise ValueError(f"reviewed BSC typedef is ambiguous: {name}")
                text = text.replace(literal, re.sub(r"\d+", str(values[name]), literal, count=1))
        if text != original:
            path.write_text(text, encoding="utf-8")
            changed.append(rel)
    return changed


def cache_generation_inputs(selection: dict) -> list[tuple[str, str, str]]:
    """Return pinned source YAML inputs for the selected cache sizes."""
    if "KB_per_Cache" not in selection["source_parameters"]:
        return []
    return [(name, _FLUTE_INPUTS["src_Core/Cache_Config/Gen_BSV_Cache_Decls.py"],
             _FLUTE_INPUTS[f"src_Core/Cache_Config/{name}"])
            for name in ("RV64_8KB_2way_args.yaml", "RV64_Sv39_8KB_2way_args.yaml")]
