"""Focused D4-C/D source-to-generated provenance checks."""

from hashlib import sha256

from processor_discover.core.api import CandidateInvocationRecord
from processor_discover.generation.generated_lineage import build_lineage


def _record(path="Cpu.v", data=b"module Cpu; endmodule", outcome="success"):
    return CandidateInvocationRecord(
        command="sbt runMain Cpu",
        argv=["sbt", "runMain", "Cpu"],
        replay_argv=["sbt", "runMain", "Cpu"],
        source_files=["src/Cpu.scala"],
        artifact_digests={path: sha256(data).hexdigest()} if path else {},
        outcome=outcome,
    )


def _lineage(authored_root, output_root, invocations, expected=("Cpu.v",)):
    return build_lineage(
        authored_root=authored_root,
        isolation_root=output_root,
        authored_sources=["src/Cpu.scala"],
        expected_generated_files=expected,
        invocations=invocations,
        recipe_id="reviewed-chisel-recipe-v1",
    )


def test_content_order_and_staging_independent_identity(tmp_path):
    authored = tmp_path / "authored"
    (authored / "src").mkdir(parents=True)
    source = authored / "src/Cpu.scala"
    source.write_text("class Cpu")
    ids = []
    for name in ("run-a", "run-b"):
        output = tmp_path / name
        output.mkdir()
        (output / "Cpu.v").write_bytes(b"module Cpu; endmodule")
        result = _lineage(authored, output, [_record()])
        assert result.publishable
        assert result.authored_sources[0].path == "src/Cpu.scala"
        assert result.generated_files[0].path == "Cpu.v"
        assert result.edges[0].generated_files == ("Cpu.v",)
        ids.append(result.lineage_id)
    assert ids[0] == ids[1]
    source.write_text("class Cpu2")
    changed = _lineage(authored, tmp_path / "run-a", [_record()])
    assert changed.lineage_id != ids[0]


def test_missing_or_escaping_output_keeps_failed_command_evidence(tmp_path):
    authored = tmp_path / "authored"
    (authored / "src").mkdir(parents=True)
    (authored / "src/Cpu.scala").write_text("class Cpu")
    output = tmp_path / "output"
    output.mkdir()
    failed = _lineage(authored, output, [_record(path="", outcome="failure")])
    assert not failed.publishable
    assert failed.edges[0].outcome == "failure"
    assert failed.edges[0].command == "sbt runMain Cpu"
    assert any("missing generated file" in error for error in failed.errors)
    escaped = _lineage(authored, output, [_record(path="../escape.v")],
                       expected=("../escape.v",))
    assert not escaped.publishable
    assert not escaped.generated_files
    assert any("generated file escapes isolation root: ../escape.v" in error
               for error in escaped.errors)


def test_digest_mismatch_and_symlink_are_untrusted(tmp_path):
    authored = tmp_path / "authored"
    (authored / "src").mkdir(parents=True)
    (authored / "src/Cpu.scala").write_text("class Cpu")
    output = tmp_path / "output"
    output.mkdir()
    (output / "Cpu.v").write_text("different")
    mismatch = _lineage(authored, output, [_record()])
    assert not mismatch.publishable
    assert any("digest mismatch" in error for error in mismatch.errors)
    (output / "Cpu.v").unlink()
    (output / "Cpu.v").symlink_to(authored / "src/Cpu.scala")
    linked = _lineage(authored, output, [_record()])
    assert not linked.publishable
    assert any("generated file Cpu.v" in error for error in linked.errors)


def test_partial_failed_producer_keeps_ordered_verified_output(tmp_path):
    authored = tmp_path / "authored"
    (authored / "src").mkdir(parents=True)
    (authored / "src/Cpu.scala").write_text("class Cpu")
    output = tmp_path / "output"
    output.mkdir()
    first = b"module First; endmodule"
    (output / "First.v").write_bytes(first)
    invocation = _record(path="First.v", data=first, outcome="failure")
    result = _lineage(authored, output, [invocation],
                      expected=("First.v", "Second.v"))
    assert [item.path for item in result.generated_files] == ["First.v"]
    assert result.edges[0].generated_files == ("First.v",)
    assert result.edges[0].outcome == "failure"
    assert not result.publishable
    assert any("missing generated file evidence: Second.v" in error
               for error in result.errors)
