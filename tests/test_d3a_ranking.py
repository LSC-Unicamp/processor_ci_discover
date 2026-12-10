"""Focused evidence checks for Discover D3-A."""
import json
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO

from processor_discover.core.api import CandidateResult, DiscoveryReport
from processor_discover.sources.top_selection import rank_top_candidates


def test_equal_score_paths_and_repeatable_ranking():
    graph = {"cpu_alpha": [], "cpu_beta": []}
    inverse = {name: [] for name in graph}
    declarations = [("cpu_beta", "z/cpu_beta.sv"), ("cpu_alpha", "a/cpu_alpha.sv")]

    def run(items, mapping):
        records = []
        names, _ = rank_top_candidates(mapping, inverse, modules=items, ranking_records=records)
        return names, records

    first_names, first = run(declarations, graph)
    second_names, second = run(list(reversed(declarations)), dict(reversed(list(graph.items()))))
    assert first_names == second_names == ["cpu_alpha", "cpu_beta"]
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert all(sum(r["score_components"].values()) == r["score"] for r in first)
    assert all(r["reasons"] for r in first)


def test_report_ranking_does_not_change_attempt_outcome():
    attempted = CandidateResult(top_module="cpu_alpha", top_file="a/cpu_alpha.sv",
                                roles=["requested", "first_heuristic"], heuristic_rank=1,
                                status="failure")
    report = DiscoveryReport(candidates=[attempted], ranking=[{
        "candidate_id": attempted.candidate_id, "top_module": attempted.top_module,
        "top_file": attempted.top_file, "build_context": attempted.build_context,
        "score": 2100, "score_components": {"connectivity": 0, "name": 2100},
        "reasons": ["name"], "original_rank": 1,
    }])
    serialized = report.to_dict()
    assert serialized["ranking"][0]["candidate_id"] == serialized["candidates"][0]["candidate_id"]
    assert serialized["candidates"][0]["status"] == "failure"
    assert serialized["candidates"][0]["roles"] == ["requested", "first_heuristic"]


def test_report_wiring_merges_roles_and_keeps_attempt_identity(tmp_path):
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import _save_report_with_context

    attempted = CandidateResult(top_module="cpu_alpha", top_file="a/cpu_alpha.sv",
                                files=["a/cpu_alpha.sv"], roles=["requested", "first_heuristic"],
                                heuristic_rank=1, status="failure", repo_root=str(tmp_path))
    context = RunContext(repo_root=tmp_path, top_module_override="cpu_alpha")
    context.cache["heuristic_first_top"] = "cpu_alpha"
    context.cache["ranking"] = [{"top_module": "cpu_alpha", "top_file": "a/cpu_alpha.sv",
                                  "score": 2100, "score_components": {"name": 2100},
                                  "reasons": ["name"], "original_rank": 1,
                                  "declaration_order": 0, "eligible": True}]
    report = DiscoveryReport(candidates=[attempted], repo_root=str(tmp_path))
    _save_report_with_context(report, str(tmp_path), "demo", context)
    ranking = context.report_data["ranking"]
    assert ranking[0]["candidate_id"] == attempted.candidate_id
    assert ranking[0]["roles"] == ["requested", "first_heuristic"]
    assert context.report_data["candidates"][0]["status"] == "failure"
    assert json.loads(Path(context.report_path).read_text())["ranking"] == ranking


def test_real_report_ranking_is_portable_and_matches_attempts(tmp_path):
    from processor_discover.core.api import RunContext
    from processor_discover.core.config_generator import generate_processor_config

    reports = []
    for checkout in ("one", "two"):
        repo = tmp_path / checkout / "repo"
        repo.mkdir(parents=True)
        (repo / "Cpu.sv").write_text(
            "module CpuAlpha(); endmodule\nmodule CpuBeta(); endmodule\n"
        )
        output = tmp_path / checkout / "out"
        with redirect_stdout(StringIO()):
            generate_processor_config(
                "https://example.invalid/demo.git", str(output),
                local_repo=str(repo), core_name="demo", context=RunContext(repo_root=repo),
            )
        reports.append(json.loads((output / "discovery/demo/report.json").read_text()))

    assert reports[0]["ranking"] == reports[1]["ranking"]
    for report in reports:
        attempted = {(c["top_module"], c["top_file"]): c["candidate_id"]
                     for c in report["candidates"]}
        assert [r["top_file"] for r in report["ranking"]] == ["Cpu.sv", "Cpu.sv"]
        assert all(r["candidate_id"] == attempted[(r["top_module"], r["top_file"])]
                   for r in report["ranking"])
