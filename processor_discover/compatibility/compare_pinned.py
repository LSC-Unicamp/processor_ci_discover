"""Run a bounded read-only comparison against the accepted neutral package."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .consumer_compare import compare


def run(corpus: Path, neutral_src: Path, baseline: Path, keys: list[str]) -> dict:
    if not baseline.is_file():
        return {"status": "blocked", "reason": f"missing baseline: {baseline}"}
    try:
        pinned = json.loads(baseline.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "blocked", "reason": f"invalid baseline: {exc}"}
    if pinned.get("config_count") != 202 or len(pinned.get("cases", {})) != 202:
        return {"status": "blocked", "reason": "baseline is not the pinned 202 selection"}
    module_path = neutral_src / "processor_ci_configuration_contracts" / "core.py"
    if not module_path.is_file():
        return {"status": "blocked", "reason": f"missing neutral module: {module_path}"}
    # The accepted package uses importlib.resources and dataclasses; import via
    # its source root, with the caller supplying the exact read-only checkout.
    import sys
    sys.path.insert(0, str(neutral_src))
    try:
        from processor_ci_configuration_contracts import load_legacy
    except ImportError as exc:
        return {"status": "blocked", "reason": f"neutral import: {exc}"}
    cases = {}
    for key in keys:
        path = corpus / f"{key}.json"
        if key not in pinned["cases"]:
            cases[key] = {"status": "blocked", "reason": "key absent from pinned baseline"}
            continue
        if not path.is_file():
            cases[key] = {"status": "skipped", "reason": f"missing config: {path}"}
            continue
        try:
            source = path.read_bytes()
            if hashlib.sha256(source).hexdigest() != pinned["cases"][key]["file_sha256"]:
                cases[key] = {"status": "blocked", "reason": "config digest differs from pinned baseline"}
                continue
            raw = json.loads(source)
            shadow = load_legacy(raw, config_key=key, adapter_version="d5a-5a1")
            rows = compare(raw, shadow, key)
            native = pinned["cases"][key]["native"]
            for field in ("normal_rtl", "simulation_rtl", "authored_sources", "march", "two_memory"):
                expected = native[field]
                actual = next(row.legacy for row in rows if row.field == field)
                if actual != expected:
                    cases[key] = {"status": "blocker", "reason": f"native baseline {field} differs"}
                    break
            if key in cases:
                continue
        except (OSError, ValueError, TypeError, KeyError) as exc:
            cases[key] = {"status": "blocked", "reason": str(exc)}
            continue
        failures = [r.__dict__ for r in rows if r.status != "equal"]
        cases[key] = {"status": "blocker" if failures else "equal",
                      "equal_fields": len(rows) - len(failures), "differences": failures}
    return {"status": "bounded_comparison", "cases": cases,
            "unresolved": ["Inspector final job", "NTV bundle", "Perf ASIC/FPGA job",
                           "RV-Bench frontend argv", "Wrapper final validation argv"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--neutral-src", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("keys", nargs="+", help="explicit bounded config keys")
    args = parser.parse_args()
    print(json.dumps(run(args.corpus, args.neutral_src, args.baseline, args.keys), indent=2))


if __name__ == "__main__":
    main()
