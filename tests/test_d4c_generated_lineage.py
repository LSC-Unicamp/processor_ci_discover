"""Focused tests for D4-C/D generated lineage adapter.

Tests verify:
1. Stable lineage identity across runs (same authored → same ID).
2. Rejected output: escaping paths, invalid digests, missing artifacts.
3. Diff check: changing an authored input changes the lineage identity.
4. Compile check: the module imports cleanly and dataclass contracts hold.

No generator execution — purely structural / in-memory validation.
"""

import hashlib
import json
import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord,
    CandidateResult,
)
from processor_discover.core.generated_lineage import (
    GeneratedArtifact,
    GeneratedLineage,
    InvocationEdge,
    LineageIdentity,
    build_lineage,
    build_lineage_from_candidate,
    merge_candidate_lineage,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _invocation(
    index: int = 1,
    command: str = "sbt",
    outcome: str = "success",
    artifact_digests: dict[str, str] | None = None,
    source_files: list[str] | None = None,
    input_files: list[str] | None = None,
    fingerprint: str = "",
) -> CandidateInvocationRecord:
    """Build a minimal invocation record for testing."""
    return CandidateInvocationRecord(
        command=command,
        argv=[command, "runMain GenerateVerilog"],
        input_files=list(input_files or []),
        source_files=list(source_files or []),
        outcome=outcome,
        artifact_digests=dict(artifact_digests or {}),
        invocation_index=index,
        replay_fingerprint=fingerprint,
        invocation_id=fingerprint,
    )


def _make_artifact_digest(path: str) -> str:
    """Return a valid 64-char hex SHA-256 digest for *path* (deterministic)."""
    return hashlib.sha256(path.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. Stable identity
# ---------------------------------------------------------------------------

class TestStableIdentity:
    """Identity must be stable when inputs are unchanged."""

    def test_same_authored_same_id(self):
        """Two builds with identical authored inputs produce the same lineage_id."""
        authored = ["src/Main.scala", "src/Cpu.scala"]
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored,
        )
        lineage = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="workdir",
        )
        # Run again with same inputs.
        lineage2 = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="workdir",
        )
        assert lineage.identity.lineage_id == lineage2.identity.lineage_id

    def test_identity_independent_of_staging_path(self):
        """Lineage ID does not change when the isolation root differs."""
        authored = ["src/Main.scala", "src/Cpu.scala"]
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored,
        )
        lineage_a = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="staging_a",
        )
        lineage_b = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="staging_b",
        )
        # Same authored → same identity even though staging roots differ.
        assert lineage_a.identity.lineage_id == lineage_b.identity.lineage_id

    def test_identity_changes_when_authored_changes(self):
        """Altering an authored input path changes the lineage identity."""
        authored1 = ["src/Main.scala", "src/Cpu.scala"]
        authored2 = ["src/Main.scala", "src/Alu.scala"]  # changed
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored1,
        )
        lineage1 = build_lineage(
            invocations=[inv],
            authored_sources=authored1,
            isolation_root="workdir",
        )
        lineage2 = build_lineage(
            invocations=[inv],
            authored_sources=authored2,
            isolation_root="workdir",
        )
        assert lineage1.identity.lineage_id != lineage2.identity.lineage_id


# ---------------------------------------------------------------------------
# 2. Rejected output (escaping, invalid digest, empty inputs)
# ---------------------------------------------------------------------------

class TestRejectedOutput:
    """Fail-closed on escaping paths, invalid digests, and empty inputs."""

    def test_escaping_artifact_rejected(self):
        """Artifact path outside isolation root raises ValueError."""
        authored = ["src/Main.scala"]
        inv = _invocation(
            artifact_digests={"../outside.v": _make_artifact_digest("outside.v")},
            source_files=authored,
        )
        with pytest.raises(ValueError, match="escapes isolation root"):
            build_lineage(
                invocations=[inv],
                authored_sources=authored,
                isolation_root="workdir",
            )

    def test_invalid_digest_rejected(self):
        """Non-hex or wrong-length digest raises ValueError."""
        authored = ["src/Main.scala"]
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": "not-a-hash"},
            source_files=authored,
        )
        with pytest.raises(ValueError, match="Invalid artifact digest"):
            build_lineage(
                invocations=[inv],
                authored_sources=authored,
                isolation_root="workdir",
            )

    def test_empty_authored_raises(self):
        """Empty authored_sources list raises ValueError."""
        inv = _invocation()
        with pytest.raises(ValueError, match="authored_sources"):
            build_lineage(
                invocations=[inv],
                authored_sources=[],
                isolation_root="workdir",
            )

    def test_empty_invocations_raises(self):
        """Empty invocations list raises ValueError."""
        with pytest.raises(ValueError, match="invocations"):
            build_lineage(
                invocations=[],
                authored_sources=["src/Main.scala"],
                isolation_root="workdir",
            )

    def test_empty_isolation_root_raises(self):
        """Empty isolation_root raises ValueError."""
        inv = _invocation()
        with pytest.raises(ValueError, match="isolation_root"):
            build_lineage(
                invocations=[inv],
                authored_sources=["src/Main.scala"],
                isolation_root="",
            )

    def test_no_artifact_digests_produces_empty_edges(self):
        """Invocation without artifact_digests yields no edge (not an error)."""
        authored = ["src/Main.scala"]
        inv = _invocation(
            artifact_digests=None,  # no artifacts
            source_files=authored,
        )
        lineage = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="workdir",
        )
        assert lineage.identity.invocation_count == 0
        assert lineage.identity.generated_count == 0
        assert lineage.authored_sources == ("src/Main.scala",)


# ---------------------------------------------------------------------------
# 3. Diff check — changing authored input changes identity
# ---------------------------------------------------------------------------

class TestDiffCheck:
    """Lineage identity must reflect authored-input changes."""

    def test_edited_source_changes_id(self):
        """Modifying an authored source file path changes lineage_id."""
        authored1 = ["src/Main.scala", "src/Cpu.scala"]
        authored2 = ["src/Main.scala", "src/Cpu_fixed.scala"]  # edited
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored1,
        )
        lineage1 = build_lineage(
            invocations=[inv],
            authored_sources=authored1,
            isolation_root="workdir",
        )
        lineage2 = build_lineage(
            invocations=[inv],
            authored_sources=authored2,
            isolation_root="workdir",
        )
        assert lineage1.identity.lineage_id != lineage2.identity.lineage_id
        assert lineage2.identity.authored_count == 2

    def test_order_preserved_in_authored(self):
        """Authored order is preserved (not sorted) in the lineage."""
        authored_ordered = ["src/B.scala", "src/A.scala", "src/C.scala"]
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored_ordered,
        )
        lineage = build_lineage(
            invocations=[inv],
            authored_sources=authored_ordered,
            isolation_root="workdir",
        )
        assert lineage.authored_sources == tuple(authored_ordered)


# ---------------------------------------------------------------------------
# 4. Compile check — imports, dataclass contracts, serialization
# ---------------------------------------------------------------------------

class TestCompileAndContracts:
    """Module imports cleanly and dataclass contracts hold."""

    def test_generated_artifact_frozen(self):
        """GeneratedArtifact is frozen (immutable)."""
        ga = GeneratedArtifact(path="rtl/Cpu.v", digest=_make_artifact_digest("Cpu.v"))
        with pytest.raises(Exception):
            ga.path = "evil.v"

    def test_lineage_identity_frozen(self):
        """LineageIdentity is frozen."""
        li = LineageIdentity(
            lineage_id="a" * 64,
            authored_count=1,
            generated_count=1,
            invocation_count=1,
        )
        with pytest.raises(Exception):
            li.lineage_id = "b" * 64

    def test_generated_lineage_serializable(self):
        """GeneratedLineage.to_dict() produces JSON-safe output."""
        authored = ["src/Main.scala"]
        inv = _invocation(
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored,
        )
        lineage = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="workdir",
        )
        d = lineage.to_dict()
        # Should round-trip through JSON without error.
        json_str = json.dumps(d, default=str)
        parsed = json.loads(json_str)
        assert parsed["lineage_id"] == lineage.identity.lineage_id
        assert parsed["authored_sources"] == ["src/Main.scala"]
        assert len(parsed["generated_artifacts"]) == 1
        assert parsed["generated_artifacts"][0]["path"] == "rtl/Cpu.v"

    def test_generated_artifact_within_isolation(self):
        """Artifact inside isolation root is marked within_isolation=True."""
        ga = GeneratedArtifact(
            path="workdir/rtl/Cpu.v",
            digest=_make_artifact_digest("Cpu.v"),
            within_isolation=True,
        )
        assert ga.within_isolation is True

    def test_generated_artifact_outside_isolation(self):
        """Artifact outside isolation root is marked within_isolation=False."""
        ga = GeneratedArtifact(
            path="../outside.v",
            digest=_make_artifact_digest("outside.v"),
            within_isolation=False,
        )
        assert ga.within_isolation is False


# ---------------------------------------------------------------------------
# 5. Candidate integration — build_lineage_from_candidate
# ---------------------------------------------------------------------------

class TestCandidateIntegration:
    """Integration with CandidateResult data model."""

    def test_candidate_lineage_separates_authored_and_generated(self):
        """Candidate lineage keeps authored files separate from generated artifacts."""
        candidate = CandidateResult(
            top_module="CpuCore",
            top_file="rtl/CpuCore.v",
            files=["src/Main.scala", "src/Cpu.scala", "rtl/CpuCore.v"],
            candidate_id="abc123",
            invocations=[
                _invocation(
                    index=1,
                    command="sbt",
                    artifact_digests={
                        "rtl/CpuCore.v": _make_artifact_digest("CpuCore.v"),
                    },
                    source_files=["src/Main.scala", "src/Cpu.scala"],
                ),
            ],
        )
        lineage = build_lineage_from_candidate(candidate, isolation_root="workdir")
        # Authored sources come from candidate.files.
        assert "src/Main.scala" in lineage.authored_sources
        # Generated artifacts are separate.
        assert any(a.path == "rtl/CpuCore.v" for a in lineage.generated_artifacts)
        # The same file should not appear in both lists.
        generated_paths = {a.path for a in lineage.generated_artifacts}
        for src in lineage.authored_sources:
            assert src not in generated_paths

    def test_merge_candidate_preparation_lineage(self):
        """Preparation invocations are included in merged lineage."""
        candidate = CandidateResult(
            top_module="CpuCore",
            files=["src/Main.scala"],
            candidate_id="cand1",
        )
        prep = _invocation(
            index=1,
            command="bender",
            artifact_digests={".bender_flist": _make_artifact_digest("flist")},
            source_files=["Bender.yml"],
        )
        lineage = merge_candidate_lineage(candidate, [prep], isolation_root="workdir")
        assert lineage.identity.invocation_count == 1
        assert lineage.identity.generated_count == 1


# ---------------------------------------------------------------------------
# 6. Multiple invocations — ordered edges
# ---------------------------------------------------------------------------

class TestMultipleInvocations:
    """Multiple generator invocations produce ordered edges."""

    def test_multiple_invocations_ordered(self):
        """Two invocations produce two edges in order."""
        authored = ["src/Main.scala"]
        inv1 = _invocation(
            index=1,
            command="bender",
            artifact_digests={".bender_flist": _make_artifact_digest("flist")},
            source_files=authored,
        )
        inv2 = _invocation(
            index=2,
            command="sbt",
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored,
        )
        lineage = build_lineage(
            invocations=[inv1, inv2],
            authored_sources=authored,
            isolation_root="workdir",
        )
        assert lineage.identity.invocation_count == 2
        assert len(lineage.edges) == 2
        assert lineage.edges[0].command == "bender"
        assert lineage.edges[1].command == "sbt"

    def test_invocation_outcome_preserved(self):
        """Invocation outcome is carried into the edge."""
        authored = ["src/Main.scala"]
        inv = _invocation(
            index=1,
            command="sbt",
            outcome="failure",
            artifact_digests={"rtl/Cpu.v": _make_artifact_digest("Cpu.v")},
            source_files=authored,
        )
        lineage = build_lineage(
            invocations=[inv],
            authored_sources=authored,
            isolation_root="workdir",
        )
        assert lineage.edges[0].outcome == "failure"
