"""Focused tests for Phase 7C pure Scala generator recipe metadata adapter."""

import pytest

from processor_discover.core.phase7_scala_recipes import (
    ScalaGeneratorRecipe,
    adapt_catalog_recipe,
    adapt_invocation,
    make_scala_recipe,
    validate_recipe,
)


# ---------------------------------------------------------------------------
# Valid recipe construction
# ---------------------------------------------------------------------------

class TestMakeScalaRecipe:
    """Tests for the make_scala_recipe factory."""

    def test_minimal_sbt_recipe(self):
        recipe = make_scala_recipe(
            recipe_id="chisel-cpu-recipe-v1",
            tool="sbt",
            authored_inputs=("src/main/scala/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        assert recipe.recipe_id == "chisel-cpu-recipe-v1"
        assert recipe.tool == "sbt"
        assert recipe.target_or_preset == "runMain Cpu"
        assert recipe.authored_inputs == ("src/main/scala/Cpu.scala",)
        assert recipe.declared_argv == ("sbt", "runMain", "Cpu")
        assert recipe.actual_argv == ()
        assert recipe.invocation_status == "declared_only"
        assert recipe.source_ref is None
        assert recipe.tool_env == ()
        assert recipe.unresolved_fields == ()
        assert recipe.unavailable_fields == ()
        assert recipe.review_state == "unreviewed"
        assert recipe.review_reference is None

    def test_mill_recipe_with_target(self):
        recipe = make_scala_recipe(
            recipe_id="mill-riscv-recipe",
            tool="mill",
            target_or_preset="RiscvCore.run",
            authored_inputs=("src/RiscvCore.scala",),
            declared_argv=("mill", "RiscvCore.run"),
            source_ref="build.sbt:42",
            tool_env={"scala_version": "2.13.12"},
            review_state="reviewed",
            review_reference="PR-123",
        )
        assert recipe.tool == "mill"
        assert recipe.target_or_preset == "RiscvCore.run"
        assert recipe.tool_env == (("scala_version", "2.13.12"),)
        assert recipe.review_state == "reviewed"
        assert recipe.review_reference == "PR-123"

    def test_unresolved_tool_recipe(self):
        recipe = make_scala_recipe(
            recipe_id="unknown-scala-recipe",
            tool="unresolved",
            authored_inputs=("src/Unknown.scala",),
            declared_argv=("unknown-tool", "build"),
            unresolved_fields=("build_tool", "scala_version"),
        )
        assert recipe.tool == "unresolved"
        assert recipe.invocation_status == "declared_only"
        assert "build_tool" in recipe.unresolved_fields
        assert "scala_version" in recipe.unresolved_fields

    def test_success_invocation_populates_actual_argv(self):
        recipe = make_scala_recipe(
            recipe_id="chisel-cpu-recipe-v1",
            tool="sbt",
            authored_inputs=("src/main/scala/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
            actual_argv=("sbt", "runMain", "Cpu"),
            invocation_status="success",
        )
        assert recipe.actual_argv == ("sbt", "runMain", "Cpu")
        assert recipe.invocation_status == "success"
        # Declared and actual can differ
        assert recipe.declared_argv == recipe.actual_argv

    def test_failure_invocation_keeps_actual_argv(self):
        recipe = make_scala_recipe(
            recipe_id="chisel-cpu-recipe-v1",
            tool="sbt",
            authored_inputs=("src/main/scala/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
            actual_argv=("sbt", "runMain", "Cpu"),
            invocation_status="failure",
        )
        assert recipe.invocation_status == "failure"
        assert recipe.actual_argv == ("sbt", "runMain", "Cpu")


# ---------------------------------------------------------------------------
# Validation errors
# ---------------------------------------------------------------------------

class TestValidationErrors:
    """Tests that invalid recipes are rejected."""

    def test_empty_recipe_id(self):
        with pytest.raises(ValueError, match="recipe_id"):
            make_scala_recipe(recipe_id="", tool="sbt")

    def test_invalid_tool(self):
        with pytest.raises(ValueError, match="tool"):
            make_scala_recipe(recipe_id="r", tool="gradle")

    def test_actual_argv_without_status(self):
        """actual_argv must be empty when status is declared_only."""
        with pytest.raises(ValueError, match="actual_argv"):
            make_scala_recipe(
                recipe_id="r",
                tool="sbt",
                actual_argv=("sbt", "runMain", "Cpu"),
            )

    def test_declared_status_with_actual_argv(self):
        with pytest.raises(ValueError, match="actual_argv"):
            make_scala_recipe(
                recipe_id="r",
                tool="sbt",
                actual_argv=("sbt", "runMain", "Cpu"),
                invocation_status="declared_only",
            )

    def test_success_with_unresolved_tool(self):
        with pytest.raises(ValueError, match="unresolved tool"):
            make_scala_recipe(
                recipe_id="r",
                tool="unresolved",
                invocation_status="success",
                actual_argv=("sbt", "runMain", "Cpu"),
            )

    def test_invalid_invocation_status(self):
        with pytest.raises(ValueError, match="invocation_status"):
            make_scala_recipe(
                recipe_id="r",
                tool="sbt",
                invocation_status="completed",
            )

    def test_invalid_review_state(self):
        with pytest.raises(ValueError, match="review_state"):
            make_scala_recipe(
                recipe_id="r",
                tool="sbt",
                review_state="approved",
            )

    def test_validate_recipe_returns_bool(self):
        recipe = make_scala_recipe(recipe_id="r", tool="sbt")
        assert validate_recipe(recipe) is True
        bad = ScalaGeneratorRecipe(
            recipe_id="", tool="sbt", target_or_preset=None,
            authored_inputs=(), declared_argv=(),
        )
        assert validate_recipe(bad) is False


# ---------------------------------------------------------------------------
# Catalog recipe adaptation
# ---------------------------------------------------------------------------

class TestAdaptCatalogRecipe:
    """Tests for adapting catalog proposals into recipe metadata."""

    def test_chisel_catalog_adaptation(self):
        """Chisel without explicit tool → unresolved (may use SBT or Mill)."""
        catalog = {
            "language": "chisel",
            "source_files": ["src/main/scala/Cpu.scala"],
            "argv": ["sbt", "runMain", "Cpu"],
            "review_state": "reviewed",
            "review_reference": "DOC-001",
        }
        recipe = adapt_catalog_recipe(
            recipe_id="catalog-chisel-1",
            catalog_recipe=catalog,
            source_ref="catalog/chisel.json",
            tool_env={"scala_version": "2.13.12"},
        )
        assert recipe.tool == "unresolved"
        assert recipe.target_or_preset is None
        assert recipe.authored_inputs == ("src/main/scala/Cpu.scala",)
        assert recipe.declared_argv == ("sbt", "runMain", "Cpu")
        assert recipe.actual_argv == ()
        assert recipe.invocation_status == "declared_only"
        assert recipe.source_ref == "catalog/chisel.json"

    def test_bluespec_rejected_as_scala(self):
        """Bluespec is not a Scala language (uses BSC) → rejected."""
        catalog = {
            "language": "bluespec",
            "source_files": ["src/MkCpu.bsv"],
            "argv": ["bsc", "-u", "MkCpu.bsv"],
        }
        with pytest.raises(ValueError, match="not a supported Scala generator"):
            adapt_catalog_recipe(
                recipe_id="catalog-bsv-1",
                catalog_recipe=catalog,
            )

    def test_unsupported_language_raises(self):
        with pytest.raises(ValueError, match="not a supported Scala generator"):
            adapt_catalog_recipe(
                recipe_id="bad",
                catalog_recipe={"language": "verilog"},
            )

    def test_catalog_with_unresolved_fields(self):
        catalog = {
            "language": "chisel",
            "source_files": ["src/Top.scala"],
            "argv": ["sbt", "runMain", "Top"],
        }
        recipe = adapt_catalog_recipe(
            recipe_id="catalog-unresolved",
            catalog_recipe=catalog,
            unresolved_fields=("build_tool", "scala_version"),
        )
        assert "build_tool" in recipe.unresolved_fields
        assert "scala_version" in recipe.unresolved_fields

    def test_chisel_explicit_mill_tool(self):
        """Chisel with explicit reviewed tool=mill → mill, not sbt."""
        catalog = {
            "language": "chisel",
            "tool": "mill",
            "source_files": ["src/Top.scala"],
            "argv": ["mill", "Top.run"],
            "review_state": "reviewed",
            "review_reference": "PR-789",
        }
        recipe = adapt_catalog_recipe(
            recipe_id="catalog-chisel-mill",
            catalog_recipe=catalog,
        )
        assert recipe.tool == "mill"
        assert recipe.target_or_preset == "Top.run"
        assert recipe.review_state == "reviewed"

    def test_unknown_tool_from_arbitrary_argv(self):
        """Unresolved tool with unknown argv → no target synthesized."""
        catalog = {
            "language": "chisel",
            "source_files": ["src/Top.scala"],
            "argv": ["magic-tool", "build", "--flags"],
        }
        recipe = adapt_catalog_recipe(
            recipe_id="catalog-unknown-tool",
            catalog_recipe=catalog,
        )
        assert recipe.tool == "unresolved"
        assert recipe.target_or_preset is None


# ---------------------------------------------------------------------------
# Invocation adaptation
# ---------------------------------------------------------------------------

class TestAdaptInvocation:
    """Tests for updating declared recipes with invocation evidence."""

    def test_success_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r1",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": ["sbt", "runMain", "Cpu"],
            "outcome": "success",
        })
        assert updated.recipe_id == "r1"
        assert updated.actual_argv == ("sbt", "runMain", "Cpu")
        assert updated.invocation_status == "success"
        # Declared argv is preserved
        assert updated.declared_argv == ("sbt", "runMain", "Cpu")

    def test_failure_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r2",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": ["sbt", "runMain", "Cpu"],
            "outcome": "failure",
            "reason": "compilation error",
        })
        assert updated.invocation_status == "failure"
        assert updated.actual_argv == ("sbt", "runMain", "Cpu")

    def test_blocked_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r3",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": [],
            "outcome": "blocked",
            "reason": "sbt not installed",
        })
        assert updated.invocation_status == "unavailable"
        # No auto-populated unavailable fields – preserves original
        assert updated.unavailable_fields == ()

    def test_unavailable_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r4",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": [],
            "outcome": "unavailable",
            "reason": "JDK not found",
        })
        assert updated.invocation_status == "unavailable"
        # No auto-populated unavailable fields – preserves original
        assert updated.unavailable_fields == ()

    def test_skipped_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r5",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": [],
            "outcome": "skipped",
            "reason": "recipe not reviewed",
        })
        assert updated.invocation_status == "blocked"

    def test_timeout_invocation(self):
        recipe = make_scala_recipe(
            recipe_id="r6",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": ["sbt", "runMain", "Cpu"],
            "outcome": "timeout",
        })
        assert updated.invocation_status == "unavailable"

    def test_mismatched_command_raises(self):
        """Invoking an SBT recipe with a Mill command must fail."""
        recipe = make_scala_recipe(
            recipe_id="r7",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        with pytest.raises(ValueError, match="does not match recipe tool"):
            adapt_invocation(recipe, {
                "command": "mill Cpu.run",
                "argv": ["mill", "Cpu.run"],
                "outcome": "success",
            })

    def test_missing_or_substring_command_cannot_claim_success(self):
        recipe = make_scala_recipe(
            recipe_id="strict-command", tool="sbt",
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        for command in ("", "not-sbt runMain Cpu"):
            with pytest.raises(ValueError, match="does not match recipe tool"):
                adapt_invocation(recipe, {
                    "command": command,
                    "argv": ["sbt", "runMain", "Cpu"],
                    "outcome": "success",
                })

    def test_other_actual_tool_cannot_claim_success(self):
        recipe = make_scala_recipe(
            recipe_id="strict-argv", tool="sbt",
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        with pytest.raises(ValueError, match="actual argv"):
            adapt_invocation(recipe, {
                "command": "sbt runMain Cpu",
                "argv": ["mill", "runMain", "Cpu"],
                "outcome": "success",
            })

    def test_blocked_reason_preserved(self):
        """Blocked invocation preserves original unavailable_fields."""
        recipe = make_scala_recipe(
            recipe_id="r8",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": [],
            "outcome": "blocked",
            "reason": "sbt not installed",
        })
        assert updated.invocation_status == "unavailable"
        assert updated.unavailable_fields == ()

    def test_adapt_invalid_recipe_raises(self):
        bad = ScalaGeneratorRecipe(
            recipe_id="", tool="sbt", target_or_preset=None,
            authored_inputs=(), declared_argv=(),
        )
        with pytest.raises(ValueError, match="invalid recipe"):
            adapt_invocation(bad, {"command": "x", "argv": [], "outcome": "success"})


# ---------------------------------------------------------------------------
# Declared vs actual argv distinction
# ---------------------------------------------------------------------------

class TestDeclaredVsActual:
    """Tests that distinguish declared recipe from actual invocation."""

    def test_declared_only_has_no_actual_argv(self):
        recipe = make_scala_recipe(
            recipe_id="declared-only",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        assert recipe.invocation_status == "declared_only"
        assert recipe.actual_argv == ()
        assert recipe.declared_argv == ("sbt", "runMain", "Cpu")

    def test_after_success_actual_argv_populated(self):
        recipe = make_scala_recipe(
            recipe_id="before-run",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        assert recipe.actual_argv == ()
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": ["sbt", "runMain", "Cpu"],
            "outcome": "success",
        })
        assert updated.actual_argv == ("sbt", "runMain", "Cpu")
        assert updated.invocation_status == "success"

    def test_declared_argv_mismatch_rejected(self):
        recipe = make_scala_recipe(
            recipe_id="preserved",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu", "--target", "fpga"),
        )
        with pytest.raises(ValueError, match="declared recipe"):
            adapt_invocation(recipe, {
                "command": "sbt runMain Cpu",
                "argv": ["sbt", "runMain", "Cpu"],
                "outcome": "success",
            })


# ---------------------------------------------------------------------------
# to_dict serialization
# ---------------------------------------------------------------------------

class TestToDict:
    def test_serialization_round_trip(self):
        recipe = make_scala_recipe(
            recipe_id="round-trip",
            tool="sbt",
            target_or_preset="runMain Cpu",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
            source_ref="catalog.json",
            tool_env={"scala_version": "2.13.12"},
            unresolved_fields=("jvm",),
            unavailable_fields=(),
            review_state="reviewed",
            review_reference="PR-456",
            invocation_status="declared_only",
        )
        data = recipe.to_dict()
        assert data["recipe_id"] == "round-trip"
        assert data["tool"] == "sbt"
        assert data["actual_argv"] == []
        assert data["unresolved_fields"] == ["jvm"]
        assert data["invocation_status"] == "declared_only"


# ---------------------------------------------------------------------------
# No neutral field synthesis
# ---------------------------------------------------------------------------

class TestNoNeutralSynthesis:
    """Verify that the adapter never synthesises neutral build_tool or
    scala_version values."""

    def test_no_build_tool_when_unresolved(self):
        recipe = make_scala_recipe(
            recipe_id="no-synth",
            tool="unresolved",
            authored_inputs=("src/Top.scala",),
            declared_argv=("unknown-tool", "build"),
            unresolved_fields=("build_tool", "scala_version"),
        )
        assert recipe.tool == "unresolved"
        assert "build_tool" in recipe.unresolved_fields
        assert "scala_version" in recipe.unresolved_fields
        # tool_env should be empty – never synthesised
        assert recipe.tool_env == ()

    def test_tool_env_empty_when_not_provided(self):
        recipe = make_scala_recipe(
            recipe_id="empty-env",
            tool="sbt",
            authored_inputs=("src/Top.scala",),
            declared_argv=("sbt", "runMain", "Top"),
        )
        assert recipe.tool_env == ()
        assert recipe.unresolved_fields == ()

    def test_blocked_recipe_no_execution_claim(self):
        """A blocked recipe must never imply execution."""
        recipe = make_scala_recipe(
            recipe_id="blocked",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
            unavailable_fields=("build_tool",),
            review_state="blocked",
            invocation_status="blocked",
        )
        assert recipe.invocation_status == "blocked"
        assert recipe.actual_argv == ()
        assert recipe.tool_env == ()


# ---------------------------------------------------------------------------
# Immutable dataclass
# ---------------------------------------------------------------------------

class TestImmutability:
    def test_dataclass_is_frozen(self):
        recipe = make_scala_recipe(
            recipe_id="frozen",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        with pytest.raises(Exception):  # dataclass frozen → FrozenInstanceError
            recipe.authored_inputs = ("other",)

    def test_tool_env_is_immutable_tuple_of_tuples(self):
        """tool_env is stored as tuple[tuple[str,str]] so the frozen
        dataclass invariant is preserved."""
        recipe = make_scala_recipe(
            recipe_id="immutable-env",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
            tool_env={"scala_version": "2.13.12"},
        )
        assert isinstance(recipe.tool_env, tuple)
        assert recipe.tool_env == (("scala_version", "2.13.12"),)
        # The dataclass is frozen – tool_env cannot be reassigned
        with pytest.raises(Exception):
            recipe.tool_env = (("other", "val"),)

    def test_adapt_invocation_returns_new_recipe(self):
        recipe = make_scala_recipe(
            recipe_id="immutable",
            tool="sbt",
            authored_inputs=("src/Cpu.scala",),
            declared_argv=("sbt", "runMain", "Cpu"),
        )
        updated = adapt_invocation(recipe, {
            "command": "sbt runMain Cpu",
            "argv": ["sbt", "runMain", "Cpu"],
            "outcome": "success",
        })
        assert updated is not recipe
        assert updated.actual_argv == ("sbt", "runMain", "Cpu")
        assert recipe.actual_argv == ()  # original unchanged
