"""Check the selected NEORV32 Perf publication against source and saved pins."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from processor_ci_configuration_contracts import load_core, resolve_job


ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path("/home/gabcro/Code/Processor_CI/RV-Bench/cores/neorv32")
FLAT = Path("/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/neorv32.json")
CONFIG = ROOT / "published/core-config/perf/v1/neorv32.json"
RECEIPT = ROOT / "docs/evidence/perf-neorv32-fpga-source-stage-receipt.json"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _selected_files(records: list[dict], source: Path) -> bool:
    return all((source / row["path"]).is_file()
               and not (source / row["path"]).is_symlink()
               and (source / row["path"]).stat().st_size == row["size"]
               and _sha(source / row["path"]) == row["sha256"]
               for row in records)


def test_neorv32_published_order_library_and_drift_controls(tmp_path: Path) -> None:
    if not SOURCE.is_dir() or not FLAT.is_file():
        pytest.skip("selected RV-Bench NEORV32 checkout unavailable")
    published = json.loads(CONFIG.read_text())
    receipt = json.loads(RECEIPT.read_text())
    assert _sha(CONFIG) == receipt["published_config_sha256"]
    assert _sha(FLAT) == receipt["flat_config_sha256"]
    assert subprocess.check_output(["git", "-C", str(SOURCE), "rev-parse", "HEAD"], text=True).strip() == receipt["source_revision"]
    assert not subprocess.check_output(["git", "-C", str(SOURCE), "status", "--porcelain"], text=True).strip()
    job = resolve_job(load_core(published), stage="fpga_metrics",
                      source_revision=receipt["source_revision"], source_root=SOURCE,
                      consumer="perf", catalog=None, defaults={},
                      request={"frontend": "yosys", "frontend_version": "0.69+274"})
    records = receipt["ordered_sources"]
    assert len(records) == 20 and len({r["path"] for r in records}) == 20
    assert [r["path"] for r in records] == json.loads(FLAT.read_text())["files"]
    assert [r["path"] for r in records] == job.raw["rtl_files"]
    assert all(r["library"] == job.raw["vhdl_libraries"][r["path"]] == "neorv32"
               for r in records)
    assert job.raw["source_list_digest"] == receipt["source_list_digest"]
    assert job.raw["top"] == receipt["top"] == "neorv32_cpu"
    assert _selected_files(records, SOURCE)

    first = records[0]
    mutated = tmp_path / first["path"]
    mutated.parent.mkdir(parents=True)
    mutated.write_bytes((SOURCE / first["path"]).read_bytes() + b"\n")
    assert not _selected_files(records[:1], tmp_path)
    assert [records[1]["path"], records[0]["path"]] != job.raw["rtl_files"][:2]
    assert receipt["compile_outcome"]["synthesis"] == "passed"
    assert receipt["compile_outcome"]["timing_valid"] is False
