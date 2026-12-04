"""Focused assembled Phase 6C.2 evidence and host observation boundary."""

import hashlib

import pytest

from processor_discover.core.phase6_tool_assessment import (
    assess_tool_compatibility,
    invocation_digest,
)
from processor_discover.core.phase6_tool_probe import (
    ToolVersionProbeResult,
    ToolVersionProbeResults,
)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_assembled_match_missing_and_unprobed_with_pinned_evidence(tmp_path, monkeypatch):
    java_source = b"// Java 21\npublic class Main {}\n"
    sbt_source = b"sbt.version=1.9.6\n"
    (tmp_path / "Main.java").write_bytes(java_source)
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "build.properties").write_bytes(sbt_source)
    binary = tmp_path / "java"
    binary.write_text('#!/bin/sh\necho \'openjdk version "21"\' >&2\n')
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    failed = {
        "invocation_id": "failed-verilator-1",
        "outcome": "failure",
        "command": "verilator",
        "argv": ["verilator", "--lint-only", "Main.java"],
        "raw_log": "verilator: command not found",
    }
    result = assess_tool_compatibility(
        str(tmp_path),
        {"Main.java": _hash(java_source),
         "project/build.properties": _hash(sbt_source)},
        [failed], {failed["invocation_id"]: invocation_digest(failed)},
        report_invocation_id=failed["invocation_id"],
    )
    rows = {r.tool_name: r for r in result.compatibility.rows}
    assert rows["java"].disposition == "matched"
    assert rows["java"].source_hash == _hash(java_source)
    assert rows["java"].installed_version == "21"
    assert rows["verilator"].disposition == "missing"
    assert rows["verilator"].invocation_id == failed["invocation_id"]
    assert rows["sbt"].disposition == "probe_unknown"
    assert result.compatibility.overall_status == "blocked"
    probes = {p.tool_name: p for p in result.probes.results}
    assert probes["java"].disposition == "installed"
    assert probes["verilator"].disposition == "unavailable"
    assert probes["sbt"].disposition == "unprobed"
    assert probes["sbt"].argv == []
    assert result.to_dict()["compatibility"]["status_counts"] == {
        "matched": 1, "probe_unknown": 1, "missing": 1,
    }


@pytest.mark.parametrize("disposition,version", [
    ("unprobed", None), ("error", None), ("installed", None),
    ("installed", "unparsed version"),
])
def test_inconclusive_probe_never_becomes_missing_or_match(
    tmp_path, monkeypatch, disposition, version,
):
    source = b"// Java 21\nclass Main {}\n"
    (tmp_path / "Main.java").write_bytes(source)

    def fake_probe(names):
        assert names == ["java"]
        return ToolVersionProbeResults([ToolVersionProbeResult(
            "java", version, disposition, [] if disposition == "unprobed" else ["java", "-version"],
            "", _hash(b""), "inconclusive host observation",
        )])

    monkeypatch.setattr(
        "processor_discover.core.phase6_tool_assessment.probe_installed_tool_versions",
        fake_probe,
    )
    result = assess_tool_compatibility(
        str(tmp_path), {"Main.java": _hash(source)}, [], {},
    )
    assert result.compatibility.overall_status == "unknown"
    assert result.compatibility.rows[0].disposition == "probe_unknown"
    assert result.compatibility.blocked_rows == []


def test_launched_probe_failure_is_unknown_not_missing(tmp_path, monkeypatch):
    source = b"// Java 21\nclass Main {}\n"
    (tmp_path / "Main.java").write_bytes(source)
    binary = tmp_path / "java"
    binary.write_text("#!/bin/sh\nexit 127\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    result = assess_tool_compatibility(
        str(tmp_path), {"Main.java": _hash(source)}, [], {},
    )
    assert result.probes.results[0].disposition == "error"
    assert result.compatibility.rows[0].disposition == "probe_unknown"
    assert result.compatibility.overall_status == "unknown"


def test_wrong_source_or_invocation_pin_rejected_before_probe(tmp_path, monkeypatch):
    source = b"// Java 21\nclass Main {}\n"
    (tmp_path / "Main.java").write_bytes(source)
    monkeypatch.setattr(
        "processor_discover.core.phase6_tool_assessment.probe_installed_tool_versions",
        lambda names: pytest.fail("untrusted evidence reached host probe"),
    )
    with pytest.raises(ValueError, match="differs from its bounded pin"):
        assess_tool_compatibility(str(tmp_path), {"Main.java": _hash(b"other")}, [], {})
    invocation = {"invocation_id": "i1", "outcome": "failure", "command": "java"}
    with pytest.raises(ValueError, match="differs from its pin"):
        assess_tool_compatibility(
            str(tmp_path), {}, [invocation], {"i1": _hash(b"other")},
        )


def test_successful_invocation_cannot_be_accepted_as_failed_evidence(tmp_path):
    invocation = {"invocation_id": "i1", "outcome": "success", "command": "java"}
    with pytest.raises(ValueError, match="failed outcome"):
        assess_tool_compatibility(
            str(tmp_path), {}, [invocation], {"i1": invocation_digest(invocation)},
        )
