"""FuseSoC preparation evidence reaches a failed HDL report."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import jsonschema

from processor_discover.core.api import CandidateInvocationRecord, CandidateResult
from processor_discover.core.config_generator import generate_processor_config


@dataclass(frozen=True, slots=True, order=False, eq=True)
class _FakePrepResult:
    """Minimal stand-in for PreparationCommandResult used by tests."""
    outcome: str = "failure"
    exit_code: int | None = 7
    output: bytes = b"setup failed\n"
    output_bytes_seen: int = 0
    elapsed_seconds: float = 0.01
    sandbox_started: bool = True
    argv: tuple[str, ...] = ()


_EXPECTED_REPLAY = [
    "fusesoc", "--cores-root", ".", "run", "--setup", "--no-export",
    "--work-root", "__WORKDIR__", "--target", "default", "demo",
]


def _make_fake_run(outcome="failure"):
    """Return a side-effect for run_preparation_command that captures argv."""
    executed_argv: list = []

    def fake_run(
        inner_argv, repo_root, config_root, scratch_root,
        *, timeout_seconds, output_limit_bytes, bwrap_path=None,
    ):
        executed_argv.append(list(inner_argv))
        return _FakePrepResult(
            outcome=outcome,
            exit_code=7 if outcome == "failure" else None,
            output=b"setup failed\n",
            output_bytes_seen=len(b"setup failed\n"),
            elapsed_seconds=0.01,
            sandbox_started=outcome != "blocked",
            argv=("/usr/bin/bwrap", "--", *inner_argv),
        )

    return fake_run, executed_argv


def _simulate(**kwargs):
    lint = CandidateInvocationRecord(
        command="verilator",
        argv=["verilator", "--lint-only", "Top.sv"],
        input_files=["Top.sv"],
        source_files=["Top.sv"],
        raw_log="missing module\n",
        exit_code=1,
        outcome="failure",
    )
    kwargs["context"].candidates.append(CandidateResult(
        top_module="Top",
        files=["Top.sv"],
        status="failure",
        invocations=[lint],
        repo_root=kwargs["repo_root"],
    ))
    return ["Top.sv"], [], "missing module\n", "Top", False


def _run_one(tmp_path, repo_name, outcome="failure"):
    """Run the full pipeline for one repo and return (report, manifest, executed_argv)."""
    fake_run, executed_argv = _make_fake_run(outcome)
    repo = tmp_path / repo_name
    repo.mkdir()
    manifest = repo / "demo.core"
    manifest.write_text(
        "CAPI=2:\n---\nname: demo\n"
        "filesets:\n"
        "  rtl:\n"
        "    file_type: systemVerilogSource\n"
        "    files: [Top.sv]\n"
        "targets:\n"
        "  default:\n"
        "    toplevel: Top\n"
        "    filesets: [rtl]\n"
    )
    (repo / "Top.sv").write_text("module Top; Missing child(); endmodule\n")
    output = tmp_path / "out" / repo_name
    output.mkdir(parents=True)

    with patch(
        "processor_discover.core.config_generator.shutil.which",
        side_effect=lambda cmd: "/usr/bin/fusesoc" if cmd == "fusesoc" else None,
    ):
        with patch(
            "processor_discover.core.config_generator.run_preparation_command",
            side_effect=fake_run,
        ):
            with patch(
                "processor_discover.core.config_generator.interactive_simulate_and_minimize",
                side_effect=_simulate,
            ):
                generate_processor_config(
                    "https://example.invalid/demo",
                    str(output),
                    local_repo=str(repo),
                    core_name="demo",
                    top_module_override="Top",
                    add_to_config=False,
                )

    report_path = output / "discovery" / "demo" / "report.json"
    report = json.loads(report_path.read_text())
    return report, manifest, executed_argv


def test_fusesoc_failure_reaches_report_with_provenance(tmp_path):
    """A failed FuseSoC setup produces one report-level preparation invocation
    with correct fields, and the report provenance digest covers demo.core."""
    report, manifest, executed_argv = _run_one(tmp_path, "demo_repo")

    # No usable candidate config should exist
    assert not (tmp_path / "out" / "demo_repo" / "demo.json").exists()

    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)

    # --- preparation_invocations ---
    preparation = report["preparation_invocations"]
    assert len(preparation) == 1
    prep = preparation[0]
    assert prep["command"] == "fusesoc"
    assert prep["outcome"] == "failure"
    assert prep["exit_code"] == 7
    assert "setup failed" in prep["raw_log"]
    assert prep["input_files"] == ["demo.core"]
    assert prep["source_files"] == ["demo.core"]
    assert prep["argv"] == executed_argv[0]
    assert prep["invocation_index"] == 1
    assert isinstance(prep["elapsed_seconds"], (int, float))
    assert prep["elapsed_seconds"] >= 0

    # --- candidate invocations ---
    candidates = report["candidates"]
    assert len(candidates) == 1
    lint_invocations = candidates[0]["invocations"]
    assert len(lint_invocations) == 1
    lint = lint_invocations[0]
    assert lint["command"] == "verilator"
    assert lint["invocation_index"] == 1
    assert lint["invocation_id"] != prep["invocation_id"]

    # --- provenance ---
    source_digests = report["provenance"]["source_digests"]
    assert "demo.core" in source_digests
    assert source_digests["demo.core"] == sha256(manifest.read_bytes()).hexdigest()


def test_fusesoc_replay_normalized_across_roots(tmp_path):
    """Two separate repo roots with identical .core/RTL produce matching
    replay_argv, replay_fingerprint and invocation_id, while keeping their
    own absolute --cores-root and --work-root in the exact argv."""
    report_a, manifest_a, argv_a = _run_one(tmp_path, "root_alpha")
    report_b, manifest_b, argv_b = _run_one(tmp_path, "root_beta")

    # Identical source bytes → identical source digests
    assert manifest_a.read_bytes() == manifest_b.read_bytes()
    assert report_a["provenance"]["source_digests"] == report_b["provenance"]["source_digests"]

    prep_a = report_a["preparation_invocations"][0]
    prep_b = report_b["preparation_invocations"][0]

    # Each report retains its own absolute --cores-root and temp --work-root
    assert argv_a[0][0] == argv_b[0][0]  # same fusesoc binary path
    assert "--cores-root" in prep_a["argv"]
    assert "--cores-root" in prep_b["argv"]
    cores_a = prep_a["argv"][prep_a["argv"].index("--cores-root") + 1]
    cores_b = prep_b["argv"][prep_b["argv"].index("--cores-root") + 1]
    assert cores_a != cores_b  # different absolute paths
    work_a = prep_a["argv"][prep_a["argv"].index("--work-root") + 1]
    work_b = prep_b["argv"][prep_b["argv"].index("--work-root") + 1]
    assert work_a != work_b  # different temp dirs

    # Both exact argv match the captured subprocess call
    assert prep_a["argv"] == argv_a[0]
    assert prep_b["argv"] == argv_b[0]

    # Normalised replay_argv is identical for both
    assert prep_a["replay_argv"] == _EXPECTED_REPLAY
    assert prep_b["replay_argv"] == _EXPECTED_REPLAY

    # replay_fingerprint and invocation_id match across roots
    assert prep_a["replay_fingerprint"] == prep_b["replay_fingerprint"]
    assert prep_a["invocation_id"] == prep_b["invocation_id"]

    # Ordered invocation_index is stable
    assert prep_a["invocation_index"] == prep_b["invocation_index"] == 1

    # Candidate lint IDs remain independent and stable
    lint_a = report_a["candidates"][0]["invocations"][0]
    lint_b = report_b["candidates"][0]["invocations"][0]
    assert lint_a["invocation_id"] == lint_b["invocation_id"]
    assert lint_a["invocation_id"] != prep_a["invocation_id"]

    # Schema validation and no-usable-config still hold
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report_a, schema)
    jsonschema.validate(report_b, schema)
    assert not (tmp_path / "out" / "root_alpha" / "demo.json").exists()
    assert not (tmp_path / "out" / "root_beta" / "demo.json").exists()


def test_fusesoc_blocked_setup_has_schema_valid_report(tmp_path):
    report, _, executed_argv = _run_one(tmp_path, "blocked_repo", outcome="blocked")
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "report-schema-v1.json").read_text())
    jsonschema.validate(report, schema)
    prep = report["preparation_invocations"]
    assert len(prep) == 1
    assert prep[0]["outcome"] == "blocked"
    assert prep[0]["isolation_mode"] == "blocked"
    assert prep[0]["exit_code"] is None
    assert "sandbox blocked" in prep[0]["reason"]
    assert prep[0]["argv"] == executed_argv[0]
    assert "elapsed_seconds" not in prep[0]
    assert not (tmp_path / "blocked_repo" / ".fusesoc_flist").exists()
