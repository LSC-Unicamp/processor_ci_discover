"""Bounded stdlib YAML adapter for a selected source-owned BSC cache generator.

Executed only inside Discover's preparation sandbox. The upstream generator
imports ``yaml`` for six flat scalar inputs; this adapter supplies exactly that
read interface without depending on an ambient Python package installation.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import runpy
import sys
import types


KEYS = {"bsv_package_name", "Bits_per_PA", "KB_per_Cache", "Bits_per_CWord",
        "CWords_per_CLine", "Ways_per_CSet"}


def load_flat_yaml(stream):
    values = {}
    for line in stream:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        key, separator, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if not separator or key not in KEYS or key in values or not value:
            raise ValueError("unsupported cache generator YAML")
        values[key] = value if key == "bsv_package_name" else int(value)
    if set(values) != KEYS:
        raise ValueError("incomplete cache generator YAML")
    return values


def main() -> int:
    if len(sys.argv) != 5:
        raise SystemExit("usage: bluespec_cache_runner.py SCRIPT_SHA YAML_SHA YAML KB:WAYS")
    script_digest, yaml_digest, yaml_name, sizes = sys.argv[1:]
    kb, separator, ways = sizes.partition(":")
    if (not separator or not kb.isdecimal() or not ways.isdecimal()
            or int(kb) < 1 or int(ways) < 1):
        raise SystemExit("cache sizes must be positive integer literals")
    script = Path("Gen_BSV_Cache_Decls.py")
    yaml_path = Path(yaml_name)
    if (yaml_path.name != yaml_name or not yaml_name.endswith("_args.yaml")
            or hashlib.sha256(script.read_bytes()).hexdigest() != script_digest
            or hashlib.sha256(yaml_path.read_bytes()).hexdigest() != yaml_digest):
        raise SystemExit("source-owned cache generator input changed")
    yaml = types.ModuleType("yaml")
    yaml.load = load_flat_yaml
    sys.modules["yaml"] = yaml
    sys.argv = [str(script), "--yaml_file", yaml_name,
                "--KB_per_Cache", kb, "--Ways_per_CSet", ways]
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
