"""Single focused test: two-root failing-replay with on-disk replay_argv execution."""

import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.config_generator import generate_processor_config


FIXTURE_SHA256 = "d0e546f3cce3985ac1e22e6a94de8b20086204b5a23143d0c8d4359a6328dce5"
EXPECTED_VERILATOR_VERSION = "Verilator 5.054 2026-11-01 rev v5.054"


def _check_fixture_digest(fixture_path: Path) -> str:
    """Return the SHA-256 of *fixture_path* as a 64-char hex string."""
    return sha256(fixture_path.read_bytes()).hexdigest()


def _check_verilator_version() -> str | None:
    """Return the exact ``verilator --version`` output, or ``None`` if unavailable."""
    path = shutil.which("verilator")
    if path is None:
        return None
    result = subprocess.run(
        [path, "--version"],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip().splitlines()[0]


def test_phase2a_failing_replay(tmp_path):
    """One test that: (a) asserts fixture SHA-256, (b) pins the exact
    Verilator version (skip with reason on mismatch), (c) runs Discover
    on two separate roots, (d) asserts stable ordered IDs and failure
    evidence, (e) replays the normalised ``replay_argv`` from the fresh
    second root and re-checks failure / missing-module evidence."""

    # ── (a) Fixture digest ─────────────────────────────────────────────
    fixture_path = (
        Path(__file__).resolve().parent
        / "fixtures" / "phase2a_fail" / "CpuCore.sv"
    )
    actual_sha = _check_fixture_digest(fixture_path)
    assert actual_sha == FIXTURE_SHA256, (
        f"Fixture SHA-256 mismatch: expected {FIXTURE_SHA256}, got {actual_sha}"
    )

    # ── (b) Verilator version pin ──────────────────────────────────────
    ver = _check_verilator_version()
    if ver is None:
        pytest.skip("Verilator is not available on PATH")
    if ver != EXPECTED_VERILATOR_VERSION:
        pytest.skip(
            f"Verilator version mismatch: expected '{EXPECTED_VERILATOR_VERSION}', "
            f"got '{ver}'"
        )

    # ── (c) Run Discover on two roots ──────────────────────────────────
    fixture_bytes = fixture_path.read_bytes()
    report_paths: list[Path] = []
    for name in ("root_a", "root_b"):
        repo = tmp_path / name / "repo"
        repo.mkdir(parents=True)
        (repo / "CpuCore.sv").write_bytes(fixture_bytes)

        output = tmp_path / name / "out"
        output.mkdir(parents=True)
        generate_processor_config(
            "https://example.invalid/demo.git",
            str(output),
            local_repo=str(repo),
            top_module_override="CpuCore",
            max_candidates=2,
        )
        report_paths.append(output / "discovery" / "demo" / "report.json")

    reports = [json.loads(rp.read_text()) for rp in report_paths]

    # ── (d) Stable fields across both roots ────────────────────────────

    # No canonical config file should have been produced (failure)
    for name in ("root_a", "root_b"):
        out = tmp_path / name / "out"
        assert not (out / "demo.json").exists(), (
            "Canonical config must not exist for a failed candidate"
        )

    for report in reports:
        assert report["report_schema_version"] == "1.0"
        assert report["repo_name"] == "demo"

    candidates = [r["candidates"][0] for r in reports]

    # Both must be failures
    for c in candidates:
        assert c["status"] == "failure"

    # Ordered file list
    for c in candidates:
        assert c["files"] == ["CpuCore.sv"]

    # compile_command
    for c in candidates:
        assert c["compile_command"][:2] == ["verilator", "--lint-only"]

    # Stable candidate_id across roots
    assert candidates[0]["candidate_id"] == candidates[1]["candidate_id"]
    assert len(candidates[0]["candidate_id"]) == 64

    # volatile repo_root differs
    assert candidates[0]["repo_root"] != candidates[1]["repo_root"]

    # ── Invocation ordering and stability ──────────────────────────────
    inv_a = candidates[0].get("invocations", [])
    inv_b = candidates[1].get("invocations", [])
    assert len(inv_a) == len(inv_b) >= 1

    # Ordered invocation_index
    assert [i["invocation_index"] for i in inv_a] == list(
        range(1, len(inv_a) + 1)
    )
    assert [i["invocation_index"] for i in inv_b] == list(
        range(1, len(inv_b) + 1)
    )

    # invocation_index values match across roots
    for i, (ia, ib) in enumerate(zip(inv_a, inv_b), start=1):
        assert ia["invocation_index"] == ib["invocation_index"] == i

    # invocation_id stable across roots
    for ia, ib in zip(inv_a, inv_b):
        assert ia["invocation_id"] == ib["invocation_id"]
        assert ia["replay_argv"] == ib["replay_argv"]
        assert ia["input_files"] == ib["input_files"] == ["CpuCore.sv"]
        assert ia["source_files"] == ib["source_files"] == ["CpuCore.sv"]
        assert ia["outcome"] == ib["outcome"] == "failure"

    # ── Raw log evidence ───────────────────────────────────────────────
    for c in candidates:
        log_text = Path(c["log_file"]).read_text().lower()
        assert "error" in log_text
        assert len(c.get("errors", [])) > 0

    # ── (e) On-disk replay from the fresh second root ──────────────────
    # Pick the first (lint-only) invocation from the second root.
    second_inv = inv_b[0]
    replay_argv = second_inv["replay_argv"]

    repo_b = tmp_path / "root_b" / "repo"
    result = subprocess.run(
        replay_argv,
        cwd=str(repo_b),
        capture_output=True,
        text=True,
        timeout=60,
    )

    # Replay must also fail (same missing-module issue)
    assert result.returncode != 0, (
        f"Replay argv should fail but exited {result.returncode}: "
        f"{' '.join(replay_argv)}"
    )
    stderr_lower = result.stderr.lower()
    assert "error" in stderr_lower

    # Evidence: missing-module diagnostic should appear
    assert "missing_module" in stderr_lower or "child" in stderr_lower
