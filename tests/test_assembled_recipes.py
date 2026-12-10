"""Report binding for the bounded generator route."""

import json

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult, DiscoveryReport, RunContext
from processor_discover.core.config_generator import _assembled_generator_recipes, _record_recipe_proposals
from processor_discover.reporting.output import create_output_json, save_discovery_report


def _report(argv, outcome="success", isolation="bubblewrap"):
    invocation = CandidateInvocationRecord(
        command=argv[0], argv=argv, input_files=["src/Top.scala"],
        outcome=outcome, isolation_mode=isolation, raw_log="[info] welcome to sbt 1.6.0 (Java 17.0.21.1)",
    )
    candidate = CandidateResult(top_module="Top", files=["Top.v"], invocations=[invocation])
    return DiscoveryReport(
        repo_name="tiny", candidates=[candidate],
        provenance={"tool_versions": {argv[0]: "sbt 1.6.0"}},
        generated_lineage={
            "authored_sources": [{"path": "src/Top.scala", "sha256": "a" * 64}],
            "generated_files": [{"path": "Top.v", "sha256": "b" * 64}],
            "edges": [{"invocation_index": 1, "command": argv[0], "outcome": outcome,
                       "authored_sources": ["src/Top.scala"],
                       "generated_files": ["Top.v"]}],
            "errors": [] if outcome == "success" else ["generator invocation failed"],
        },
    )


def test_reviewed_sbt_recipe_binds_exact_argv_and_digests(tmp_path):
    argv = ["sbt", "-java-home", "/usr/lib/jvm/java-17-openjdk", "runMain demo.Top"]
    context = RunContext(repo_root=tmp_path)
    _record_recipe_proposals(context, "tiny", "chisel", ["src/Top.scala"],
                             [{"argv": argv}], [(argv, True)], "reviewed-sbt")
    report = _report(argv)
    report.generator_recipes = _assembled_generator_recipes(report, context)
    recipe = report.generator_recipes[0]
    assert recipe["tool"] == "sbt"
    assert recipe["target"] == "runMain demo.Top"
    assert recipe["declared_argv"] == recipe["actual_argv"] == argv
    assert recipe["review_state"] == "reviewed"
    assert recipe["environment"] == {"tool_version": "sbt 1.6.0", "jdk": "/usr/lib/jvm/java-17-openjdk", "network": "isolated"}
    assert recipe["source_to_output"] == [{"source": "src/Top.scala", "source_sha256": "a" * 64,
                                           "output": "Top.v", "output_sha256": "b" * 64}]
    assert recipe["unresolved_legacy_fields"] == ["build_tool", "scala_version"]
    path = save_discovery_report(report, str(tmp_path), "tiny")
    assert json.loads(open(path, encoding="utf-8").read())["generator_recipes"] == [recipe]


def test_blocked_or_unreviewed_recipe_has_no_output_binding(tmp_path):
    argv = ["mill", "test.runMain", "demo.Top"]
    context = RunContext(repo_root=tmp_path)
    _record_recipe_proposals(context, "tiny", "chisel", ["src/Top.scala"],
                             [{"argv": argv}], [(argv, False)], "reviewed-mill")
    report = _report(argv, outcome="unavailable", isolation="blocked")
    report.generator_recipes = _assembled_generator_recipes(report, context)
    recipe = report.generator_recipes[0]
    assert recipe["tool"] == "mill"
    assert recipe["review_state"] == "unreviewed"
    assert recipe["actual_argv"] == argv
    assert recipe["source_to_output"] == []
    assert recipe["environment"]["network"] == "unavailable"
    assert report.to_dict()["canonical_config_artifact"] is None
    save_discovery_report(report, str(tmp_path), "tiny")


def test_retry_links_output_only_to_final_success(tmp_path):
    failed = ["sbt", "runMain demo.Old"]
    succeeded = ["sbt", "runMain demo.Top"]
    context = RunContext(repo_root=tmp_path)
    _record_recipe_proposals(context, "tiny", "chisel", ["src/Top.scala"],
                             [{"argv": failed}, {"argv": succeeded}],
                             [(failed, True), (succeeded, True)], "reviewed-sbt")
    report = _report(succeeded)
    report.candidates[0].invocations.insert(0, CandidateInvocationRecord(
        command="sbt", argv=failed, outcome="failure", isolation_mode="bubblewrap"))
    report.generator_recipes = _assembled_generator_recipes(report, context)
    assert [recipe["invocation_status"] for recipe in report.generator_recipes] == ["failure", "success"]
    assert report.generator_recipes[0]["source_to_output"] == []
    assert len(report.generator_recipes[1]["source_to_output"]) == 1


def test_output_does_not_link_to_different_producer_index(tmp_path):
    argv = ["sbt", "runMain demo.Top"]
    context = RunContext(repo_root=tmp_path)
    _record_recipe_proposals(context, "tiny", "chisel", ["src/Top.scala", "src/Top.scala"],
                             [{"argv": argv}], [(argv, True)], "reviewed-sbt")
    report = _report(argv)
    report.generated_lineage["edges"][0]["invocation_index"] = 2
    report.generator_recipes = _assembled_generator_recipes(report, context)
    assert report.generator_recipes[0]["authored_inputs"] == ["src/Top.scala", "src/Top.scala"]
    assert report.generator_recipes[0]["source_to_output"] == []


def test_default_output_shape_remains_legacy_compatible():
    output = create_output_json("tiny", "https://example.invalid/tiny", ["Top.v"], [], "Top", None)
    assert "generator_recipes" not in output
    assert "build_tool" not in output and "scala_version" not in output
