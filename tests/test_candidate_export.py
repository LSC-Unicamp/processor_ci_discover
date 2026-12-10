import json
import subprocess
import sys
from pathlib import Path

from processor_discover.core.api import CandidateResult
from processor_discover.reporting.candidate_export import candidate_identity, export_candidates, select_candidates, select_validated_candidate


def candidate(top, role, status, files):
    return CandidateResult(
        top_module=top, top_file=f"{top}.sv", roles=[role], status=status,
        files=files, include_dirs=[], extra_flags=[], parameters={},
    )


def test_three_role_export_preserves_full_attempt_history_separately(tmp_path):
    attempts = [
        candidate("Requested", "requested", "failure", ["requested.sv"]),
        candidate("First", "first_heuristic", "failure", ["first.sv"]),
        candidate("Second", "fallback", "failure", ["second.sv"]),
        candidate("Third", "fallback", "compilation_success", ["third.sv"]),
    ]
    files = export_candidates(str(tmp_path), "demo", "https://example.invalid/demo", "1800-2023", attempts)
    assert len(attempts) == 4
    assert len(files) == 3
    assert [json.loads(open(path, encoding="utf-8").read())["top_module"] for path in files] == [
        "Requested", "First", "Third",
    ]
    archive = sorted((tmp_path / "discovery/demo/attempts").glob("*.json"))
    assert len(archive) == len(attempts)
    assert [json.loads(path.read_text())["discovery"]["candidate_id"] for path in archive] == [
        attempt.candidate_id for attempt in attempts
    ]
    assert json.loads(archive[2].read_text())["discovery"]["candidate_status"] == "failure"


def test_failed_reference_top_after_other_failure_is_preserved(tmp_path):
    attempts = [
        candidate("wrapper", "first_heuristic", "failure", ["wrapper.sv"]),
        candidate("other", "fallback", "compilation_success", ["other.sv"]),
        candidate("cpu", "fallback", "failure", ["cpu.sv"]),
    ]
    export_candidates(str(tmp_path), "demo", "url", "1800-2023", attempts)
    assert not list((tmp_path / "discovery/demo/candidates").glob("*cpu*.json"))
    archive = list((tmp_path / "discovery/demo/attempts").glob("*cpu*.json"))
    assert len(archive) == 1
    saved = json.loads(archive[0].read_text())
    assert saved["top_module"] == "cpu"
    assert saved["discovery"]["candidate_id"] == attempts[2].candidate_id
    assert saved["discovery"]["validation_gate"]["passed"] is False


def test_identity_includes_build_context_and_shared_roles_export_once(tmp_path):
    requested = candidate("CpuCore", "requested", "compilation_success", ["core.sv"])
    requested.roles.append("first_heuristic")
    assert len(select_candidates([requested])) == 1
    other_context = candidate("CpuCore", "first_heuristic", "failure", ["core.sv", "params.sv"])
    assert candidate_identity(requested) != candidate_identity(other_context)
    files = export_candidates(str(tmp_path), "demo", "url", "1800-2023", [requested])
    assert len(files) == 1


def test_distinct_validated_build_contexts_do_not_overwrite(tmp_path):
    requested = candidate("CpuCore", "requested", "compilation_success", ["core.sv"])
    requested.build_context = {"target": "a"}
    heuristic = candidate("CpuCore", "first_heuristic", "compilation_success", ["core.sv"])
    heuristic.build_context = {"target": "b"}
    files = export_candidates(str(tmp_path), "demo", "url", "1800-2023", [requested, heuristic])
    assert len(files) == len(set(files)) == 2
    assert all(__import__("pathlib").Path(path).is_file() for path in files)


def test_requested_failure_then_second_heuristic_success_keeps_attempts(tmp_path):
    attempts = [
        candidate("Requested", "requested", "failure", ["requested.sv"]),
        candidate("First", "first_heuristic", "failure", ["first.sv"]),
        candidate("Second", "fallback", "compilation_success", ["second.sv"]),
    ]
    for rank, item in enumerate(attempts):
        item.heuristic_rank = rank
    selected = select_validated_candidate(attempts)
    assert selected.candidate_id == attempts[2].candidate_id
    paths = export_candidates(str(tmp_path), "demo", "url", "1800-2023", attempts)
    assert [json.loads(open(path, encoding="utf-8").read())["top_module"] for path in paths] == [
        "Requested", "First", "Second",
    ]
    assert [item.status for item in attempts] == ["failure", "failure", "compilation_success"]


def test_rank_and_identity_stable_with_reversed_attempt_order_and_duplicate_role(tmp_path):
    timeout = candidate("First", "first_heuristic", "inconclusive", ["first.sv"])
    timeout.heuristic_rank = 1
    winner = candidate("Second", "fallback", "compilation_success", ["pkg.sv", "second.sv"])
    winner.heuristic_rank = 2
    duplicate = candidate("Second", "requested", "failure", ["pkg.sv", "second.sv"])
    duplicate.heuristic_rank = 0
    attempts = [timeout, winner, duplicate]
    assert select_validated_candidate(attempts).candidate_id == winner.candidate_id
    # The same identity has one exported artifact with both roles and successful evidence.
    selected = select_candidates(attempts)
    assert len(selected) == 2
    assert selected[0].status == "compilation_success"
    assert set(selected[0].roles) == {"fallback", "requested"}
    assert [c.candidate_id for c in select_candidates(list(reversed(attempts)))] == [
        c.candidate_id for c in selected
    ]


def test_assembled_fallback_is_stable_when_filesystem_creation_is_reversed(tmp_path):
    sources = {
        "Requested.v": "module Requested(); missing u(); endmodule\n",
        "CpuBad.v": "module CpuBad(); missing u(); endmodule\n",
        "CpuGood.v": "module CpuGood(); endmodule\n",
    }
    results = []
    for index, names in enumerate((list(sources), list(reversed(sources)))):
        repo = tmp_path / f"repo{index}"
        output = tmp_path / f"out{index}"
        repo.mkdir()
        for name in names:
            (repo / name).write_text(sources[name])
        process = subprocess.run([
            sys.executable, "-m", "processor_discover.cli", "-u", "https://example.invalid/tiny.git",
            "-l", str(repo), "-p", str(output), "--core-name", "tiny", "--output-mode", "json",
            "-t", "Requested", "--max-candidates", "3",
        ], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
        assert process.returncode == 0, process.stderr
        result = json.loads(process.stdout)
        report = json.loads((output / "discovery/tiny/report.json").read_text())
        canonical = json.loads((output / "tiny.json").read_text())
        assert [(c["top_module"], c["status"]) for c in report["candidates"]] == [
            ("Requested", "failure"), ("CpuBad", "failure"), ("CpuGood", "compilation_success"),
        ]
        assert report["successful_candidate"]["top_module"] == "CpuGood"
        assert canonical["schema_version"] == "1.1.0"
        results.append((result["selected_candidate_id"], Path(result["canonical_config_path"]).name,
                        canonical["source_sets"]["files"]))
    assert results[0] == results[1]
