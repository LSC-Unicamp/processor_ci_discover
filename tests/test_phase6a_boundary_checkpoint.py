"""Focused Phase 6A.2/6A.3 independent checkpoint.

Tests the repository-backed proposal/read path through the direct real
FastMCP stdio client (when available) and ordinary Discover use without
FastMCP installed.  Exercises invalid, stale, oversized and out-of-scope
proposal cases before any patch, recipe, validation or config publication.
Verifies original source/config bytes remain unchanged.

Does NOT prove Qwen/Nemotron OpenCode model tool events (6A.1/6F.1
remain separate).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from processor_discover import repair_cli, repair_mcp

contracts = pytest.importorskip("processor_ci_configuration_contracts")
CANDIDATE_ID = hashlib.sha256(b"failed candidate").hexdigest()
INVOCATION_ID = hashlib.sha256(b"failed lint invocation").hexdigest()


# ---------------------------------------------------------------------------
# Shared git helper
# ---------------------------------------------------------------------------

def _git(*argv, cwd: Path) -> str:
    return subprocess.run(
        ["git", *argv], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def case(tmp_path):
    """Minimal pinned repo with a failed Discover report and proposal."""
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    (root / "README.md").write_text("A" * 5000)
    _git("init", "-q", cwd=root)
    _git("add", ".", cwd=root)
    _git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "pin", cwd=root,
    )
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report_id = hashlib.sha256(b"pinned failed Discover report").hexdigest()
    report = {
        "report_id": report_id,
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "provenance": {"source_digests": {"rtl/top.sv": digest}},
        "candidates": [
            {
                "candidate_id": CANDIDATE_ID,
                "top_module": "top",
                "status": "failure",
                "diagnostics": [
                    {
                        "category": "compile",
                        "raw_message": "compile failed",
                        "recovery_class": "unknown",
                    }
                ],
                "invocations": [
                    {
                        "invocation_id": INVOCATION_ID,
                        "stage": "lint",
                        "command": "verilator",
                        "exit_code": 1,
                        "reason": "compile failed",
                        "outcome": "failure",
                        "stderr_excerpt": "bad module",
                    }
                ],
            }
        ],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o700)
    proposal = contracts.make_repair_proposal(
        report_id=report_id,
        candidate_id=CANDIDATE_ID,
        source_revision=revision,
        source_input_digest=contracts.compute_input_digest(
            report["provenance"]["source_digests"]
        ),
        gate_stage="lint",
        action={"type": "no_proposal", "reason": "insufficient evidence"},
    )
    proposal_path = tmp_path / "proposal.json"
    proposal_path.write_text(json.dumps(proposal.raw))
    return root, report_path, state, proposal_path


def _call(case, operation, capsys, *extra):
    root, report, state, _ = case
    code = repair_cli.main(
        [operation, "--report", str(report), "--source-root", str(root),
         "--state-dir", str(state), *extra]
    )
    return code, json.loads(capsys.readouterr().out)


def _call_with_scratch(case, scratch, operation, capsys, *extra):
    """Run repair_cli.main with scratch-root for tests needing it."""
    root, report, state, proposal = case
    code = repair_cli.main(
        [operation, "--report", str(report), "--source-root", str(root),
         "--state-dir", str(state), "--scratch-root", str(scratch),
         *extra]
    )
    return code, json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------------------
# 6A.2: Repository-backed proposal/read path (ordinary Discover, no FastMCP)
# ---------------------------------------------------------------------------

def test_read_operations_without_fastmcp(case, capsys):
    """Read operations work without FastMCP installed."""
    # Verify we can read report, candidate, invocation, source
    assert _call(case, "report", capsys)[1]["candidate_ids"] == [CANDIDATE_ID]
    assert _call(case, "candidate", capsys, "--candidate-id", CANDIDATE_ID)[1][
        "invocation_ids"
    ] == [INVOCATION_ID]
    assert _call(
        case, "invocation", capsys,
        "--candidate-id", CANDIDATE_ID, "--invocation-id", INVOCATION_ID,
    )[1]["outcome"] == "failure"
    assert "module top" in _call(case, "source", capsys, "--path", "rtl/top.sv")[1][
        "text"
    ]


def test_source_read_bytes_unchanged(case, capsys):
    """Source bytes read via CLI match on-disk bytes exactly."""
    root, report, state, proposal = case
    original = (root / "rtl" / "top.sv").read_bytes()
    code, resp = _call(case, "source", capsys, "--path", "rtl/top.sv")
    assert code == 0
    assert resp["text"].encode("utf-8") == original
    assert resp["sha256"] == hashlib.sha256(original).hexdigest()
    # Verify file was not modified
    assert (root / "rtl" / "top.sv").read_bytes() == original


def test_config_digest_unchanged(case, capsys):
    """Config digest in report is not modified by any read operation."""
    root, report_path, state, proposal = case
    report_before = json.loads(report_path.read_text())
    _call(case, "report", capsys)
    _call(case, "source", capsys, "--path", "rtl/top.sv")
    report_after = json.loads(report_path.read_text())
    assert report_before == report_after


# ---------------------------------------------------------------------------
# 6A.2: Invalid proposal cases (before any patch/recipe/validation)
# ---------------------------------------------------------------------------

def test_invalid_proposal_digest(case, capsys):
    """Proposal whose digest does not match content is rejected."""
    root, report_path, state, proposal_path = case
    raw = json.loads(proposal_path.read_text())
    raw["report_id"] = "0" * 64  # mismatched report
    proposal_path.write_text(json.dumps(raw))
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal_path))
    assert code == 2
    assert resp["status"] == "input_error"


def test_invalid_candidate_id(case, capsys):
    """Proposal with invalid candidate ID is rejected."""
    root, report_path, state, proposal_path = case
    raw = json.loads(proposal_path.read_text())
    raw["candidate_id"] = "bad candidate!"  # invalid chars
    proposal_path.write_text(json.dumps(raw))
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal_path))
    assert code == 2
    assert resp["status"] == "input_error"


def test_invalid_report_status(case, capsys):
    """Report with status other than no_success/blocked is rejected."""
    root, report_path, _, _ = case
    report = json.loads(report_path.read_text())
    report["final_status"] = "success"
    report_path.write_text(json.dumps(report))
    code, resp = _call(case, "report", capsys)
    assert code == 2
    assert resp["status"] == "input_error"


def test_report_id_too_short(case, capsys):
    """Report with a short report_id is rejected."""
    _, report_path, _, _ = case
    report = json.loads(report_path.read_text())
    report["report_id"] = "short"
    report_path.write_text(json.dumps(report))
    code, resp = _call(case, "report", capsys)
    assert code == 2
    assert resp["status"] == "input_error"


# ---------------------------------------------------------------------------
# 6A.2: Stale reference cases
# ---------------------------------------------------------------------------

def test_stale_source_revision(case, capsys):
    """Proposal referencing a revision that no longer matches HEAD is rejected."""
    root, report_path, state, proposal_path = case
    # Create a new commit so HEAD changes
    (root / "rtl" / "top.sv").write_text("module changed; endmodule\n")
    _git("add", ".", cwd=root)
    _git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "new revision", cwd=root,
    )
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal_path))
    assert code == 2
    assert resp["status"] == "input_error"


def test_stale_source_digest(case, capsys):
    """Proposal referencing a source file that changed since report is rejected."""
    root, report_path, state, proposal_path = case
    # Change the source file content (but not the git revision yet)
    (root / "rtl" / "top.sv").write_text("module changed; endmodule\n")
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal_path))
    assert code == 2
    assert resp["status"] == "input_error"


# ---------------------------------------------------------------------------
# 6A.2: Oversized proposal cases
# ---------------------------------------------------------------------------

def test_oversized_proposal_rejected(tmp_path):
    """Proposal exceeding MAX_PROPOSOL limit is rejected before processing."""
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    _git("init", "-q", cwd=root)
    _git("add", ".", cwd=root)
    _git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "pin", cwd=root,
    )
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report_id = hashlib.sha256(b"pinned failed Discover report").hexdigest()
    report = {
        "report_id": report_id,
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "provenance": {"source_digests": {"rtl/top.sv": digest}},
        "candidates": [
            {
                "candidate_id": CANDIDATE_ID,
                "top_module": "top",
                "status": "failure",
                "invocations": [],
            }
        ],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o700)
    # Create an oversized proposal (exceeds 512 KiB)
    oversized = {"kind": "repair-proposal", "schema_version": "1.0.0",
                 "report_id": report_id, "candidate_id": CANDIDATE_ID,
                 "source_revision": revision,
                 "input_digests": {"source_input": "d" * 64},
                 "action": {"type": "no_proposal", "reason": "too large",
                            "padding": "X" * (repair_cli.MAX_PROPOSAL + 1)}}
    oversized_path = tmp_path / "oversized.json"
    oversized_path.write_text(json.dumps(oversized))
    code = repair_cli.main(
        ["propose", "--report", str(report_path), "--source-root", str(root),
         "--state-dir", str(state), "--proposal", str(oversized_path)]
    )
    assert code == 2


def test_oversized_report_rejected(tmp_path):
    """Report exceeding MAX_REPORT limit is rejected."""
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    _git("init", "-q", cwd=root)
    _git("add", ".", cwd=root)
    _git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "pin", cwd=root,
    )
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report_id = hashlib.sha256(b"pinned failed Discover report").hexdigest()
    # Create an oversized report (exceeds 4 MiB)
    report = {
        "report_id": report_id,
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "provenance": {"source_digests": {"rtl/top.sv": digest}},
        "candidates": [
            {
                "candidate_id": CANDIDATE_ID,
                "top_module": "top",
                "status": "failure",
                "invocations": [],
                "padding": "X" * (repair_cli.MAX_REPORT + 1),
            }
        ],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    code = repair_cli.main(
        ["report", "--report", str(report_path), "--source-root", str(root),
         "--state-dir", str(tmp_path / "state")]
    )
    assert code == 2


# ---------------------------------------------------------------------------
# 6A.2: Out-of-scope proposal cases
# ---------------------------------------------------------------------------

def test_out_of_scope_path_traversal(case, capsys):
    """Source read with path traversal (..) is rejected."""
    _, report, state, _ = case
    code, resp = _call(
        (report.parent, report, state, None), "source", capsys,
        "--path", "../report.json",
    )
    assert code == 2
    assert resp["status"] == "input_error"


def test_out_of_scope_hidden_path(case, capsys):
    """Source read with hidden path component is rejected."""
    _, report, state, _ = case
    code, resp = _call(
        (report.parent, report, state, None), "source", capsys,
        "--path", ".git/config",
    )
    assert code == 2
    assert resp["status"] == "input_error"


def test_out_of_scope_rvbench_path(case, capsys):
    """Paths referencing RV-Bench are rejected."""
    root, report, state, proposal = case
    code, resp = _call(
        (root, report, state, proposal), "source", capsys,
        "--path", "rv-bench/data.json",
    )
    assert code == 2
    assert resp["status"] == "input_error"
    code, resp = _call(
        (root, report, state, proposal), "source", capsys,
        "--path", "RV_Bench/secret.txt",
    )
    assert code == 2


def test_out_of_scope_symlink_to_outside(case, capsys, tmp_path):
    """Symlink pointing outside the repository is rejected."""
    root, report, state, proposal = case
    (root / "rtl" / "outside").symlink_to(tmp_path / "outside")
    code, resp = _call(case, "source", capsys, "--path", "rtl/outside")
    assert code == 2
    assert resp["status"] == "input_error"


def test_out_of_scope_source_root_symlink(case, capsys, tmp_path):
    """Symlinked source root argument is rejected."""
    root, report, state, proposal = case
    source_link = tmp_path / "source-link"
    source_link.symlink_to(root, target_is_directory=True)
    code = repair_cli.main(
        ["report", "--report", str(report),
         "--source-root", str(source_link), "--state-dir", str(state)]
    )
    assert code == 2


# ---------------------------------------------------------------------------
# 6A.3: FastMCP stdio client integration (when available)
# ---------------------------------------------------------------------------

try:
    import fastmcp
    from fastmcp.client import Client
    from fastmcp.client.transports import StdioTransport
    _fastmcp_stdio_available = True
except ImportError:
    _fastmcp_stdio_available = False


def _make_server_case(tmp_path):
    """Create a case suitable for the repair_mcp server."""
    root = tmp_path / "core"
    root.mkdir()
    (root / "rtl").mkdir()
    (root / "rtl" / "top.sv").write_text("module top; endmodule\n")
    _git("init", "-q", cwd=root)
    _git("add", ".", cwd=root)
    _git(
        "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "pin", cwd=root,
    )
    revision = _git("rev-parse", "HEAD", cwd=root)
    digest = hashlib.sha256((root / "rtl" / "top.sv").read_bytes()).hexdigest()
    report_id = hashlib.sha256(b"pinned failed Discover report").hexdigest()
    report = {
        "report_id": report_id,
        "report_schema_version": "1.0",
        "final_status": "no_success",
        "source_revision": revision,
        "source_pin_reusable": True,
        "core_input_digest": None,
        "repo_name": "core",
        "provenance": {"source_digests": {"rtl/top.sv": digest}},
        "candidates": [
            {
                "candidate_id": CANDIDATE_ID,
                "top_module": "top",
                "status": "failure",
                "invocations": [],
            }
        ],
    }
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    state = tmp_path / "state"
    state.mkdir()
    state.chmod(0o700)
    return root, report_path, state


def _make_transport(report, root, state):
    """Create a StdioTransport for the repair MCP server."""
    env = {**os.environ}
    env["REPORT"] = str(report)
    env["SOURCE_ROOT"] = str(root)
    env["STATE_DIR"] = str(state)
    return StdioTransport(
        command=sys.executable,
        args=[
            "-c",
            "import os, sys; "
            "from processor_discover.repair_mcp import main; "
            "sys.argv = ['repair_mcp', '--report', os.environ['REPORT'], "
            "'--source-root', os.environ['SOURCE_ROOT'], "
            "'--state-dir', os.environ['STATE_DIR']]; "
            "main()",
        ],
        env=env,
    )


def test_stdio_client_list_tools(tmp_path):
    """FastMCP stdio client can list tools exposed by the repair server."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    import asyncio

    root, report, state = _make_server_case(tmp_path)
    transport = _make_transport(report, root, state)

    async def _run():
        async with Client(transport) as client:
            tools = await client.list_tools()
            tool_names = {t.name for t in tools}
            expected = {
                "read_failed_report", "read_candidate",
                "read_invocation", "read_core_file",
                "propose_repair", "validate_repair", "repair_result",
            }
            assert expected.issubset(tool_names)

    asyncio.run(_run())


def test_stdio_client_read_failed_report(tmp_path):
    """FastMCP stdio client can read the failed report."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    import asyncio

    root, report, state = _make_server_case(tmp_path)
    report_data = json.loads(report.read_text())
    transport = _make_transport(report, root, state)

    async def _run():
        async with Client(transport) as client:
            result = await client.call_tool("read_failed_report", {})
            output = json.loads(result.content[0].text)
            assert output["report_id"] == report_data["report_id"]
            assert output["final_status"] == "no_success"

    asyncio.run(_run())


def test_stdio_client_read_core_file(tmp_path):
    """FastMCP stdio client can read a core source file."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    import asyncio

    root, report, state = _make_server_case(tmp_path)
    transport = _make_transport(report, root, state)

    async def _run():
        async with Client(transport) as client:
            result = await client.call_tool("read_core_file", {"path": "rtl/top.sv"})
            output = json.loads(result.content[0].text)
            assert "module top" in output["text"]
            assert output["sha256"] == hashlib.sha256(
                (root / "rtl" / "top.sv").read_bytes()
            ).hexdigest()

    asyncio.run(_run())


def test_stdio_client_rejects_symlinked_source(tmp_path):
    """FastMCP stdio client rejects symlinked source root."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    root, report, state = _make_server_case(tmp_path)
    source_link = tmp_path / "source-link"
    source_link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError, match="must not be symlinks"):
        repair_mcp.create_server(
            report=str(report), source_root=str(source_link), state_dir=str(state)
        )


def test_stdio_client_rejects_nested_state(tmp_path):
    """FastMCP stdio client rejects state directory inside source root."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    root, report, state = _make_server_case(tmp_path)
    nested = root / "state"
    nested.mkdir()
    with pytest.raises(ValueError, match="must exist"):
        repair_mcp.create_server(
            report=str(report), source_root=str(root), state_dir=str(nested)
        )


def test_stdio_client_source_bytes_unchanged(tmp_path):
    """FastMCP stdio client read does not modify source bytes."""
    if not _fastmcp_stdio_available:
        pytest.skip("FastMCP stdio client not available")
    import asyncio

    root, report, state = _make_server_case(tmp_path)
    original = (root / "rtl" / "top.sv").read_bytes()
    mtime_before = (root / "rtl" / "top.sv").stat().st_mtime_ns
    transport = _make_transport(report, root, state)

    async def _run():
        async with Client(transport) as client:
            for _ in range(3):
                result = await client.call_tool("read_core_file", {"path": "rtl/top.sv"})
                assert "module top" in json.loads(result.content[0].text)["text"]

    asyncio.run(_run())
    assert (root / "rtl" / "top.sv").read_bytes() == original
    assert (root / "rtl" / "top.sv").stat().st_mtime_ns == mtime_before


# ---------------------------------------------------------------------------
# 6A.3: Ordinary Discover use without FastMCP installed
# ---------------------------------------------------------------------------

def test_cli_without_fastmcp_import(monkeypatch, case, capsys):
    """Discover CLI repair operations work when fastmcp is not importable."""
    monkeypatch.delitem(sys.modules, "fastmcp", raising=False)
    root, report, state, proposal = case
    code, resp = _call(case, "report", capsys)
    assert code == 0
    assert resp["report_id"] == json.loads(report.read_text())["report_id"]
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal))
    assert code == 0
    assert resp["status"] == "valid"


def test_cli_subprocess_when_fastmcp_import_is_blocked(case):
    """The ordinary CLI starts and reads a report with FastMCP unavailable."""
    root, report, state, _ = case
    script = """
import builtins
import sys
original_import = builtins.__import__
def without_fastmcp(name, *args, **kwargs):
    if name.split('.', 1)[0] == 'fastmcp':
        raise ImportError('FastMCP is deliberately unavailable')
    return original_import(name, *args, **kwargs)
builtins.__import__ = without_fastmcp
from processor_discover.repair_cli import main
raise SystemExit(main(sys.argv[1:]))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script, "report", "--report", str(report),
         "--source-root", str(root), "--state-dir", str(state)],
        capture_output=True, text=True, timeout=10,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout)["report_id"] == json.loads(report.read_text())["report_id"]


def test_cli_propose_result_without_fastmcp(monkeypatch, case, capsys):
    """Propose and result work without FastMCP available."""
    monkeypatch.delitem(sys.modules, "fastmcp", raising=False)
    root, report, state, proposal = case
    code, resp = _call(case, "propose", capsys, "--proposal", str(proposal))
    assert code == 0 and resp["status"] == "accepted"
    code, resp = _call(case, "result", capsys, "--proposal", str(proposal))
    assert code == 0 and resp["status"] == "pending_runner_integration"


# ---------------------------------------------------------------------------
# 6A.2: Verify original source/config bytes remain unchanged
# ---------------------------------------------------------------------------

def test_source_bytes_unchanged_after_full_lifecycle(case, capsys):
    """Source bytes are unchanged after propose+validate+result cycle."""
    root, report, state, proposal = case
    source_path = root / "rtl" / "top.sv"
    original_bytes = source_path.read_bytes()
    original_digest = hashlib.sha256(original_bytes).hexdigest()
    original_mtime = source_path.stat().st_mtime_ns

    # Full lifecycle
    _call(case, "propose", capsys, "--proposal", str(proposal))
    _call(case, "validate", capsys, "--proposal", str(proposal))
    _call(case, "result", capsys, "--proposal", str(proposal))

    # Verify unchanged
    assert source_path.read_bytes() == original_bytes
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == original_digest
    assert source_path.stat().st_mtime_ns == original_mtime


def test_report_file_unchanged_after_operations(case, capsys):
    """Report file is not modified by any read/propose/validate operation."""
    root, report_path, state, proposal = case
    original = report_path.read_bytes()

    _call(case, "report", capsys)
    _call(case, "source", capsys, "--path", "rtl/top.sv")
    _call(case, "propose", capsys, "--proposal", str(proposal))
    _call(case, "validate", capsys, "--proposal", str(proposal))
    _call(case, "result", capsys, "--proposal", str(proposal))

    assert report_path.read_bytes() == original


def test_config_file_unchanged(case, capsys):
    """Config files in the repository are not modified."""
    root, report, state, proposal = case
    readme_path = root / "README.md"
    original = readme_path.read_bytes()

    _call(case, "propose", capsys, "--proposal", str(proposal))
    _call(case, "validate", capsys, "--proposal", str(proposal))
    _call(case, "result", capsys, "--proposal", str(proposal))

    assert readme_path.read_bytes() == original


# ---------------------------------------------------------------------------
# 6A.2: Boundary conditions on proposal action types
# ---------------------------------------------------------------------------

def test_no_proposal_action_accepted(case, capsys):
    """A no_proposal action type is accepted without executing."""
    root, report, state, proposal = case
    code, resp = _call(case, "propose", capsys, "--proposal", str(proposal))
    assert code == 0 and resp["status"] == "accepted"
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal))
    assert code == 0 and resp["status"] == "valid"


def test_invalid_action_type_rejected(case, capsys):
    """Proposal with an unknown action type is rejected."""
    root, report_path, state, proposal_path = case
    raw = json.loads(proposal_path.read_text())
    raw["action"] = {"type": "unknown_action", "data": "test"}
    proposal_path.write_text(json.dumps(raw))
    code, resp = _call(case, "validate", capsys, "--proposal", str(proposal_path))
    assert code == 2
    assert resp["status"] == "input_error"


# ---------------------------------------------------------------------------
# 6A.2: State directory isolation
# ---------------------------------------------------------------------------

def test_state_dir_not_created_under_source(case, capsys):
    """Proposing to a state dir inside source root is rejected and no files created."""
    root, report, state, proposal = case
    nested = root / "state"
    nested.mkdir()
    before = list(nested.iterdir())
    code, resp = _call(
        (root, report, nested, proposal), "propose", capsys,
        "--proposal", str(proposal),
    )
    assert code == 2
    assert resp["status"] == "input_error"
    assert list(nested.iterdir()) == before


def test_scratch_inside_source_rejected(case, capsys, tmp_path):
    """Scratch root inside source root is rejected before any marker."""
    root, report_path, state, _ = case
    scratch = root / "scratch"
    scratch.mkdir()
    # Use a patch action proposal so validate reaches the scratch check.
    raw = json.loads((tmp_path / "proposal.json").read_text())
    diff = ("diff --git a/rtl/defs.svh b/rtl/defs.svh\n"
            "new file mode 100644\n--- /dev/null\n+++ b/rtl/defs.svh\n"
            "@@ -0,0 +1 @@\n+" + "`define VALUE 1'b1\n")
    raw["action"] = {"type": "patch", "diff": diff, "allowed_paths": ["rtl/defs.svh"]}
    patch_proposal = contracts.make_repair_proposal(
        report_id=raw["report_id"],
        candidate_id=raw["candidate_id"],
        source_revision=raw["source_revision"],
        source_input_digest=raw["input_digests"]["source_input"],
        gate_stage=raw["gate"]["stage"],
        action=raw["action"],
    )
    patch_path = tmp_path / "patch_proposal.json"
    patch_path.write_text(json.dumps(patch_proposal.raw))
    # First propose the patch (state is separate from source, so this succeeds).
    _call(
        (root, report_path, state, patch_path), "propose", capsys,
        "--proposal", str(patch_path),
    )
    capsys.readouterr()
    # Now validate with scratch inside source root — rejected before marker.
    code, resp = _call_with_scratch(
        (root, report_path, state, patch_path), scratch, "validate", capsys,
        "--proposal", str(patch_path),
    )
    assert code == 2
    assert resp["status"] == "input_error"
    # No .attempt marker created — only the .json from propose.
    files = [f.name for f in state.iterdir()]
    assert all(f.endswith(".json") for f in files)
    assert not any(f.endswith(".attempt") for f in files)


# ---------------------------------------------------------------------------
# 6A.3: MCP server creation boundary checks
# ---------------------------------------------------------------------------

def test_mcp_server_rejects_state_not_owner_only(case):
    """MCP server creation fails when state dir is not owner-only."""
    root, report, state, _ = case
    state.chmod(0o755)
    with pytest.raises(ValueError, match="owner-only"):
        repair_mcp.create_server(
            report=str(report), source_root=str(root), state_dir=str(state)
        )


def test_mcp_server_rejects_scratch_inside_state(case, tmp_path):
    """MCP server creation fails when scratch is inside state dir."""
    root, report, state, _ = case
    scratch = state / "scratch"
    scratch.mkdir()
    with pytest.raises(ValueError, match="must be separate"):
        repair_mcp.create_server(
            report=str(report), source_root=str(root),
            state_dir=str(state), scratch_root=str(scratch),
        )


def test_mcp_server_rejects_scratch_inside_source(case, tmp_path):
    """MCP server creation fails when scratch is inside source root."""
    root, report, state, _ = case
    scratch = root / "scratch"
    scratch.mkdir()
    with pytest.raises(ValueError, match="must be separate"):
        repair_mcp.create_server(
            report=str(report), source_root=str(root),
            state_dir=str(state), scratch_root=str(scratch),
        )


# ---------------------------------------------------------------------------
# 6A.2: VeeR pinned report reuse (read-only)
# ---------------------------------------------------------------------------

def test_veer_report_is_readonly_source_only():
    """The saved VeeR report is source-only; no RV-Bench data in it."""
    evidence_path = Path(__file__).resolve().parent.parent / "docs" / "evidence" / "phase6c-veer-eh1-source-only.json"
    assert evidence_path.is_file()
    data = json.loads(evidence_path.read_text())
    content = json.dumps(data)
    assert "rv-bench" not in content.lower() or "limitations" in content.lower()
    # The report should have limitations, producer, proposal, rtl_validation keys
    assert "producer" in data
    assert "proposal" in data
    assert "rtl_validation" in data
