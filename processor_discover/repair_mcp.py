"""Optional stdio MCP facade. Every operation crosses the Discover CLI process boundary."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_PROPOSAL = 512 * 1024
MAX_CLI_OUTPUT = 128 * 1024


def create_server(*, report: str, source_root: str, state_dir: str,
                  scratch_root: str | None = None,
                  cli_argv: list[str] | None = None):
    # Import only when the optional server is requested.
    from fastmcp import FastMCP

    source_arg, state_arg = Path(source_root), Path(state_dir)
    if source_arg.is_symlink() or state_arg.is_symlink():
        raise ValueError("source root and state directory must not be symlinks")
    report_path = str(Path(report).resolve(strict=True))
    root = source_arg.resolve(strict=True)
    state = state_arg.resolve(strict=True)
    root_path, state_path = str(root), str(state)
    if (not root.is_dir() or not state.is_dir()
            or state == root or root in state.parents):
        raise ValueError("source root and state directory must exist")
    state_info = state.stat()
    if state_info.st_uid != os.getuid() or state_info.st_mode & 0o077 or state_info.st_mode & 0o700 != 0o700:
        raise ValueError("state directory must be owner-only")
    scratch_path = None
    if scratch_root is not None:
        scratch_arg = Path(scratch_root)
        if scratch_arg.is_symlink():
            raise ValueError("scratch root must not be a symlink")
        scratch = scratch_arg.resolve(strict=True)
        if (not scratch.is_dir() or scratch == root or root in scratch.parents
                or scratch == state or state in scratch.parents or scratch in state.parents):
            raise ValueError("scratch root must be separate from source and state")
        scratch_path = str(scratch)
    prefix = cli_argv or [sys.executable, "-m", "processor_discover.cli"]
    server = FastMCP("ProcessorCI Discover repair assistance")

    def call(operation: str, *, candidate_id: str | None = None,
             invocation_id: str | None = None, path: str | None = None,
             proposal_json: str | None = None) -> str:
        argv = [*prefix, "repair", operation, "--report", report_path,
                "--source-root", root_path, "--state-dir", state_path]
        if operation == "validate" and scratch_path is not None:
            argv.extend(("--scratch-root", scratch_path))
        for flag, value in (("--candidate-id", candidate_id),
                            ("--invocation-id", invocation_id), ("--path", path)):
            if value is not None:
                argv.extend((flag, value))
        temporary = None
        try:
            if proposal_json is not None:
                if len(proposal_json.encode("utf-8")) > MAX_PROPOSAL:
                    raise ValueError("proposal exceeds byte limit")
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state_path,
                                                 prefix="input-", suffix=".json", delete=False) as stream:
                    stream.write(proposal_json)
                    temporary = stream.name
                argv.extend(("--proposal", temporary))
            completed = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                       timeout=130 if operation == "validate" else 20,
                                       check=False)
            if len(completed.stdout) > MAX_CLI_OUTPUT:
                raise ValueError("CLI response exceeds byte limit")
            if completed.returncode not in (0, 2):
                raise RuntimeError("Discover CLI failed")
            return completed.stdout.decode("utf-8")
        finally:
            if temporary is not None:
                os.unlink(temporary)

    @server.tool
    def read_failed_report() -> str:
        """Read bounded identifiers and status for the selected failed Discover report."""
        return call("report")

    @server.tool
    def read_candidate(candidate_id: str) -> str:
        """Read bounded evidence for one candidate in the selected report."""
        return call("candidate", candidate_id=candidate_id)

    @server.tool
    def read_invocation(candidate_id: str, invocation_id: str) -> str:
        """Read bounded evidence for one invocation of a selected candidate."""
        return call("invocation", candidate_id=candidate_id, invocation_id=invocation_id)

    @server.tool
    def read_core_file(path: str) -> str:
        """Read at most 64 KiB of UTF-8 text below the pinned selected core checkout."""
        return call("source", path=path)

    @server.tool
    def propose_repair(proposal_json: str) -> str:
        """Submit one pinned repair-proposal/v1 document."""
        return call("propose", proposal_json=proposal_json)

    @server.tool
    def validate_repair(proposal_json: str) -> str:
        """Run bounded patch or reviewed VeeR recipe validation with host scratch space."""
        return call("validate", proposal_json=proposal_json)

    @server.tool
    def repair_result(proposal_json: str) -> str:
        """Get the submitted proposal's current handoff state."""
        return call("result", proposal_json=proposal_json)

    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Optional Discover repair MCP stdio server")
    parser.add_argument("--report", required=True)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--scratch-root")
    args = parser.parse_args(argv)
    create_server(report=args.report, source_root=args.source_root,
                  state_dir=args.state_dir, scratch_root=args.scratch_root).run(transport="stdio")


if __name__ == "__main__":
    main()
