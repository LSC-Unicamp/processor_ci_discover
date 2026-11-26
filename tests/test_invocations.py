"""Focused tests for invocation records: per-candidate isolation, schema validation,
and invocation-id stability."""

import json
import shutil
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.api import (
    CandidateInvocationRecord,
    CandidateResult,
    DiscoveryReport,
    compute_invocation_id,
)
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.core.output import save_discovery_report


# ---------------------------------------------------------------------------
# Real-tool integration: GHDL per-candidate invocations isolation
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    shutil.which("ghdl") is None, reason="GHDL is unavailable"
)
def test_ghdl_each_candidate_gets_own_invocations(tmp_path):
    """Two candidates must not share invocation records — regression for
    defect (1) where ``incremental_compilation`` reused a single list."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Top.vhd").write_text(
        "entity Top is end entity; architecture rtl of Top is begin end;\n"
    )
    (repo / "Bottom.vhd").write_text(
        "entity Bottom is end entity; architecture rtl of Bottom is begin end;\n"
    )
    output = tmp_path / "configs"

    generate_processor_config(
        "https://example.invalid/demo.git",
        str(output),
        local_repo=str(repo),
        top_module_override="Top",
        max_candidates=2,
    )

    report = json.loads(
        (output / "discovery" / "demo" / "report.json").read_text()
    )
    # The requested top and the heuristic fallback should both be present.
    candidates = report["candidates"]
    assert len(candidates) >= 2

    # Every candidate that has invocations must have a non-empty list.
    for c in candidates:
        invs = c.get("invocations", [])
        assert isinstance(invs, list), f"invocations must be a list, got {type(invs)}"

    # No invocation record should appear in more than one candidate.
    all_argv_frozensets = []
    for c in candidates:
        for inv in c.get("invocations", []):
            all_argv_frozensets.append(frozenset(inv["argv"]))

    # If there are duplicates, two candidates share the same record.
    assert len(all_argv_frozensets) == len(set(all_argv_frozensets)), (
        "Invocations lists were shared between candidates"
    )


# ---------------------------------------------------------------------------
# Real-tool integration: Verilator invocations isolation
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    shutil.which("verilator") is None, reason="Verilator is unavailable"
)
def test_verilator_success_preserves_invocations(tmp_path):
    """A successful Verilator candidate should carry a real invocation
    record with at least one entry."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "Top.sv").write_text("module Top; endmodule\n")
    output = tmp_path / "configs"

    generate_processor_config(
        "https://example.invalid/demo.git",
        str(output),
        local_repo=str(repo),
        top_module_override="Top",
        max_candidates=1,
    )

    report = json.loads(
        (output / "discovery" / "demo" / "report.json").read_text()
    )
    candidate = report["candidates"][0]
    invs = candidate.get("invocations", [])
    assert isinstance(invs, list)
    assert len(invs) >= 1  # At least the compile invocation
    # Verify record structure
    rec = invs[0]
    assert rec["command"] == "verilator"
    assert "argv" in rec
    assert "input_files" in rec
    assert "raw_log" in rec
    assert "exit_code" in rec
    assert rec["outcome"] == "success"


# ---------------------------------------------------------------------------
# Schema validation: invocations property
# ---------------------------------------------------------------------------

@pytest.fixture
def schema():
    schema_file = (
        Path(__file__).resolve().parent.parent / "schemas" / "report-schema-v1.json"
    )
    return json.loads(schema_file.read_text())


@pytest.fixture
def jsonschema_mod():
    import jsonschema  # noqa: F401
    return jsonschema


def test_report_with_invocations_validates(schema, jsonschema_mod):
    """A report carrying invocations on a candidate must still validate
    against the draft-07 schema."""
    cid = sha256(b"test-candidate").hexdigest()
    report = {
        "report_schema_version": "1.0",
        "repo_name": "tiny",
        "schema_version": "2.0",
        "candidates": [
            {
                "top_module": "Top",
                "top_file": "top.sv",
                "roles": ["requested"],
                "heuristic_rank": 1,
                "status": "compilation_success",
                "files": ["top.sv"],
                "include_dirs": [],
                "extra_flags": [],
                "parameters": {},
                "build_context": {},
                "compile_command": ["verilator", "--lint-only"],
                "exit_code": 0,
                "errors": [],
                "log_file": None,
                "candidate_id": cid,
                "invocations": [
                    {
                        "command": "verilator",
                        "invocation_id": sha256(b"inv-1").hexdigest(),
                        "argv": ["verilator", "--lint-only", "top.sv"],
                        "input_files": ["top.sv"],
                        "raw_log": "",
                        "exit_code": 0,
                        "outcome": "success",
                        "reason": "Verilator operation succeeded",
                    }
                ],
            }
        ],
        "successful_candidate": None,
        "output_json": None,
        "provenance": {
            "discover_version": "dev",
            "repository_revision": None,
            "repository_dirty": None,
            "tool_versions": {},
        },
    }
    jsonschema_mod.validate(report, schema)


def test_report_missing_invocations_property_still_validates(schema, jsonschema_mod):
    """invocations is optional — omitting it must still validate."""
    cid = sha256(b"test-candidate").hexdigest()
    report = {
        "report_schema_version": "1.0",
        "repo_name": "tiny",
        "schema_version": "2.0",
        "candidates": [
            {
                "top_module": "Top",
                "top_file": "top.sv",
                "roles": ["requested"],
                "heuristic_rank": 1,
                "status": "compilation_success",
                "files": ["top.sv"],
                "include_dirs": [],
                "extra_flags": [],
                "parameters": {},
                "build_context": {},
                "compile_command": ["verilator", "--lint-only"],
                "exit_code": 0,
                "errors": [],
                "log_file": None,
                "candidate_id": cid,
            }
        ],
        "successful_candidate": None,
        "output_json": None,
        "provenance": {
            "discover_version": "dev",
            "repository_revision": None,
            "repository_dirty": None,
            "tool_versions": {},
        },
    }
    jsonschema_mod.validate(report, schema)


def test_generated_report_with_invocations_validates(tmp_path, schema, jsonschema_mod):
    """A full DiscoveryReport with invocations attached must validate."""
    report = DiscoveryReport(
        repo_name="tiny",
        repository_url="https://example.invalid/tiny",
        schema_version="2.0",
        candidates=[
            CandidateResult(
                top_module="Top",
                top_file="top.sv",
                status="compilation_success",
                files=["top.sv"],
                include_dirs=[],
                invocations=[
                    CandidateInvocationRecord(
                        command="verilator",
                        argv=["verilator", "--lint-only"],
                        input_files=["top.sv"],
                        raw_log="",
                        exit_code=0,
                        outcome="success",
                    )
                ],
            )
        ],
        successful_candidate=CandidateResult(
            top_module="Top",
            top_file="top.sv",
            status="compilation_success",
            files=["top.sv"],
            include_dirs=[],
            invocations=[
                CandidateInvocationRecord(
                    command="verilator",
                    argv=["verilator", "--lint-only"],
                    input_files=["top.sv"],
                    raw_log="",
                    exit_code=0,
                    outcome="success",
                )
            ],
        ),
    )
    report.provenance["discover_version"] = "dev"
    report_path = save_discovery_report(report, str(tmp_path), "tiny")

    data = json.loads(Path(report_path).read_text())
    jsonschema_mod.validate(data, schema)


# ---------------------------------------------------------------------------
# Invocation-id stability: temp-workdir strip
# ---------------------------------------------------------------------------

def test_invocation_id_strips_workdir_paths():
    """Different --workdir temp paths must yield the same invocation_id."""
    cmd_base = ["ghdl", "-e", "--std=08"]
    cmd_a = cmd_base + ["--workdir=/tmp/ghdl_work_abc123", "Top"]
    cmd_b = cmd_base + ["--workdir=/tmp/ghdl_work_xyz789", "Top"]

    id_a = compute_invocation_id(
        command="ghdl",
        argv=cmd_a,
        input_files=["top.vhd"],
        raw_log="",
        exit_code=0,
        outcome="success",
    )
    id_b = compute_invocation_id(
        command="ghdl",
        argv=cmd_b,
        input_files=["top.vhd"],
        raw_log="",
        exit_code=0,
        outcome="success",
    )
    assert id_a == id_b


def test_replay_argv_replaces_workdir_placeholder(tmp_path):
    """replay_argv must contain ``__WORKDIR__`` instead of the real path,
    while the exact ``argv`` is preserved."""
    rec = CandidateInvocationRecord(
        command="ghdl",
        argv=["ghdl", "-a", "--std=08", "--workdir=/tmp/ghdl_work_abc123", "top.vhd"],
        input_files=["top.vhd"],
        raw_log="analysis succeeded",
        exit_code=0,
        outcome="success",
    )
    # Exact argv preserved (evidence of what was run)
    assert "--workdir=/tmp/ghdl_work_abc123" in rec.argv
    # replay_argv has placeholder
    assert "--workdir=/tmp/ghdl_work_abc123" not in rec.replay_argv
    assert "--workdir=__WORKDIR__" in rec.replay_argv


@pytest.mark.skipif(shutil.which("ghdl") is None, reason="GHDL is unavailable")
def test_real_ghdl_replay_and_ordered_invocations_across_roots(tmp_path):
    reports = []
    for name in ("first", "second"):
        repo = tmp_path / name / "repo"
        repo.mkdir(parents=True)
        (repo / "CpuCore.vhd").write_text(
            "entity CpuCore is end entity; architecture rtl of CpuCore is begin end architecture;\n"
        )
        output = tmp_path / name / "out"
        generate_processor_config(
            "https://example.invalid/demo.git", str(output),
            local_repo=str(repo), top_module_override="CpuCore", max_candidates=2,
        )
        reports.append(json.loads((output / "discovery/demo/report.json").read_text()))

    for report in reports:
        candidate = report["candidates"][0]
        invocations = candidate["invocations"]
        assert [entry["invocation_index"] for entry in invocations] == [1, 2]
        assert [entry["argv"][1] for entry in invocations] == ["-a", "-e"]
        assert len({entry["invocation_id"] for entry in invocations}) == 2
        for entry in invocations:
            assert "CpuCore.vhd" in entry["input_files"]
            assert "CpuCore.vhd" in entry["source_files"]
            assert any(arg.startswith("--workdir=") and "ghdl_work_" in arg for arg in entry["argv"])
            assert "--workdir=__WORKDIR__" in entry["replay_argv"]
    assert [entry["invocation_id"] for entry in reports[0]["candidates"][0]["invocations"]] == [
        entry["invocation_id"] for entry in reports[1]["candidates"][0]["invocations"]
    ]


def test_invocation_id_stable_for_same_replay_argv():
    """The ID is stable when the *normalized* (replay) argv is the same —
    verification of defect (3) fix via the new replay_argv field."""
    # Two records with the *same* replay_argv must get the same ID
    id_a = compute_invocation_id(
        command="ghdl",
        argv=["ghdl", "--workdir=/tmp/ghdl_work_aaa", "top.vhd"],
        input_files=["top.vhd"],
        raw_log="",
        exit_code=0,
        outcome="success",
    )
    id_b = compute_invocation_id(
        command="ghdl",
        argv=["ghdl", "--workdir=/tmp/ghdl_work_bbb", "top.vhd"],
        input_files=["top.vhd"],
        raw_log="",
        exit_code=0,
        outcome="success",
    )
    # Same normalized form → same ID
    assert id_a == id_b


def test_invocation_id_different_outcome_different_id():
    """Changing outcome must still produce a different ID."""
    id_s = compute_invocation_id(
        "ghdl", ["ghdl", "top.vhd"], ["top.vhd"], "", 0, "success"
    )
    id_f = compute_invocation_id(
        "ghdl", ["ghdl", "top.vhd"], ["top.vhd"], "", 1, "failure"
    )
    assert id_s != id_f


def test_invocation_id_deterministic():
    """Same inputs always produce the same 64-char hex ID."""
    r1 = compute_invocation_id(
        "ghdl", ["ghdl", "top.vhd"], ["top.vhd"], "output", 0, "success"
    )
    r2 = compute_invocation_id(
        "ghdl", ["ghdl", "top.vhd"], ["top.vhd"], "output", 0, "success"
    )
    assert r1 == r2
    assert len(r1) == 64
    assert all(c in "0123456789abcdef" for c in r1)
