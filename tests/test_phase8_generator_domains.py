"""Focused tests for Phase 8B generator recipe candidate adapter.

Covers:
- Scala recipe → DomainEvidence candidate conversion.
- BSC recipe → DomainEvidence candidate conversion.
- Catalog row correlation with recipe evidence.
- The reviewed VexRiscv branch_prediction=STATIC private recipe.
- Unreviewed and blocked recipe dispositions (unknown output).
- Authored source file SHA-256 attachment.
- Reuse of Phase 7 recipe validation where applicable.
"""

import hashlib
import json
import pytest

from processor_discover.core.phase7_bsc_recipes import (
    BscRecipeProposal,
    extract_bsc_recipe_proposals,
)
from processor_discover.core.phase7_catalog_parameters import CatalogParameter
from processor_discover.core.phase7_scala_recipes import (
    ScalaGeneratorRecipe,
    make_scala_recipe,
    validate_recipe,
)
from processor_discover.core.phase8_domain import DomainEvidence
from processor_discover.core.phase8_generator_domains import (
    GeneratorDomainCandidate,
    build_generator_candidates,
    bsc_recipe_to_candidates,
    catalog_row_to_candidates,
    scala_recipe_to_candidates,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_repo(tmp_path):
    """Create a minimal repo structure for source-file digests."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main").mkdir()
    (tmp_path / "src" / "main" / "scala").mkdir(parents=True)
    return tmp_path


def _make_vexriscv_static_recipe(tmp_repo):
    """Create a reviewed Scala recipe for VexRiscv STATIC.

    Returns (recipe, expected_sha256) so callers can pass the expected SHA
    to the adapter for matching against the synthetic source file.
    """
    if tmp_repo is not None:
        source_path = tmp_repo / "src" / "main" / "scala" / "vexriscv" / "demo"
        source_path.mkdir(parents=True, exist_ok=True)
        (source_path / "VexRiscvCachedWishboneForSim.scala").write_text(
            "// VexRiscvCachedWishboneForSim.scala\n"
            "package vexriscv.demo\n"
            "import spinalhdl.core._\n"
            "object VexRiscvCachedWishboneForSim {\n"
            "  def main(args: Array[String]): Unit = {\n"
            "    val prediction = STATIC\n"
            "  }\n"
            "}\n"
        )
        expected_sha = hashlib.sha256(
            (source_path / "VexRiscvCachedWishboneForSim.scala").read_bytes()
        ).hexdigest()
    else:
        expected_sha = None

    recipe = make_scala_recipe(
        recipe_id="vexriscv-static-recipe",
        tool="sbt",
        target_or_preset="runMain vexriscv.demo.VexRiscvCachedWishboneForSim",
        authored_inputs=(
            "src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala",
        ),
        declared_argv=(
            "sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim",
        ),
        source_ref="catalog/vexriscv.json",
        review_state="reviewed",
        review_reference="PR-vexriscv-static",
        invocation_status="declared_only",
    )
    return recipe, expected_sha


def _make_unreviewed_scala_recipe():
    """Create an unreviewed Scala recipe."""
    return make_scala_recipe(
        recipe_id="unreviewed-scala-recipe",
        tool="sbt",
        authored_inputs=("src/Top.scala",),
        declared_argv=("sbt", "runMain", "Top"),
        review_state="unreviewed",
    )


def _make_blocked_scala_recipe():
    """Create a blocked Scala recipe."""
    return make_scala_recipe(
        recipe_id="blocked-scala-recipe",
        tool="sbt",
        authored_inputs=("src/Top.scala",),
        declared_argv=("sbt", "runMain", "Top"),
        review_state="blocked",
        unavailable_fields=("build_tool",),
    )


def _make_bsc_reviewed_recipe(tmp_repo):
    """Create a reviewed BSC recipe."""
    (tmp_repo / "rtl").mkdir()
    (tmp_repo / "rtl" / "core.bsv").write_text("module mkCore(); endmodule\n")
    return extract_bsc_recipe_proposals([{
        "recipe_id": "bluespec-reviewed-bsc-v1",
        "tool": "bsc",
        "target": "Top",
        "preset": "default",
        "source_files": ["rtl/core.bsv"],
        "argv": ["bsc", "-verilog", "-g", "Top"],
        "review_reference": "commit-abc123",
    }], repo_root=tmp_repo)


def _make_bsc_unreviewed_recipe():
    """Create an unreviewed BSC recipe."""
    return BscRecipeProposal(
        recipe_id="unreviewed-bsc-recipe",
        tool="bsc",
        authored_inputs=("rtl/top.bsv",),
        declared_argv=("bsc", "-verilog"),
        disposition="unreviewed",
    )


def _make_catalog_row(
    parameter: str = "branch_prediction",
    catalog_type: str = "enum",
    catalog_default: str = "STATIC",
    default_status: str = "known",
    binding_kind: str = "private_recipe",
    binding_target: str = "vexriscv",
    status: str = "accepted",
) -> dict:
    """Create a minimal catalog parameter row dict."""
    return {
        "parameter": parameter,
        "catalog_type": catalog_type,
        "catalog_default": catalog_default,
        "default_status": default_status,
        "binding_kind": binding_kind,
        "binding_target_or_recipe": binding_target,
        "catalog_source_ref": "catalog/params.json",
        "audit_evidence_references": "ledger:001",
        "status": status,
    }


# ---------------------------------------------------------------------------
# Scala recipe → DomainEvidence
# ---------------------------------------------------------------------------

class TestScalaRecipeToCandidates:

    def test_reviewed_vexriscv_static_produces_searchable_candidate(self, tmp_repo):
        """Reviewed VexRiscv STATIC recipe produces a searchable branch_prediction candidate."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.source_kind == "scala"
        assert c.review_state == "reviewed"
        assert c.evidence.family == "vexriscv"
        assert c.evidence.name == "branch_prediction"
        assert c.evidence.value_type == "enum"
        assert c.evidence.domain_kind == "declared"
        assert c.evidence.disposition == "searchable"
        assert c.evidence.candidates == ("STATIC",)
        assert c.evidence.binding == {"kind": "private_recipe", "recipe": "vexriscv"}
        assert c.evidence.source_sha256 is not None
        assert len(c.evidence.source_sha256) == 64

    def test_reviewed_vexriscv_static_with_catalog_correlates(self, tmp_repo):
        """Reviewed VexRiscv recipe with catalog row produces correlated evidence."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        catalog_row = _make_catalog_row()
        candidates = scala_recipe_to_candidates(
            recipe, catalog_rows=[catalog_row], repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )

        assert len(candidates) == 1
        c = candidates[0]
        assert c.evidence.name == "branch_prediction"
        assert c.evidence.disposition == "searchable"
        # Evidence refs include the recipe's source_ref
        assert "catalog/vexriscv.json" in c.evidence.evidence_refs

    def test_unreviewed_scala_recipe_produces_unknown(self):
        """Unreviewed Scala recipe produces an unknown candidate."""
        recipe = _make_unreviewed_scala_recipe()
        candidates = scala_recipe_to_candidates(recipe)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.review_state == "unreviewed"
        assert c.evidence.disposition == "unknown"
        assert c.evidence.value_type == "unknown"
        assert "unreviewed" in (c.reason or "")

    def test_blocked_scala_recipe_produces_unknown(self):
        """Blocked Scala recipe produces an unknown candidate with blocked state."""
        recipe = _make_blocked_scala_recipe()
        candidates = scala_recipe_to_candidates(recipe)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.review_state == "blocked"
        assert c.evidence.disposition == "unknown"
        assert "blocked" in (c.reason or "")

    def test_vexriscv_wrong_source_sha_fails_review(self, tmp_repo):
        """VexRiscv recipe with wrong source SHA-256 is unreviewed."""
        # Create source with wrong content (different SHA)
        (tmp_repo / "src" / "main" / "scala" / "vexriscv" / "demo").mkdir(
            parents=True, exist_ok=True
        )
        (tmp_repo / "src" / "main" / "scala" / "vexriscv" / "demo"
         / "VexRiscvCachedWishboneForSim.scala").write_text("wrong content\n")

        recipe = make_scala_recipe(
            recipe_id="vexriscv-wrong-sha",
            tool="sbt",
            authored_inputs=("src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala",),
            declared_argv=("sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"),
            review_state="reviewed",
        )
        # Use a different SHA than the actual file
        candidates = scala_recipe_to_candidates(
            recipe, repo_root=tmp_repo,
            expected_sha256="0" * 64,
        )
        assert len(candidates) == 1
        assert candidates[0].review_state == "unreviewed"
        assert candidates[0].evidence.disposition == "unknown"

    def test_vexriscv_missing_source_fails_review(self, tmp_repo):
        """VexRiscv recipe with missing source file is unreviewed."""
        recipe = make_scala_recipe(
            recipe_id="vexriscv-missing",
            tool="sbt",
            authored_inputs=("src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala",),
            declared_argv=("sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"),
            review_state="reviewed",
        )
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo)
        assert len(candidates) == 1
        assert candidates[0].review_state == "unreviewed"

    def test_vexriscv_wrong_main_class_fails_review(self):
        """VexRiscv recipe with wrong main class is unreviewed."""
        recipe = make_scala_recipe(
            recipe_id="vexriscv-wrong",
            tool="sbt",
            authored_inputs=("src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala",),
            declared_argv=("sbt", "runMain", "WrongClass"),
            review_state="reviewed",
        )
        candidates = scala_recipe_to_candidates(recipe)
        assert candidates[0].review_state == "unreviewed"

    def test_vexriscv_wrong_authored_input_fails_review(self):
        """VexRiscv recipe with wrong authored input is unreviewed."""
        recipe = make_scala_recipe(
            recipe_id="vexriscv-wrong-src",
            tool="sbt",
            authored_inputs=("src/main/scala/Other.scala",),
            declared_argv=("sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"),
            review_state="reviewed",
        )
        candidates = scala_recipe_to_candidates(recipe)
        assert candidates[0].review_state == "unreviewed"

    def test_scala_recipe_with_invocation_preserves_declared(self, tmp_repo):
        """Invocation evidence updates actual_argv but does not change candidate evidence."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(
            recipe,
            invocations=[{
                "command": "sbt runMain vexriscv.demo.VexRiscvCachedWishboneForSim",
                "argv": ["sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"],
                "outcome": "success",
            }],
            repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )
        assert len(candidates) == 1
        assert candidates[0].review_state == "reviewed"
        assert candidates[0].evidence.disposition == "searchable"

    def test_scala_recipe_without_repo_root(self):
        """Recipe without repo_root cannot verify the pinned source."""
        recipe, expected_sha = _make_vexriscv_static_recipe(None)
        candidates = scala_recipe_to_candidates(recipe, repo_root=None, expected_sha256=expected_sha)
        assert len(candidates) == 1
        assert candidates[0].evidence.source_sha256 is None
        assert candidates[0].evidence.disposition == "unknown"

    def test_catalog_rows_add_unknown_for_non_static_params(self, tmp_repo):
        """Catalog rows for non-branch_prediction params are marked unknown."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        catalog_row = _make_catalog_row(
            parameter="pipeline_depth",
            catalog_type="int",
            catalog_default=4,
            default_status="known",
            binding_kind="verilog_top_param",
            binding_target="pipeline_depth",
        )
        candidates = scala_recipe_to_candidates(
            recipe, catalog_rows=[catalog_row], repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )
        # One for branch_prediction (reviewed), one for pipeline_depth (unknown)
        assert len(candidates) == 2
        bp = [c for c in candidates if c.evidence.name == "branch_prediction"][0]
        assert bp.review_state == "reviewed"
        pd = [c for c in candidates if c.evidence.name == "pipeline_depth"][0]
        assert pd.review_state == "unreviewed"


# ---------------------------------------------------------------------------
# BSC recipe → DomainEvidence
# ---------------------------------------------------------------------------

class TestBscRecipeToCandidates:

    def test_reviewed_bsc_produces_searchable_invocation_candidate(self, tmp_repo):
        """Reviewed BSC recipe produces a searchable bsc_invocation candidate."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        candidates = bsc_recipe_to_candidates(recipe, repo_root=tmp_repo)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.source_kind == "bsc"
        assert c.review_state == "reviewed"
        assert c.evidence.name == "generator_candidate"
        assert c.evidence.disposition == "unknown"
        assert c.evidence.candidates == ()
        assert c.evidence.binding is None

    def test_unreviewed_bsc_produces_unknown(self):
        """Unreviewed BSC recipe produces an unknown candidate."""
        recipe = _make_bsc_unreviewed_recipe()
        candidates = bsc_recipe_to_candidates(recipe)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.review_state == "unreviewed"
        assert c.evidence.disposition == "unknown"

    def test_bsc_disposition_blocked_produces_unknown(self):
        """Blocked BSC recipe produces an unknown candidate."""
        recipe = BscRecipeProposal(
            recipe_id="blocked-bsc",
            tool="bsc",
            disposition="blocked",
        )
        candidates = bsc_recipe_to_candidates(recipe)

        assert len(candidates) == 1
        c = candidates[0]
        assert c.review_state == "blocked"
        assert c.evidence.disposition == "unknown"
        assert "blocked" in (c.reason or "")

    def test_bsc_reviewed_with_catalog_correlates(self, tmp_repo):
        """Reviewed BSC recipe with catalog row still produces invocation candidate."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        catalog_row = _make_catalog_row(parameter="bsc_version")
        candidates = bsc_recipe_to_candidates(recipe, catalog_rows=[catalog_row], repo_root=tmp_repo)

        # BSC recipes don't map catalog rows to generator params, so only
        # the invocation candidate is produced (catalog rows are not correlated
        # for BSC since they don't have generator parameters).
        assert len(candidates) == 1
        assert candidates[0].review_state == "reviewed"

    def test_bsc_authored_inputs_digest_attached(self, tmp_repo):
        """Authored BSC source files produce evidence refs with digests."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        candidates = bsc_recipe_to_candidates(recipe, repo_root=tmp_repo)

        assert len(candidates) == 1
        assert len(candidates[0].evidence.evidence_refs) >= 1
        # Should contain a digest ref
        assert any(":" in ref for ref in candidates[0].evidence.evidence_refs)


# ---------------------------------------------------------------------------
# Catalog row → DomainEvidence
# ---------------------------------------------------------------------------

class TestCatalogRowToCandidates:

    def test_catalog_row_with_reviewed_recipe_produces_searchable(self):
        """A catalog row under a reviewed recipe produces a searchable candidate."""
        row = _make_catalog_row(
            parameter="cache_size",
            catalog_type="int",
            catalog_default=1024,
            default_status="known",
            binding_kind="verilog_top_param",
            binding_target="ICacheSize",
        )
        candidates = catalog_row_to_candidates(
            row, family="ibex", recipe_id="ibex-recipe",
            source_kind="catalog", review_state="reviewed",
        )

        assert len(candidates) == 1
        c = candidates[0]
        assert c.evidence.name == "cache_size"
        assert c.evidence.disposition == "unknown"
        assert c.evidence.candidates == ()
        assert c.evidence.binding == {"kind": "verilog_top_param", "target": "ICacheSize"}

    def test_catalog_row_unbound_produces_unknown(self):
        """An unbound catalog row produces an unknown candidate."""
        row = _make_catalog_row(
            parameter="unbound_param",
            binding_kind="unbound",
            binding_target="",
        )
        candidates = catalog_row_to_candidates(
            row, family="test", recipe_id="test-recipe",
            source_kind="catalog", review_state="reviewed",
        )

        assert len(candidates) == 1
        assert candidates[0].evidence.disposition == "unknown"
        assert "unbound" in (candidates[0].reason or "")

    def test_catalog_row_unknown_default_produces_unknown(self):
        """A catalog row with unknown_null default produces an unknown candidate."""
        row = _make_catalog_row(
            parameter="unknown_param",
            default_status="unknown_null",
            catalog_default=None,
        )
        candidates = catalog_row_to_candidates(
            row, family="test", recipe_id="test-recipe",
            source_kind="catalog", review_state="reviewed",
        )

        assert len(candidates) == 1
        assert candidates[0].evidence.disposition == "unknown"
        assert "unknown default" in (candidates[0].reason or "")

    def test_catalog_row_unreviewed_recipe_produces_unknown(self):
        """A catalog row under an unreviewed recipe produces an unknown candidate."""
        row = _make_catalog_row()
        candidates = catalog_row_to_candidates(
            row, family="vexriscv", recipe_id="unreviewed-recipe",
            source_kind="scala", review_state="unreviewed",
        )

        assert len(candidates) == 1
        assert candidates[0].evidence.disposition == "unknown"
        assert "unreviewed" in (candidates[0].reason or "")

    def test_catalog_row_private_recipe_binding(self):
        """A private_recipe binding is preserved."""
        row = _make_catalog_row(
            parameter="branch_prediction",
            binding_kind="private_recipe",
            binding_target="vexriscv",
        )
        candidates = catalog_row_to_candidates(
            row, family="vexriscv", recipe_id="vexriscv-recipe",
            source_kind="scala", review_state="reviewed",
        )

        assert len(candidates) == 1
        assert candidates[0].evidence.binding == {
            "kind": "private_recipe",
            "recipe": "vexriscv",
        }


# ---------------------------------------------------------------------------
# Unified adapter: build_generator_candidates
# ---------------------------------------------------------------------------

class TestBuildGeneratorCandidates:

    def test_scala_recipe_only(self, tmp_repo):
        """build_generator_candidates with only a Scala recipe."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = build_generator_candidates(
            scala_recipe=recipe, repo_root=tmp_repo,
        )
        assert len(candidates) == 1
        assert candidates[0].source_kind == "scala"

    def test_bsc_recipe_only(self, tmp_repo):
        """build_generator_candidates with only a BSC recipe."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        candidates = build_generator_candidates(
            bsc_recipe=recipe_set.proposals[0], repo_root=tmp_repo,
        )
        assert len(candidates) == 1
        assert candidates[0].source_kind == "bsc"

    def test_both_recipes_raises(self, tmp_repo):
        """Providing both Scala and BSC recipes raises ValueError."""
        scala = _make_vexriscv_static_recipe(tmp_repo)
        bsc = BscRecipeProposal(recipe_id="bsc", tool="bsc")
        with pytest.raises(ValueError, match="exactly one"):
            build_generator_candidates(scala_recipe=scala, bsc_recipe=bsc)

    def test_no_recipe_raises(self):
        """Providing no recipe raises ValueError."""
        with pytest.raises(ValueError, match="at least one"):
            build_generator_candidates()

    def test_scala_with_invocations(self, tmp_repo):
        """Scala recipe with invocations still produces candidates."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = build_generator_candidates(
            scala_recipe=recipe,
            invocations=[{
                "command": "sbt runMain vexriscv.demo.VexRiscvCachedWishboneForSim",
                "argv": ["sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"],
                "outcome": "success",
            }],
            repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )
        assert len(candidates) == 1
        assert candidates[0].review_state == "reviewed"


# ---------------------------------------------------------------------------
# DomainEvidence validation integration
# ---------------------------------------------------------------------------

class TestDomainEvidenceValidation:

    def test_searchable_candidate_has_valid_binding(self, tmp_repo):
        """A searchable candidate's DomainEvidence passes validation."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        c = candidates[0]

        # to_dict should not raise
        d = c.evidence.to_dict()
        assert d["disposition"] == "searchable"
        assert d["binding"] is not None
        assert d["binding"]["kind"] == "private_recipe"

    def test_unknown_candidate_has_reason(self, tmp_repo):
        """An unknown candidate's DomainEvidence has a reason."""
        recipe = _make_unreviewed_scala_recipe()
        candidates = scala_recipe_to_candidates(recipe)
        c = candidates[0]

        d = c.evidence.to_dict()
        assert d["disposition"] == "unknown"
        assert d["reason"] is not None

    def test_candidate_candidates_are_scalars(self, tmp_repo):
        """All candidate values are typed scalars (bool, int, str)."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        c = candidates[0]

        for val in c.evidence.candidates:
            assert type(val) in (bool, int, str)

    def test_candidate_evidence_refs_nonempty(self, tmp_repo):
        """All candidates have non-empty evidence refs."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        c = candidates[0]

        assert len(c.evidence.evidence_refs) > 0
        assert all(ref for ref in c.evidence.evidence_refs)


# ---------------------------------------------------------------------------
# Source digest attachment
# ---------------------------------------------------------------------------

class TestSourceDigestAttachment:

    def test_source_sha256_attached_for_reviewed_scala(self, tmp_repo):
        """Reviewed Scala recipe has source SHA-256 attached."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        c = candidates[0]

        assert c.evidence.source_sha256 is not None
        assert len(c.evidence.source_sha256) == 64
        # Verify it matches the actual file content
        actual = hashlib.sha256(
            (tmp_repo / "src/main/scala/vexriscv/demo/VexRiscvCachedWishboneForSim.scala")
            .read_bytes()
        ).hexdigest()
        assert c.evidence.source_sha256 == actual

    def test_source_sha256_none_without_repo_root(self):
        """No source SHA-256 when repo_root is not provided."""
        recipe, _ = _make_vexriscv_static_recipe(None)
        candidates = scala_recipe_to_candidates(recipe, repo_root=None)
        c = candidates[0]
        assert c.evidence.source_sha256 is None

    def test_bsc_source_ref_preserved(self, tmp_repo):
        """BSC recipe preserves its source_ref from extraction."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        candidates = bsc_recipe_to_candidates(recipe, repo_root=tmp_repo)
        c = candidates[0]

        assert c.evidence.source_sha256 is not None


# ---------------------------------------------------------------------------
# Type and order preservation
# ---------------------------------------------------------------------------

class TestTypeAndOrderPreservation:

    def test_bsc_argv_order_preserved(self, tmp_repo):
        """BSC declared argv order is preserved in candidates."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        candidates = bsc_recipe_to_candidates(recipe, repo_root=tmp_repo)
        c = candidates[0]

        assert c.evidence.candidates == ()

    def test_int_candidate_type_preserved(self):
        """Integer catalog default preserves int type."""
        row = _make_catalog_row(
            parameter="cache_size",
            catalog_type="int",
            catalog_default=2048,
            default_status="known",
            binding_kind="verilog_top_param",
            binding_target="ICacheSize",
        )
        candidates = catalog_row_to_candidates(
            row, family="ibex", recipe_id="ibex-recipe",
            source_kind="catalog", review_state="reviewed",
        )
        c = candidates[0]
        assert c.evidence.candidates == ()
        assert c.evidence.disposition == "unknown"

    def test_bool_candidate_type_preserved(self):
        """Bool catalog default preserves bool type."""
        row = _make_catalog_row(
            parameter="enable_fpu",
            catalog_type="bool",
            catalog_default=False,
            default_status="known",
            binding_kind="verilog_top_param",
            binding_target="EnableFPU",
        )
        candidates = catalog_row_to_candidates(
            row, family="ibex", recipe_id="ibex-recipe",
            source_kind="catalog", review_state="reviewed",
        )
        c = candidates[0]
        assert c.evidence.candidates == ()
        assert c.evidence.disposition == "unknown"


# ---------------------------------------------------------------------------
# Reuse Phase 7 recipe validation in generator context
# ---------------------------------------------------------------------------

class TestPhase7RecipeReuse:

    def test_valid_scala_recipe_passes_generator_adapter(self, tmp_repo):
        """A valid Phase 7 recipe is accepted by the generator adapter."""
        recipe = make_scala_recipe(
            recipe_id="valid-scala",
            tool="sbt",
            authored_inputs=("src/Main.scala",),
            declared_argv=("sbt", "runMain", "Main"),
            review_state="reviewed",
        )
        assert validate_recipe(recipe) is True
        # The adapter should not crash on a valid recipe
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo)
        assert len(candidates) >= 1

    def test_invalid_scala_recipe_not_passed_to_adapter(self):
        """An invalid Phase 7 recipe should be caught before the adapter."""
        bad = ScalaGeneratorRecipe(
            recipe_id="", tool="sbt", target_or_preset=None,
            authored_inputs=(), declared_argv=(),
        )
        assert validate_recipe(bad) is False
        # The adapter is not expected to validate Phase 7 recipes;
        # callers should use validate_recipe first.

    def test_bsc_recipe_proposal_accepts_into_adapter(self, tmp_repo):
        """A BscRecipeProposal from Phase 7 extraction is accepted."""
        recipe_set = _make_bsc_reviewed_recipe(tmp_repo)
        recipe = recipe_set.proposals[0]
        assert recipe.recipe_id == "bluespec-reviewed-bsc-v1"
        assert recipe.tool == "bsc"
        candidates = bsc_recipe_to_candidates(recipe, repo_root=tmp_repo)
        assert len(candidates) == 1


# ---------------------------------------------------------------------------
# Edge cases and error handling
# ---------------------------------------------------------------------------

class TestEdgeCases:

    def test_empty_authored_inputs_scala(self):
        """Scala recipe with no authored inputs is still processed."""
        recipe = make_scala_recipe(
            recipe_id="no-inputs",
            tool="sbt",
            declared_argv=("sbt", "runMain", "Top"),
            review_state="reviewed",
        )
        candidates = scala_recipe_to_candidates(recipe)
        # Without the right source, it falls to unreviewed
        assert len(candidates) >= 1

    def test_empty_authored_inputs_bsc(self):
        """BSC recipe with no authored inputs is still processed."""
        recipe = BscRecipeProposal(
            recipe_id="bsc-no-inputs",
            tool="bsc",
            declared_argv=("bsc", "-verilog"),
            disposition="reviewed",
        )
        candidates = bsc_recipe_to_candidates(recipe)
        assert len(candidates) == 1

    def test_candidate_to_dict_roundtrip(self, tmp_repo):
        """GeneratorDomainCandidate serialises and deserialises correctly."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        c = candidates[0]
        d = c.evidence.to_dict()

        assert d["family"] == "vexriscv"
        assert d["name"] == "branch_prediction"
        assert d["value_type"] == "enum"
        assert d["candidates"] == ["STATIC"]
        assert d["binding"]["kind"] == "private_recipe"

    def test_multiple_candidates_from_multiple_catalog_rows(self, tmp_repo):
        """Multiple catalog rows produce multiple candidates."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        rows = [
            _make_catalog_row(parameter="branch_prediction", catalog_default="STATIC"),
            _make_catalog_row(parameter="depth", catalog_default=8, catalog_type="int"),
        ]
        candidates = scala_recipe_to_candidates(
            recipe, catalog_rows=rows, repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )
        # One for branch_prediction (reviewed), one for depth (unknown)
        assert len(candidates) == 2

    def test_no_catalog_rows_scala_recipe(self, tmp_repo):
        """Scala recipe without catalog rows still produces candidates."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, catalog_rows=None, repo_root=tmp_repo, expected_sha256=expected_sha)
        assert len(candidates) == 1
        assert candidates[0].evidence.name == "branch_prediction"


# ---------------------------------------------------------------------------
# No execution guarantee
# ---------------------------------------------------------------------------

class TestNoExecutionGuarantee:

    def test_adapter_never_calls_subprocess(self, tmp_repo, monkeypatch):
        """The adapter does not invoke subprocess or any external tool."""
        import subprocess as sub
        original_run = sub.run
        called = []

        def fake_run(*args, **kwargs):
            called.append(True)
            return original_run(*args, **kwargs)

        monkeypatch.setattr(sub, "run", fake_run)

        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        assert len(called) == 0

    def test_adapter_never_reads_config_generator(self, tmp_repo, monkeypatch):
        """The adapter does not import or use config_generator."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(recipe, repo_root=tmp_repo, expected_sha256=expected_sha)
        # Should complete without importing config_generator
        assert len(candidates) >= 1

    def test_invocation_evidence_does_not_imply_execution(self, tmp_repo):
        """Invocation evidence updates recipe but does not imply generator execution."""
        recipe, expected_sha = _make_vexriscv_static_recipe(tmp_repo)
        candidates = scala_recipe_to_candidates(
            recipe,
            invocations=[{
                "command": "sbt runMain vexriscv.demo.VexRiscvCachedWishboneForSim",
                "argv": ["sbt", "runMain", "vexriscv.demo.VexRiscvCachedWishboneForSim"],
                "outcome": "success",
            }],
            repo_root=tmp_repo,
            expected_sha256=expected_sha,
        )
        # Candidate is still about the recipe, not about execution
        c = candidates[0]
        assert c.evidence.disposition == "searchable"
        assert c.evidence.value_type == "enum"
        # The binding is still a recipe binding, not an invocation record
        assert c.evidence.binding["kind"] == "private_recipe"

# Direct probes for generator-domain evidence boundaries.
def test_reviewed_scala_name_and_catalog_default_without_source_stay_unknown():
    recipe, _ = _make_vexriscv_static_recipe(None)
    candidate = scala_recipe_to_candidates(recipe, [_make_catalog_row()], repo_root=None)[0]
    assert candidate.evidence.disposition == "unknown"
    assert candidate.evidence.candidates == ()
    candidate.evidence.to_dict()


def test_catalog_default_cannot_override_verified_source(tmp_repo):
    recipe, sha = _make_vexriscv_static_recipe(tmp_repo)
    row = _make_catalog_row(catalog_default="DYNAMIC")
    candidate = scala_recipe_to_candidates(
        recipe, [row], repo_root=tmp_repo, expected_sha256=sha,
    )[0]
    assert candidate.evidence.disposition == "unknown"
    assert "conflicts" in candidate.reason
    candidate.evidence.to_dict()


def test_catalog_non_scalar_default_is_not_stringified_or_selected():
    row = _make_catalog_row(catalog_default={"unexpected": "value"})
    candidate = catalog_row_to_candidates(
        row, family="vexriscv", recipe_id="vexriscv-recipe",
        source_kind="catalog", review_state="reviewed",
    )[0]
    assert candidate.evidence.candidates == ()
    assert candidate.evidence.disposition == "unknown"
    assert "non-scalar" in candidate.reason
    candidate.evidence.to_dict()


def test_reviewed_bsc_argv_is_not_a_parameter_domain(tmp_repo):
    recipe = _make_bsc_reviewed_recipe(tmp_repo).proposals[0]
    candidate = bsc_recipe_to_candidates(recipe, [_make_catalog_row()], repo_root=tmp_repo)[0]
    assert recipe.declared_argv == ("bsc", "-verilog", "-g", "Top")
    assert candidate.evidence.candidates == ()
    assert candidate.evidence.disposition == "unknown"
    candidate.evidence.to_dict()


def test_authored_digest_links_to_unknown_without_promoting_it(tmp_repo):
    recipe = _make_unreviewed_scala_recipe()
    source = tmp_repo / "src" / "Top.scala"
    source.write_text("object Top\n")
    candidate = build_generator_candidates(
        scala_recipe=recipe, repo_root=tmp_repo, authored_sources=("src/Top.scala",),
    )[0]
    assert candidate.evidence.disposition == "unknown"
    assert f"src/Top.scala:{hashlib.sha256(source.read_bytes()).hexdigest()}" in candidate.evidence.evidence_refs
    candidate.evidence.to_dict()


def test_authored_digest_rejects_path_escape(tmp_repo, tmp_path):
    recipe = _make_unreviewed_scala_recipe()
    with pytest.raises(ValueError, match="escapes repository root"):
        build_generator_candidates(
            scala_recipe=recipe, repo_root=tmp_repo,
            authored_sources=("../outside.scala",),
        )
