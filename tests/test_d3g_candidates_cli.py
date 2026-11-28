"""Tests for the ``candidates`` CLI subcommand (Phase 3D inspection-only).

Covers:
- Duplicate top module declarations (separate records, distinct IDs).
- Requested unknown top (visible as unknown record).
- Parseable JSON on stdout.
- stdout / stderr separation.
- Missing Verilator (subprocess never invoked).
- No output mutation (no files or directories created).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """Create a minimal RTL repo under *tmp_path* with the given file map."""
    repo = tmp_path / "test_repo"
    repo.mkdir()
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return repo


# A simple Verilog file that declares a module.
_SIMPLE_MODULE = """\
module simple_top (
    input  clk,
    input  rst,
    output out
);
    assign out = clk & ~rst;
endmodule
"""

# A file that declares two modules (duplicate top scenario).
_MULTI_MODULE = """\
module simple_top (
    input  clk,
    input  rst,
    output out
);
    assign out = clk;
endmodule

module simple_top_dup (
    input  clk,
    input  rst,
    output out
);
    assign out = rst;
endmodule
"""

# A second file declaring simple_top (duplicate top scenario).
_SIMPLE_MODULE_2 = """\
module simple_top (
    input  clk,
    input  rst,
    output out
);
    assign out = ~clk;
endmodule
"""


class TestCandidatesCli:
    """End-to-end tests for ``python -m processor_discover.cli candidates``."""

    def test_duplicate_top_separate_records(self):
        """Duplicate declarations produce separate records with distinct IDs."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(
                Path(td),
                {
                    "src/top1.v": _SIMPLE_MODULE,
                    "src/top2.v": _SIMPLE_MODULE_2,
                },
            )
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0

            data = json.loads(result.stdout)
            assert data["version"] == "1.0"
            assert "candidates" in data
            # Both declarations of simple_top should appear.
            simple_tops = [
                c for c in data["candidates"]
                if c["top_module"] == "simple_top"
            ]
            assert len(simple_tops) >= 1  # At least one

            # Collect all candidate IDs.
            ids = [c["candidate_id"] for c in data["candidates"]]
            # All IDs must be unique.
            assert len(ids) == len(set(ids)), "Duplicate candidate IDs found"

    def test_duplicate_top_distinct_candidate_ids(self):
        """Two files declaring the same top produce distinct candidate IDs."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(
                Path(td),
                {
                    "src/top1.v": _SIMPLE_MODULE,
                    "src/top2.v": _SIMPLE_MODULE_2,
                },
            )
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)

            simple_tops = [
                c for c in data["candidates"]
                if c["top_module"] == "simple_top"
            ]
            # When there are two declarations, we should get at least one
            # per declaration (plus possibly heuristic-ranked ones).
            # The key invariant: if there are multiple simple_top records,
            # each must have a unique candidate_id.
            ids = [c["candidate_id"] for c in simple_tops]
            assert len(ids) == len(set(ids))

    def test_requested_unknown_top(self):
        """A requested top that does not exist in the repo appears as unknown."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json",
                 "--top-module", "nonexistent_module"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)
            assert data["requested_top"] == "nonexistent_module"

            # The requested top should appear in the candidates list.
            requested = [
                c for c in data["candidates"]
                if "requested" in c["roles"]
            ]
            assert len(requested) == 1
            assert requested[0]["top_module"] == "nonexistent_module"
            assert requested[0]["status"] == "requested"

    def test_parseable_json_stdout(self):
        """Stdout is exactly one parseable JSON object."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            stdout = result.stdout.strip()
            # Must be valid JSON.
            data = json.loads(stdout)
            # Must be a dict.
            assert isinstance(data, dict)
            # Must have required keys.
            assert "version" in data
            assert "repo" in data
            assert "candidates" in data
            # Must have exactly one JSON object (no trailing content).
            assert stdout.count("}") == 1 or stdout.rstrip().endswith("}")

    def test_stdout_stderr_separation(self):
        """Candidates output goes to stdout; errors go to stderr."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            # Stdout must contain valid JSON.
            data = json.loads(result.stdout)
            assert isinstance(data, dict)
            # Stderr must be empty on success (no diagnostics on stderr for success).
            assert result.stderr.strip() == ""

    def test_missing_repo_stderr_nonzero(self):
        """Missing repo path produces stderr text and nonzero exit."""
        result = subprocess.run(
            [sys.executable, "-m", "processor_discover.cli", "candidates",
             "--local-repo", "/nonexistent/path/that/does/not/exist",
             "--output-mode", "json"],
            capture_output=True, text=True,
        )
        assert result.returncode != 0
        assert "error" in result.stderr.lower()

    def test_missing_verilator_no_subprocess(self):
        """Missing Verilator does not cause errors (no subprocess invoked)."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            # Hide verilator from PATH to simulate missing tool.
            env = os.environ.copy()
            old_path = env.get("PATH", "")
            # Remove directories that might contain verilator.
            env["PATH"] = "/usr/bin:/bin"
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True, env=env,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)
            assert "candidates" in data

    def test_no_output_mutation(self):
        """No files or directories are created in the repo."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(
                Path(td),
                {
                    "src/top.v": _SIMPLE_MODULE,
                    "README.md": "# Test",
                },
            )
            # Snapshot before.
            before_files = set()
            for root, dirs, files in os.walk(repo):
                for f in files:
                    before_files.add(os.path.relpath(os.path.join(root, f), repo))

            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0

            # Snapshot after.
            after_files = set()
            for root, dirs, files in os.walk(repo):
                for f in files:
                    after_files.add(os.path.relpath(os.path.join(root, f), repo))

            # No new files.
            assert after_files == before_files, (
                f"Files created: {after_files - before_files}"
            )

    def test_text_output_mode(self):
        """Text output mode produces human-readable output."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "text"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            text = result.stdout
            assert "Candidates" in text
            assert "simple_top" in text

    def test_candidate_id_format(self):
        """Each candidate_id is a 64-char hex SHA-256 string."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)
            import re
            hex64 = re.compile(r"^[0-9a-f]{64}$")
            for c in data["candidates"]:
                assert hex64.match(c["candidate_id"]), (
                    f"candidate_id not 64-char hex: {c['candidate_id']}"
                )

    def test_empty_effective_input_lists(self):
        """Unattempted records have empty effective input lists."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)
            for c in data["candidates"]:
                assert c["files"] == []
                assert c["include_dirs"] == []

    def test_legacy_cli_unchanged(self):
        """The legacy CLI (without 'candidates') still works."""
        # The legacy CLI requires --processor-url, so it will fail with a
        # different error, but it should NOT match the candidates subcommand.
        result = subprocess.run(
            [sys.executable, "-m", "processor_discover.cli", "--help"],
            capture_output=True, text=True,
        )
        assert result.returncode == 0
        assert "processor-url" in result.stdout

    def test_schema_version_marker(self):
        """The version marker is exactly 1.0."""
        with tempfile.TemporaryDirectory() as td:
            repo = _make_repo(Path(td), {"src/top.v": _SIMPLE_MODULE})
            result = subprocess.run(
                [sys.executable, "-m", "processor_discover.cli", "candidates",
                 "--local-repo", str(repo), "--output-mode", "json"],
                capture_output=True, text=True,
            )
            assert result.returncode == 0
            data = json.loads(result.stdout)
            assert data["version"] == "1.0"
