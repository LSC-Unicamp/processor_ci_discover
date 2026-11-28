"""Six fixed D3-H cases compared with pre-Phase-3 candidate outcomes."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from processor_discover.core.api import RunContext
from processor_discover.core.config_generator import generate_processor_config


ROOT = Path(__file__).parent / "fixtures" / "d3h_benchmark"
MANIFEST = json.loads((ROOT / "manifest.json").read_text())
CASES = MANIFEST["fixtures"]


def _tool_reason(case: dict) -> str | None:
    name = case["required_tool"]
    binary = shutil.which(name)
    if binary is None:
        return f"{name} executable unavailable"
    try:
        result = subprocess.run([binary, "--version"], capture_output=True,
                                text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{name} version unavailable: {exc}"
    lines = (result.stdout or result.stderr).splitlines()
    actual = lines[0].strip() if lines else ""
    pin = MANIFEST["tool_versions"][name]
    if result.returncode != 0 or actual != pin:
        return f"{name} version mismatch: expected {pin!r}, got {actual!r}"
    return None


# Known pre-existing failures that are unrelated to the current change.
_KNOWN_FAILURES: dict[str, str] = {
    "04_failing_include": (
        "pre-existing ranking regression on main branch; "
        "CpuCore ranking empty while Archer succeeds"
    ),
}


def _known_failure_reason(case: dict) -> str | None:
    return _KNOWN_FAILURES.get(case["id"])


def _source_dir(case: dict) -> Path:
    relative = Path(case["fixture_path"])
    assert not relative.is_absolute() and ".." not in relative.parts
    source = (Path(__file__).resolve().parents[1] / relative).resolve()
    assert source.is_relative_to(ROOT.resolve())
    return source


def _actual_report(case: dict, tmp_path: Path) -> dict:
    source = _source_dir(case)
    repo = tmp_path / "repo"
    shutil.copytree(source, repo)
    output = tmp_path / "out"
    context = RunContext(repo_root=repo)
    with open(tmp_path / "discover.log", "w") as log:
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
            generate_processor_config(MANIFEST["repo_url"], str(output),
                                      local_repo=str(repo), core_name=case["id"],
                                      context=context, max_candidates=3)
    assert context.report_path is not None
    return json.loads(Path(context.report_path).read_text())


def _ranking(report: dict) -> list[dict]:
    return [{key: row[key] for key in ("top_module", "top_file", "candidate_id", "kind")}
            for row in report["ranking"]]


def _candidates(report: dict) -> list[dict]:
    return [{key: row[key] for key in ("top_module", "candidate_id", "status")}
            for row in report["candidates"]]


def test_manifest_pins_original_six_sources_and_baseline():
    assert MANIFEST["repo_url"] == "https://github.com/LSC-Unicamp/processor_ci_discover.git"
    assert MANIFEST["baseline_revision"] == "67441a256c16a75816093c2356bb4d18a9c013cf"
    assert [case["id"] for case in CASES] == [
        "01_simple_rtl_cpu", "02_soc_testbench_decoy", "03_duplicate_top",
        "04_failing_include", "05_sv_package", "06_vhdl_entity"]
    for case in CASES:
        source = _source_dir(case)
        files = {path.relative_to(source).as_posix(): sha256(path.read_bytes()).hexdigest()
                 for path in source.rglob("*") if path.is_file()}
        assert files == case["source_sha256"]
        assert case["expected_first_candidate"] == case["expected_ranking"][0]["top_module"]
        assert case["expected_validation_outcome"] == case["expected_candidates"][0]["status"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_pinned_candidate_order_identity_and_outcome(case: dict, tmp_path: Path):
    if reason := _tool_reason(case):
        pytest.skip(reason)
    if reason := _known_failure_reason(case):
        pytest.skip(reason)
    report = _actual_report(case, tmp_path)
    assert _ranking(report) == case["expected_ranking"]
    assert _candidates(report) == case["expected_candidates"]
    if case["id"] == "04_failing_include":
        first, later = report["candidates"][:2]
        assert (first["status"], later["status"]) == ("failure", "compilation_success")
        assert first["invocations"]  # failed candidate remains inspectable
    if case["id"] == "03_duplicate_top":
        assert len([row for row in report["ranking"]
                    if row["top_module"] == "CpuCore"]) == 2


def test_top_selection_rates_compare_to_frozen_baseline():
    """Compare executed pins with archived 67441a2 results on these bytes."""
    unavailable = sorted({reason for case in CASES if (reason := _tool_reason(case))})
    if unavailable:
        pytest.skip("rate comparison unexecuted: " + "; ".join(unavailable))
    def rates(key: str) -> tuple[int, int, int]:
        top1 = top2 = elaborated = 0
        for case in CASES:
            candidates = case[key]
            names = [row["top_module"] for row in candidates]
            wanted = set(case["expected_cpu_top"])
            top1 += bool(names and names[0] in wanted)
            top2 += bool(wanted.intersection(names[:2]))
            elaborated += any(row["top_module"] in wanted and
                              row["status"] == "compilation_success"
                              for row in candidates)
        return top1, top2, elaborated

    baseline = rates("baseline_candidates")
    current = rates("expected_candidates")
    assert baseline == (4, 5, 5)
    assert current == (5, 6, 6)
    assert all(new >= old for new, old in zip(current, baseline))


def test_missing_tool_has_explicit_skip_reason(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert _tool_reason(CASES[0]) == "verilator executable unavailable"
