"""Tests for processor_discover.core.phase7_bsc_recipes.

Phase 7C — Generator recipes and environments (7C.1 / 7C.4).

Covers:
- Pure no-execution BSC recipe proposal extraction from reviewed declarations.
- Actual argv attachment from matching invocations.
- Mismatch cases where invocation does not match the recipe.
- Blocked disposition for dynamic / unsupported scripts.
- Never inferring ``bsc`` from language alone.
- Never inventing neutral ``build_tool`` / ``scala_version`` values.
"""

import hashlib
import pytest
from pathlib import Path

from processor_discover.core.phase7_bsc_recipes import (
    BscRecipeProposal,
    BscRecipeSet,
    attach_actual_argv,
    build_bsc_recipe_from_invocation,
    classify_bsc_disposition,
    extract_bsc_recipe_proposals,
)


# ---------------------------------------------------------------------------
# extract_bsc_recipe_proposals
# ---------------------------------------------------------------------------

class TestExtractBscRecipeProposals:

    def test_empty_list(self):
        result = extract_bsc_recipe_proposals([])
        assert isinstance(result, BscRecipeSet)
        assert result.proposals == ()

    def test_single_reviewed_recipe(self, tmp_path):
        recipe = {
            "recipe_id": "bluespec-reviewed-bsc-v1",
            "tool": "bsc",
            "target": "Top",
            "preset": "default",
            "source_files": ["rtl/core.bsv", "rtl/alu.bsv"],
            "argv": ["bsc", "-verilog", "-g", "Top"],
            "review_reference": "commit-abc123",
        }
        # Create source files so source_ref can be computed
        (tmp_path / "rtl").mkdir()
        (tmp_path / "rtl" / "core.bsv").write_text("module mkCore(); endmodule\n")
        (tmp_path / "rtl" / "alu.bsv").write_text("module mkALU(); endmodule\n")

        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        assert len(result.proposals) == 1
        p = result.proposals[0]
        assert p.recipe_id == "bluespec-reviewed-bsc-v1"
        assert p.tool == "bsc"
        assert p.target == "Top"
        assert p.preset == "default"
        assert p.authored_inputs == ("rtl/core.bsv", "rtl/alu.bsv")
        assert p.declared_argv == ("bsc", "-verilog", "-g", "Top")
        assert p.actual_argv is None
        assert p.disposition == "reviewed"
        assert p.review_reference == "commit-abc123"
        assert p.source_ref is not None
        assert len(p.source_ref) == 64

    def test_unreviewed_recipe_without_review_reference(self, tmp_path):
        recipe = {
            "recipe_id": "my-bsc-recipe",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        (tmp_path / "core.bsv").write_text("module mkCore(); endmodule\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        p = result.proposals[0]
        assert p.disposition == "unreviewed"
        assert p.review_reference is None

    def test_missing_required_keys_raises(self):
        with pytest.raises(ValueError, match="recipe_id"):
            extract_bsc_recipe_proposals([{"tool": "bsc"}])

    def test_unsupported_tool_raises(self):
        with pytest.raises(ValueError, match="unsupported tool"):
            extract_bsc_recipe_proposals([{
                "recipe_id": "x",
                "tool": "sbt",
            }])

    def test_source_files_validation(self):
        with pytest.raises(ValueError, match="source_files"):
            extract_bsc_recipe_proposals([{
                "recipe_id": "x",
                "tool": "bsc",
                "source_files": "not-a-list",
            }])

    def test_authored_input_occurrences_preserved(self, tmp_path):
        recipe = {
            "recipe_id": "dup-test",
            "tool": "bsc",
            "source_files": ["a.bsv", "a.bsv"],
        }
        (tmp_path / "a.bsv").write_text("x\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        assert result.proposals[0].authored_inputs == ("a.bsv", "a.bsv")

    def test_source_path_escape_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="escapes"):
            extract_bsc_recipe_proposals([{
                "recipe_id": "escape", "tool": "bsc",
                "source_files": ["../outside.bsv"],
            }], repo_root=tmp_path)

    def test_declared_argv_repeats_preserved(self):
        result = extract_bsc_recipe_proposals([{
            "recipe_id": "repeat", "tool": "bsc",
            "argv": ["bsc", "-p", "one", "-p", "two"],
        }])
        assert result.proposals[0].declared_argv == ("bsc", "-p", "one", "-p", "two")

    def test_build_tool_not_invented(self, tmp_path):
        recipe = {
            "recipe_id": "no-build-tool",
            "tool": "bsc",
        }
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        p = result.proposals[0]
        assert p.build_tool is None

    def test_scala_version_not_invented(self, tmp_path):
        recipe = {
            "recipe_id": "no-scala",
            "tool": "bsc",
        }
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        p = result.proposals[0]
        assert p.scala_version is None

    def test_tool_environment_preserved(self, tmp_path):
        recipe = {
            "recipe_id": "env-test",
            "tool": "bsc",
            "tool_environment": {"bsc_version": "2026.07-1", "ghc_version": "9.6.7"},
        }
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        p = result.proposals[0]
        assert p.tool_environment == {"bsc_version": "2026.07-1", "ghc_version": "9.6.7"}

    def test_to_dict_roundtrip(self, tmp_path):
        recipe = {
            "recipe_id": "rt-test",
            "tool": "bsc",
            "target": "Top",
            "source_files": ["core.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        d = result.to_dict()
        assert "proposals" in d
        assert len(d["proposals"]) == 1
        assert d["proposals"][0]["recipe_id"] == "rt-test"
        assert d["proposals"][0]["tool"] == "bsc"


# ---------------------------------------------------------------------------
# attach_actual_argv
# ---------------------------------------------------------------------------

class TestAttachActualArgv:

    def test_matching_invocation(self, tmp_path):
        recipe = {
            "recipe_id": "match-test",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": ["bsc", "-verilog", "-g", "Top"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        invocations = [
            {
                "command": "bsc",
                "input_files": ["core.bsv"],
                "argv": ["bsc", "-verilog", "-g", "Top", "-u"],
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        p = result.proposals[0]
        assert p.actual_argv == ("bsc", "-verilog", "-g", "Top", "-u")
        # declared_argv stays separate
        assert p.declared_argv == ("bsc", "-verilog", "-g", "Top")

    def test_no_matching_command(self, tmp_path):
        recipe = {
            "recipe_id": "no-match-cmd",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        invocations = [
            {
                "command": "sbt",  # wrong command
                "input_files": ["core.bsv"],
                "argv": ["sbt", "run"],
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        assert result.proposals[0].actual_argv is None

    def test_no_matching_files(self, tmp_path):
        recipe = {
            "recipe_id": "no-match-files",
            "tool": "bsc",
            "source_files": ["core.bsv", "extra.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        (tmp_path / "extra.bsv").write_text("y\n")
        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        invocations = [
            {
                "command": "bsc",
                "input_files": ["core.bsv"],  # missing extra.bsv
                "argv": ["bsc", "-verilog"],
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        assert result.proposals[0].actual_argv is None

    def test_declared_argv_mismatch(self, tmp_path):
        recipe = {
            "recipe_id": "argv-mismatch",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": ["bsc", "-verilog", "-g", "Top"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        invocations = [
            {
                "command": "bsc",
                "input_files": ["core.bsv"],
                "argv": ["bsc", "-c", "-g", "Top"],  # different prefix
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        assert result.proposals[0].actual_argv is None

    def test_empty_invocations(self, tmp_path):
        recipe = {
            "recipe_id": "empty-inv",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": ["bsc"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        result = attach_actual_argv(recipe_set, [])
        assert result.proposals[0].actual_argv is None

    def test_multiple_recipes_partial_match(self, tmp_path):
        r1 = {
            "recipe_id": "match-me",
            "tool": "bsc",
            "source_files": ["a.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        r2 = {
            "recipe_id": "skip-me",
            "tool": "bsc",
            "source_files": ["b.bsv"],
            "argv": ["bsc", "-verilog"],
        }
        (tmp_path / "a.bsv").write_text("a\n")
        (tmp_path / "b.bsv").write_text("b\n")
        recipe_set = extract_bsc_recipe_proposals([r1, r2], repo_root=tmp_path)
        invocations = [
            {
                "command": "bsc",
                "input_files": ["a.bsv"],
                "argv": ["bsc", "-verilog", "-u"],
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        assert result.proposals[0].actual_argv is not None  # r1 matched
        assert result.proposals[1].actual_argv is None  # r2 not matched


# ---------------------------------------------------------------------------
# classify_bsc_disposition
# ---------------------------------------------------------------------------

class TestClassifyBscDisposition:

    def test_bsc_with_review_and_evidence(self):
        assert classify_bsc_disposition(
            tool="bsc",
            language="bluespec",
            has_reviewed_recipe=True,
            has_invocation_evidence=True,
        ) == "reviewed"

    def test_bsc_with_review_no_evidence(self):
        assert classify_bsc_disposition(
            tool="bsc",
            language="bluespec",
            has_reviewed_recipe=True,
            has_invocation_evidence=False,
        ) == "unreviewed"

    def test_dynamic_script_blocked(self):
        assert classify_bsc_disposition(
            tool="bsc",
            language="bluespec",
            has_reviewed_recipe=True,
            has_invocation_evidence=False,
            script_is_dynamic=True,
        ) == "blocked"

    def test_wrong_tool_unavailable(self):
        assert classify_bsc_disposition(
            tool="sbt",
            language="scala",
            has_reviewed_recipe=True,
            has_invocation_evidence=True,
        ) == "unavailable"

    def test_no_review_no_evidence(self):
        assert classify_bsc_disposition(
            tool="bsc",
            language="bluespec",
            has_reviewed_recipe=False,
            has_invocation_evidence=False,
        ) == "unreviewed"

    def test_language_never_infers_tool(self):
        # Even with bluespec language, sbt tool → unavailable
        assert classify_bsc_disposition(
            tool="sbt",
            language="bluespec",  # language alone does NOT infer bsc
            has_reviewed_recipe=True,
            has_invocation_evidence=True,
        ) == "unavailable"


# ---------------------------------------------------------------------------
# build_bsc_recipe_from_invocation
# ---------------------------------------------------------------------------

class TestBuildBscRecipeFromInvocation:

    def test_bsc_command(self):
        result = build_bsc_recipe_from_invocation(
            command="bsc",
            argv=["bsc", "-verilog", "-g", "Top"],
            input_files=["core.bsv"],
            recipe_id="inv-recipe-1",
        )
        assert result is not None
        assert result.tool == "bsc"
        assert result.actual_argv == ("bsc", "-verilog", "-g", "Top")
        assert result.declared_argv == ()
        assert result.authored_inputs == ()
        assert result.observed_inputs == ("core.bsv",)

    def test_non_bsc_command_returns_none(self):
        result = build_bsc_recipe_from_invocation(
            command="sbt",
            argv=["sbt", "run"],
            input_files=["Main.scala"],
            recipe_id="sbt-recipe",
        )
        assert result is None

    def test_with_review_reference(self):
        result = build_bsc_recipe_from_invocation(
            command="bsc",
            argv=["bsc", "-verilog"],
            input_files=["core.bsv"],
            recipe_id="inv-ref",
            review_reference="commit-def456",
        )
        assert result.disposition == "reviewed"
        assert result.review_reference == "commit-def456"

    def test_no_review_reference(self):
        result = build_bsc_recipe_from_invocation(
            command="bsc",
            argv=["bsc", "-verilog"],
            input_files=["core.bsv"],
            recipe_id="inv-no-ref",
        )
        assert result.disposition == "unreviewed"


# ---------------------------------------------------------------------------
# Integration: full pipeline — recipe extraction → argv attachment
# ---------------------------------------------------------------------------

class TestFullPipeline:

    def test_reviewed_bsc_with_invocation(self, tmp_path):
        """A reviewed BSC recipe gets actual argv from a matching invocation."""
        recipe = {
            "recipe_id": "bluespec-reviewed-bsc-v1",
            "tool": "bsc",
            "target": "Top",
            "preset": "default",
            "source_files": ["rtl/core.bsv"],
            "argv": ["bsc", "-no-show-timestamps", "-verilog", "-g", "Top"],
            "review_reference": "pinned-fixture",
            "tool_environment": {"bsc_version": "2026.07-1"},
        }
        (tmp_path / "rtl").mkdir()
        (tmp_path / "rtl" / "core.bsv").write_text("module mkTop(); endmodule\n")

        recipe_set = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        assert recipe_set.proposals[0].disposition == "reviewed"
        assert recipe_set.proposals[0].actual_argv is None

        invocations = [
            {
                "command": "bsc",
                "input_files": ["rtl/core.bsv"],
                "argv": ["bsc", "-no-show-timestamps", "-verilog", "-g", "Top", "-u", "-aggressive-conditions"],
            }
        ]
        result = attach_actual_argv(recipe_set, invocations)
        p = result.proposals[0]
        assert p.actual_argv is not None
        assert p.declared_argv != p.actual_argv  # actual is longer
        assert p.build_tool is None  # never invented
        assert p.scala_version is None  # never invented

    def test_sbt_recipe_not_treated_as_bsc(self, tmp_path):
        """An SBT recipe must not be treated as BSC — it should raise."""
        recipe = {
            "recipe_id": "sbt-chisel",
            "tool": "sbt",
            "source_files": ["Main.scala"],
        }
        with pytest.raises(ValueError, match="unsupported tool"):
            extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)

    def test_bluespec_language_without_bsc_tool(self, tmp_path):
        """Bluespec language alone does not create a BSC proposal."""
        # If someone mistakenly passes tool="bsc" but no actual bsc command
        # evidence, the recipe is still extracted but marked unreviewed with
        # no actual_argv.
        recipe = {
            "recipe_id": "bsc-only-decl",
            "tool": "bsc",
            "source_files": ["core.bsv"],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        p = result.proposals[0]
        assert p.tool == "bsc"
        assert p.actual_argv is None  # no invocation matched
        assert "target" in p.unresolved
        assert "preset" in p.unresolved


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:

    def test_empty_argv(self, tmp_path):
        recipe = {
            "recipe_id": "empty-argv",
            "tool": "bsc",
            "source_files": ["core.bsv"],
            "argv": [],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        assert result.proposals[0].declared_argv == ()

    def test_source_files_become_relative(self, tmp_path):
        recipe = {
            "recipe_id": "abs-path",
            "tool": "bsc",
            "source_files": [str(tmp_path / "core.bsv")],
        }
        (tmp_path / "core.bsv").write_text("x\n")
        result = extract_bsc_recipe_proposals([recipe], repo_root=tmp_path)
        assert result.proposals[0].authored_inputs == ("core.bsv",)

    def test_no_repo_root_source_ref_none(self):
        recipe = {
            "recipe_id": "no-root",
            "tool": "bsc",
            "source_files": ["core.bsv"],
        }
        result = extract_bsc_recipe_proposals([recipe], repo_root=None)
        assert result.proposals[0].source_ref is None
        assert "source_ref" in result.proposals[0].unresolved

    def test_multiple_recipes(self, tmp_path):
        recipes = [
            {"recipe_id": "r1", "tool": "bsc", "source_files": ["a.bsv"]},
            {"recipe_id": "r2", "tool": "bsc", "target": "Top", "source_files": ["b.bsv"]},
        ]
        (tmp_path / "a.bsv").write_text("a\n")
        (tmp_path / "b.bsv").write_text("b\n")
        result = extract_bsc_recipe_proposals(recipes, repo_root=tmp_path)
        assert len(result.proposals) == 2
        assert result.proposals[0].recipe_id == "r1"
        assert result.proposals[1].recipe_id == "r2"
        assert result.proposals[0].target is None
        assert result.proposals[1].target == "Top"
