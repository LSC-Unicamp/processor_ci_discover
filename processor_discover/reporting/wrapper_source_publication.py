"""Publish the reviewed Ibex Wrapper source closure from Discover evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path

from processor_discover.sources.verilog_dependencies import discover_verilog_dependencies


_ROOT = Path(__file__).resolve().parents[2]
_BASE = _ROOT / "published/core-config/v1/ibex.json"
_ORDER = _ROOT / "docs/evidence/cfg02-ibex/wrapper-prepared-source-order.json"
_REVISION = "19592a1fc7ba7e85427906cd4d86b8356b91a45d"
_BASE_SHA256 = "f960d51aa931b71fde06da1459edf01fd789fc7560040fff73f0b86de5d2f752"
_ORDER_SHA256 = "c4582deee14c2e0cc5fb1c2edff15cced03136209fee954667c156aa8b88e917"
_PREPROCESS_DEFINES = (
    "-DSIMULATION", "-DSYNTHESIS", "-DSYNTH", "-DEN_EXCEPT", "-DEN_RVZICSR",
)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_ibex_wrapper_document(base: dict, ordered: list[str],
                                discovered: list[str]) -> dict:
    """Add one complete Wrapper stage while retaining the lint stage."""
    if base.get("schema_version") != "1.0.0" or base.get("config_key") != "ibex":
        raise ValueError("expected the selected published Ibex core document")
    starting = base["source_sets"]["files"]
    if (len(starting) != 58 or len(ordered) != 65 or len(set(ordered)) != 65 or
            _digest(json.dumps(ordered, separators=(",", ":")).encode()) != _ORDER_SHA256 or
            set(discovered) != set(ordered) or len(set(discovered)) != 65 or
            not set(starting).issubset(ordered)):
        raise ValueError("discovered Ibex source closure differs from reviewed order")
    document = deepcopy(base)
    document["schema_version"] = "1.1.0"
    source_sets = document["source_sets"]
    if "." in source_sets["include_dirs"]:
        raise ValueError("published Ibex base unexpectedly contains the root include")
    source_sets["include_dirs"].append(".")
    source_sets["stages"]["wrapper_validation"] = {
        "include": [path for path in ordered if path not in starting],
        "ordered_override": {
            "files": ordered,
            "reason": "Discover prepared and reviewed Ibex Wrapper compilation order",
            "evidence_ref": "docs/evidence/cfg02-ibex/wrapper-prepared-source-order.json",
            "review_target": "WRAP-02",
        },
    }
    document["tool_options"] = {
        "wrapper_validation": {"defines": ["PIPELINED_WISHBONE"]}
    }
    document["execution"] = {
        "wrapper_validation": {
            "reason": "Selected Ibex Wrapper signature validation job",
            "evidence_ref": "docs/evidence/cfg02-ibex/wrapper-prepared-source-order.json",
            "review_target": "WRAP-02",
            "backend": "verilator",
            "timeout_seconds": 120,
            "simulation_cycles": 4000,
            "program_image": {"root": "wrapper", "path": "internal/memory.hex"},
            "second_memory": True,
            "data_program_image": {"root": "wrapper", "path": "internal/memory.hex"},
        }
    }
    return document


def publish_ibex_wrapper_sources(source_root: Path, output: Path) -> dict:
    """Run the selected frontend preparation and publish its checked source list."""
    from processor_ci_configuration_contracts import load_core, resolve_core_sources

    root = source_root.resolve(strict=True)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True,
        capture_output=True, check=True, timeout=10,
    ).stdout.strip()
    if revision != _REVISION or _digest(_BASE.read_bytes()) != _BASE_SHA256:
        raise ValueError("Ibex source revision or published base changed")
    base = json.loads(_BASE.read_bytes())
    order_evidence = json.loads(_ORDER.read_bytes())
    ordered = order_evidence["ordered_files"]
    if (order_evidence.get("source_revision") != _REVISION or
            order_evidence.get("ordered_list_sha256") != _ORDER_SHA256):
        raise ValueError("reviewed Ibex order evidence changed")
    selected = base["source_sets"]["files"]
    includes = base["source_sets"]["include_dirs"]
    for path in [*selected, *ordered]:
        candidate = root / path
        if (not isinstance(path, str) or Path(path).is_absolute() or
                ".." in Path(path).parts or candidate.is_symlink() or
                not candidate.is_file() or
                not candidate.resolve().is_relative_to(root)):
            raise ValueError("Ibex selected source path is unavailable or escapes checkout")
    include_paths = [root / path for path in [*includes, "."]]
    if any(path.is_symlink() or not path.is_dir() for path in include_paths):
        raise ValueError("Ibex include directory is unavailable")
    argv = [
        "verilator", "-E", "--top-module", "ibex_top", *_PREPROCESS_DEFINES,
        "--quiet", "-Wall", "-Wno-fatal", "-Wno-EOFNEWLINE",
        "-Wno-UNOPTFLAT", "-Wno-IMPLICIT", "-Wno-TIMESCALEMOD", "-Wno-UNUSED",
        *(str(root / path) for path in selected),
        *(f"-I{path}" for path in include_paths),
    ]
    before = {path: _digest((root / path).read_bytes()) for path in ordered}
    result = subprocess.run(argv, cwd=root, text=True, capture_output=True,
                            timeout=120, check=True)
    if not result.stdout.strip():
        raise ValueError("Verilator preprocessing produced no HDL")
    discovered = [Path(path).relative_to(root).as_posix() for path in
                  discover_verilog_dependencies(
                      result.stdout.splitlines(),
                      [str(root / path) for path in selected], str(root))]
    document = build_ibex_wrapper_document(base, ordered, discovered)
    if {path: _digest((root / path).read_bytes()) for path in ordered} != before:
        raise RuntimeError("Ibex selected sources changed during publication")
    core = load_core(document, config_key="ibex")
    projection = resolve_core_sources(core.raw, stage="wrapper_validation",
                                      source_root=root)
    if (projection["rtl_files"] != ordered or
            projection["include_dirs"] != [*includes, "."]):
        raise ValueError("published Wrapper stage does not resolve to prepared job")
    payload = (json.dumps(document, indent=2) + "\n").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        if output.read_bytes() != payload:
            raise FileExistsError("published Ibex Wrapper config differs from reviewed output")
    else:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=output.parent,
                                             prefix=f".{output.name}.", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, output)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return {"output": str(output), "source_revision": revision,
            "base_count": len(selected), "prepared_count": len(ordered),
            "ordered_list_sha256": _ORDER_SHA256,
            "preprocess_argv": argv, "source_sha256": before}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=(
        _ROOT / "published/core-config/wrapper/v1/ibex.json"))
    args = parser.parse_args()
    print(json.dumps(publish_ibex_wrapper_sources(args.source_root, args.output),
                     indent=2))


if __name__ == "__main__":
    main()
