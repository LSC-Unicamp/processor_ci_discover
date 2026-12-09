"""Focused checks for the release HDL evaluation harness."""

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/evaluate_rvbench_hdl.py"
spec = importlib.util.spec_from_file_location("evaluate_rvbench_hdl", SCRIPT)
assert spec and spec.loader
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True,
                          text=True, capture_output=True).stdout.strip()


def test_pristine_copy_excludes_dirty_and_untracked_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init")
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "config", "user.name", "Test")
    (source / "core.sv").write_text("module original; endmodule\n")
    git(source, "add", "core.sv")
    git(source, "commit", "-m", "initial")
    revision = git(source, "rev-parse", "HEAD")
    (source / "core.sv").write_text("module modified; endmodule\n")
    (source / "extra.sv").write_text("module extra; endmodule\n")
    staged = tmp_path / "staged"
    evaluation.export_git(source, revision, staged)
    assert (staged / "core.sv").read_text() == "module original; endmodule\n"
    assert not (staged / "extra.sv").exists()
    assert evaluation.git_revision(staged) == revision
    assert git(staged, "status", "--porcelain") == ""


def test_native_metadata_selects_verilog_and_systemverilog(tmp_path):
    bench = tmp_path / "bench"
    (bench / "config/cores").mkdir(parents=True)
    (bench / "cores").mkdir()
    keys = [f"core{i}" for i in range(202)]
    (bench / "config/release-selection-v1.3.json").write_text(json.dumps({"config_keys": keys}))
    for i, key in enumerate(keys):
        source = bench / "cores" / key
        source.mkdir()
        git(source, "init")
        git(source, "config", "user.email", "test@example.invalid")
        git(source, "config", "user.name", "Test")
        (source / "README").write_text(key)
        git(source, "add", ".")
        git(source, "commit", "-m", "initial")
        suffix = ".sv" if i == 0 else ".v" if i == 1 else ".vhd"
        (bench / "config/cores" / f"{key}.json").write_text(json.dumps({
            "folder": key, "repository": "https://example.invalid/core",
            "top_module": key, "files": [f"rtl/core{suffix}"]}))
    rows = evaluation.cohort(bench)
    assert [r["key"] for r in rows] == keys[:2]
    assert rows[0]["repository"] == (bench / "cores" / keys[0]).as_uri()
    assert rows[0]["reference_repository"] == "https://example.invalid/core"
    with pytest.raises(ValueError, match="lack declared"):
        evaluation.cohort(bench, {keys[2]})


@pytest.mark.parametrize("authored,recipe", [
    (["src/Core.scala"], "sbt run"),
    (["src/Core.bsv"], "bsc -u Core.bsv"),
    (["minerva/core.py"], "python cli.py generate"),
    ([], "mill -i core.runMain"),
    ([], "amaranth generate"),
])
def test_generated_verilog_is_excluded(authored, recipe):
    assert not evaluation.native_hdl({"files": ["generated/core.v"],
                                      "source_files": authored, "pre_script": recipe})
    assert evaluation.native_hdl({"files": ["rtl/core.sv"],
                                  "source_files": ["rtl/pkg.sv"], "pre_script": "bender checkout"})


def test_real_release_has_exact_native_hdl_cohort():
    bench = Path("/home/gabcro/Code/Processor_CI/RV-Bench")
    if not bench.is_dir():
        pytest.skip("RV-Bench checkout unavailable")
    rows = evaluation.cohort(bench)
    names = {row["key"] for row in rows}
    assert len(rows) == 150
    assert {"picorv32", "ibex", "serv"} <= names
    assert not {"VexRiscv", "rocket-chip", "minerva", "flute_minimal"} & names


def test_neutral_v11_comparison_is_partial_even_with_matching_top_and_sources():
    row = {"native_top": "cpu", "native_files": ["rtl/cpu.sv"], "native_params": {},
           "native_flags": [], "native_include_dirs": ["rtl"], "generated_files": [],
           "preparation_required": False}
    config = {"elaboration": {"top": "cpu"}, "source_sets": {"files": ["rtl/cpu.sv"],
              "include_dirs": ["rtl"]}, "design": {"selected_values": {}},
              "tool_options": {"simulation": {"flags": {}}}}
    result = {"selected_candidate_id": "candidate-1", "validation_level": "lint"}
    report = {"candidates": [{"candidate_id": "candidate-1", "top_module": "cpu",
                              "invocations": [{"argv": ["verilator"], "exit_code": 0}]}]}
    match = evaluation.compare(row, result, config, report, "validated")
    assert match["assessment"] == "partial"
    assert match["top_match"] is True
    assert match["ordered_source_match"] is True
    assert match["candidate_id"] == "candidate-1"
    assert match["validation_level"] == "lint"
    assert match["equivalence_proven"] is False
    assert match["strict_reference_match"] is True
    match["canonical_config_preserved"] = True
    assert evaluation.decide_evaluation({"native_top": "cpu", "runs": {
        "autonomous": {"outcome": "validated", "assessment": match}}})[0] == "matching_top_validated"


def test_ibex_simulation_files_are_reference_and_base_is_reported_separately():
    base = [f"rtl/base{i}.sv" for i in range(58)]
    sim = [f"rtl/sim{i}.sv" for i in range(8)]
    row = {"native_top": "ibex_top", "native_files": base, "native_sim_files": sim,
           "native_include_dirs": [], "native_flags": [], "native_params": None}
    report = {"candidates": [{"candidate_id": "c1", "top_module": "ibex_top",
               "invocations": [{"outcome": "success", "argv": ["verilator", *sim],
                                "source_files": sim, "include_dirs": []}]}]}
    result = {"selected_candidate_id": "c1", "validation_level": "lint"}
    config = {"elaboration": {"top": "ibex_top"}, "source_sets": {"files": base}}
    match = evaluation.compare(row, result, config, report, "validated")
    assert match["reference_source_kind"] == "simulation"
    assert match["native_file_count"] == match["native_sim_file_count"] == 8
    assert match["native_base_file_count"] == 58
    assert match["ordered_source_match"] is True
    assert match["ordered_base_source_match"] is False
    assert match["source_overlap_count"] == 8
    assert match["selected_validation_source_origin"] == "selected_validation_invocation"


def test_nerv_language_revision_mismatch_and_known_alias():
    row = {"native_top": "nerv", "native_files": ["nerv.sv"],
           "native_language_version": "1800-2017", "native_include_dirs": [],
           "native_flags": [], "native_params": None}
    result = {"selected_candidate_id": "c1", "validation_level": "lint"}
    config = {"elaboration": {"top": "nerv"}, "source_sets": {"files": ["nerv.sv"]}}
    def report(language):
        return {"candidates": [{"candidate_id": "c1", "top_module": "nerv",
                 "invocations": [{"outcome": "success", "argv": ["verilator", "--language", language],
                                  "source_files": ["nerv.sv"], "include_dirs": []}]}]}
    mismatch = evaluation.compare(row, result, config, report("1800-2023"), "validated")
    assert mismatch["language_match"] is False
    assert mismatch["strict_reference_match"] is False
    row["native_language_version"] = "2005"
    alias = evaluation.compare(row, result, config, report("1364-2005"), "validated")
    assert alias["language_match"] is True


def test_extra_includes_order_flags_and_defines_are_explicit():
    row = {"native_top": "cpu", "native_files": ["cpu.sv"],
           "native_include_dirs": ["inc_a", "inc_b"], "native_defines": ["SYNTH_ONLY"],
           "native_flags": ["-Wno-PROCASSWIRE", "-DMODE=1"],
           "native_simulation_flags": ["-DSIM_ONLY"], "native_params": None}
    report = {"candidates": [{"candidate_id": "c1", "top_module": "cpu",
               "invocations": [{"outcome": "success", "source_files": ["cpu.sv"],
                                "include_dirs": ["inc_b", "inc_a", "inc_extra"],
                                "argv": ["verilator", "-DMODE=10", "-DEXTRA", "-Wno-fatal"]}]}]}
    match = evaluation.compare(row, {"selected_candidate_id": "c1", "validation_level": "lint"},
                               {"elaboration": {"top": "cpu"}}, report, "validated")
    assert match["missing_include_dirs"] == []
    assert match["extra_include_dirs"] == ["inc_extra"]
    assert match["include_required_order_match"] is False
    assert match["include_match"] is False
    assert match["missing_required_flags"] == ["-Wno-PROCASSWIRE", "-DMODE=1"]
    assert match["missing_required_defines"] == ["MODE=1"]
    assert match["extra_defines"] == ["MODE=10", "EXTRA"]
    assert match["uncompared_synthesis_defines"] == ["SYNTH_ONLY"]
    assert match["uncompared_wrapper_flags"] == ["-DSIM_ONLY"]
    assert match["comparison_stage"] == "rtl_validation"
    assert match["strict_reference_match"] is False


def test_stage_only_inputs_are_not_rtl_lint_mismatches():
    row = {"native_top": "cpu", "native_files": ["cpu.sv"],
           "native_include_dirs": [], "native_defines": ["SYNTH=1"],
           "native_flags": [], "native_simulation_flags": ["-DSIM=1"],
           "native_params": {}}
    result = {"selected_candidate_id": "c1", "validation_level": "lint"}
    report = {"candidates": [{"candidate_id": "c1", "top_module": "cpu",
               "invocations": [{"outcome": "success", "source_files": ["cpu.sv"],
                                "include_dirs": [], "argv": ["verilator", "cpu.sv"]}]}]}
    config = {"elaboration": {"top": "cpu"}, "source_sets": {"files": ["cpu.sv"]}}
    match = evaluation.compare(row, result, config, report, "validated")
    assert match["parameter_match"] is True  # {} and omitted mean no selection
    assert match["required_flags_present"] is True
    assert match["required_defines_present"] is True
    assert match["strict_reference_match"] is True
    assert match["uncompared_synthesis_defines"] == ["SYNTH=1"]
    assert match["uncompared_wrapper_flags"] == ["-DSIM=1"]


def test_comparison_metrics_keep_unknown_evidence_visible():
    cases = {"one": {"runs": {"autonomous": {"assessment": {
        "ordered_source_match": True, "language_match": False}}}},
             "two": {"runs": {"autonomous": {"assessment": {
        "ordered_source_match": None}}}}}
    metrics = evaluation.comparison_metrics(cases)
    assert metrics["ordered_source_match"] == {"true": 1, "false": 0, "unknown": 1}
    assert metrics["language_match"] == {"true": 0, "false": 1, "unknown": 1}


def test_valid_alternative_and_guided_are_separate_outcomes():
    alternative = {"assessment": "partial", "strict_reference_match": False,
                   "discovered_top": "wrapper", "native_top_candidate_statuses": [
                       {"top": "cpu", "status": "compilation_success"}],
                   "reference_candidate_artifacts": [
                       {"top": "cpu", "status": "compilation_success",
                        "saved_config": "/tmp/saved-cpu.json"}]}
    record = {"native_top": "cpu", "runs": {"autonomous": {
        "outcome": "validated", "assessment": alternative}}}
    assert evaluation.decide_evaluation(record)[0] == "matching_top_alternative_validated"
    record["runs"]["autonomous"] = {"outcome": "no_success", "assessment": {"assessment": "no_success"}}
    record["runs"]["guided"] = {"outcome": "validated", "assessment": {"top_match": True}}
    assert evaluation.decide_evaluation(record)[0] == "guided_matching_top"


def test_all_candidates_and_native_top_alternative_are_recorded():
    row = {"native_top": "cpu", "native_files": ["rtl/cpu.sv"], "native_params": None,
           "native_defines": None, "generated_files": []}
    report = {"candidates": [
        {"candidate_id": "other", "top_module": "wrapper", "status": "compilation_success", "validation_level": "lint"},
        {"candidate_id": "native", "top_module": "cpu", "status": "compilation_success", "validation_level": "lint"}]}
    evidence = evaluation.compare(row, {"selected_candidate_id": "other"},
                                  {"elaboration": {"top": "wrapper"}}, report, "validated")
    assert len(evidence["all_candidates"]) == 2
    assert evidence["native_top_candidate_statuses"][0]["candidate_id"] == "native"


def test_missing_frontend_and_generated_reference_classification():
    row = {"native_top": "cpu", "native_files": ["generated/cpu.v"],
           "generated_files": ["generated/cpu.v"], "preparation_required": True}
    report = {"preparation_invocations": [{"command": "fusesoc", "outcome": "unavailable",
              "reason": "FuseSoC executable unavailable"}]}
    assert evaluation.compare(row, {}, None, report, "blocked")["assessment"] == "environment_limitation"
    assert evaluation.compare(row, {}, None, {}, "blocked")["assessment"] == "preparation_dependent"


def test_unrelated_validated_module_does_not_hide_missing_generated_reference():
    record = {"native_top": "cpu", "generated_files": ["generated/cpu.sv"],
              "runs": {"autonomous": {"outcome": "validated", "assessment": {
                  "assessment": "partial", "discovered_top": "clock_gate",
                  "reference_candidate_artifacts": [{"top": "cpu", "status": "failure",
                                                     "saved_config": None}]}}}}
    assert evaluation.decide_evaluation(record)[0] == "matching_top_failure_unpreserved"


def test_failed_reference_top_is_sufficient_only_when_its_config_is_saved():
    record = {"native_top": "cpu", "runs": {"autonomous": {"outcome": "validated",
              "assessment": {"top_match": False, "reference_candidate_artifacts": [
                  {"top": "cpu", "status": "failure", "saved_config": "/tmp/cpu.json"}]}}}}
    assert evaluation.decide_evaluation(record)[0] == "matching_top_failure_preserved"
    record["runs"]["autonomous"]["assessment"]["reference_candidate_artifacts"][0]["saved_config"] = None
    assert evaluation.decide_evaluation(record)[0] == "matching_top_failure_unpreserved"


def test_reference_artifact_requires_matching_id_top_status_and_file(tmp_path):
    run_dir = tmp_path / "case/autonomous"
    folder = run_dir / "config/discovery/demo/attempts"
    folder.mkdir(parents=True)
    (folder / "cpu.json").write_text(json.dumps({"top_module": "cpu", "discovery": {
        "candidate_id": "ref-1", "candidate_status": "failure", "top_file": "rtl/cpu.sv"}}))
    report = {"candidates": [
        {"candidate_id": "ref-1", "top_module": "cpu", "status": "failure", "top_file": "rtl/cpu.sv"},
        {"candidate_id": "ref-2", "top_module": "cpu", "status": "failure", "top_file": "rtl/other.sv"},
        {"candidate_id": "other", "top_module": "wrapper", "status": "compilation_success"}]}
    evidence = evaluation.reference_candidate_artifacts(run_dir, "demo", "cpu", report)
    assert evidence[0]["saved_config"] == str(folder / "cpu.json")
    assert evidence[1]["saved_config"] is None
    report["candidates"][0]["status"] = "compilation_success"
    assert evaluation.reference_candidate_artifacts(run_dir, "demo", "cpu", report)[0]["saved_config"] is None


def test_generated_alternative_without_saved_id_requires_exact_closure_and_job(tmp_path):
    run_dir = tmp_path / "case/autonomous"
    folder = run_dir / "config/discovery/demo/candidates"
    folder.mkdir(parents=True)
    saved = folder / "demo_Core_success.json"
    saved.write_text(json.dumps({"top_module": "Core", "sim_files": ["Core.sv"],
                                 "discovery": {"candidate_status": "compilation_success",
                                               "validation_gate": {"command": ["verilator", "--top-module", "Core", "Core.sv"]}}}))
    candidate = {"candidate_id": "report-only-id", "top_module": "Core",
                 "status": "compilation_success", "files": ["Core.sv"],
                 "compile_command": ["verilator", "--top-module", "Core", "Core.sv"]}
    assert evaluation.reference_candidate_artifacts(run_dir, "demo", "Core", {"candidates": [candidate]})[0]["saved_config"] == str(saved)
    candidate["compile_command"][-1] = "Other.sv"
    assert evaluation.reference_candidate_artifacts(run_dir, "demo", "Core", {"candidates": [candidate]})[0]["saved_config"] is None


def test_successful_run_preserves_neutral_config_and_removes_temporary_clone(tmp_path):
    source = tmp_path / "cpu_repo"
    source.mkdir()
    git(source, "init")
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "config", "user.name", "Test")
    (source / "cpu.sv").write_text("module cpu; endmodule\n")
    git(source, "add", ".")
    git(source, "commit", "-m", "initial")
    discover = tmp_path / "discover"
    package = discover / "processor_discover"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text('''
import json
from pathlib import Path
import sys
args = sys.argv
root = Path(args[args.index("--config-path") + 1])
root.mkdir(parents=True)
config = root / "cpu.json"
config.write_text(json.dumps({"kind": "core-config", "schema_version": "1.1.0",
    "elaboration": {"top": "cpu"}, "source_sets": {"files": ["cpu.sv"], "include_dirs": []}}))
report = root / "report.json"
report.write_text(json.dumps({"preparation_invocations": [],
    "candidates": [{"candidate_id": "c1", "top_module": "cpu",
        "invocations": [{"argv": ["verilator"], "exit_code": 0}]}]}))
print(json.dumps({"status": "validated", "validation_level": "lint",
    "selected_candidate_id": "c1", "canonical_config_path": str(config),
    "report_path": str(report)}))
''')
    row = {"key": "cpu", "source": str(source), "revision": git(source, "rev-parse", "HEAD"),
           "source_tree_digest": git(source, "rev-parse", "HEAD^{tree}"),
           "native_config_sha256": "test", "repository": "https://example.invalid/cpu",
           "native_top": "cpu", "native_files": ["cpu.sv"], "native_params": None,
           "native_flags": [], "native_include_dirs": [], "generated_files": [],
           "preparation_required": False}
    output = tmp_path / "result"
    record = evaluation.run_one(row, output, discover, 10, 1, False)
    run = record["runs"]["autonomous"]
    assert run["outcome"] == "validated"
    assert run["assessment"]["assessment"] == "partial"
    assert record["evaluation_outcome"] == "matching_top_validated"
    assert record["not_proven"]
    assert run["assessment"]["top_match"] is True
    assert (output / "cases/cpu/autonomous/discovery-report.json").is_file()
    assert (output / "cases/cpu/autonomous/config/cpu.json").is_file()
    assert not (output / "cases/cpu/autonomous/scratch").exists()


@pytest.mark.parametrize("code,timed,result,expected", [
    (0, False, {"status": "validated"}, "validated"),
    (11, False, {"status": "no_success"}, "no_success"),
    (12, False, {"status": "blocked"}, "blocked"),
    (None, True, None, "timeout"),
    (1, False, None, "runner_failure"),
])
def test_outcome_classification(code, timed, result, expected):
    assert evaluation.classify(code, timed, result) == expected
