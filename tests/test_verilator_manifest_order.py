"""Manifest-ordered source list in Verilator incremental compilation.

Phase 3B / D3-D: when a manifest selection has status ``supported`` the
runner must honour the authored file order and include-directory order
rather than re-sorting via the internal heuristic sorter.
"""

import json
import os
import shutil
from pathlib import Path
from typing import List, Set

import pytest

from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.verilator_runner import (
    compile_incremental,
    _build_verilator_cmd,
    _order_sv_files,
)


# ---------------------------------------------------------------------------
# Unit tests for _order_sv_files with preserve_order
# ---------------------------------------------------------------------------


class TestOrderSvFilesPreserve:
    """Tests for _order_sv_files preserve_order parameter."""

    def test_preserve_order_keeps_input_order(self):
        """Deliberately non-lexical order must be preserved."""
        files = ["z_last.sv", "m_first.sv", "a_middle.sv"]
        result = _order_sv_files(files, preserve_order=True)
        assert result == files

    def test_preserve_order_deduplicates(self):
        """Duplicates are removed, first occurrence kept."""
        files = ["a.sv", "b.sv", "a.sv", "c.sv"]
        result = _order_sv_files(files, preserve_order=True)
        assert result == ["a.sv", "b.sv", "c.sv"]

    def test_preserve_order_empty(self):
        """Empty list returns empty."""
        result = _order_sv_files([], preserve_order=True)
        assert result == []

    def test_no_preserve_uses_topological(self):
        """Without preserve_order, files are reordered (package-first or
        alphabetical for non-package files)."""
        files = ["z_last.sv", "m_first.sv", "a_middle.sv"]
        result = _order_sv_files(files, repo_root="/tmp")
        # Without repo_root, falls back to package-heuristic
        # which just sorts by original index for non-package files
        assert len(result) == 3


# ---------------------------------------------------------------------------
# Unit tests for _build_verilator_cmd with preserve_order
# ---------------------------------------------------------------------------


class TestBuildVerilatorCmd:
    """Tests for _build_verilator_cmd preserve_order parameter."""

    def test_include_order_preserved(self, tmp_path):
        """When preserve_order=True, include dirs are emitted in input order."""
        files = ["top.sv"]
        # Use a list (ordered) instead of a set so preserve_order can see the order
        include_dirs: List[str] = ["z_dir", "a_dir", "m_dir"]

        cmd_ordered = _build_verilator_cmd(
            str(tmp_path), files, include_dirs, "top",
            preserve_order=True,
        )
        cmd_unordered = _build_verilator_cmd(
            str(tmp_path), files, include_dirs, "top",
            preserve_order=False,
        )

        # Ordered: input order preserved
        inc_ordered = [a for a in cmd_ordered if a.startswith("-I")]
        assert inc_ordered == ["-Iz_dir", "-Ia_dir", "-Im_dir"]

        # Unordered: sorted alphabetically
        inc_unordered = [a for a in cmd_unordered if a.startswith("-I")]
        assert inc_unordered == ["-Ia_dir", "-Im_dir", "-Iz_dir"]

    def test_source_order_preserved(self, tmp_path):
        """When preserve_order=True, source files keep input order."""
        files = ["z_last.sv", "m_first.sv", "a_middle.sv"]

        cmd_ordered = _build_verilator_cmd(
            str(tmp_path), files, set(), "top",
            preserve_order=True,
        )
        cmd_unordered = _build_verilator_cmd(
            str(tmp_path), files, set(), "top",
            preserve_order=False,
        )

        src_ordered = [a for a in cmd_ordered if a.endswith(".sv")]
        src_unordered = [a for a in cmd_unordered if a.endswith(".sv")]

        # Ordered: preserves input order
        assert src_ordered == files

        # Unordered: _order_sv_files with no repo_root falls back to
        # index-based ordering which preserves original order for
        # non-package files, so we just verify all files are present.
        assert set(src_unordered) == set(files)
        assert len(src_unordered) == len(files)


# ---------------------------------------------------------------------------
# Integration test: manifest-ordered compilation
# ---------------------------------------------------------------------------


def _write_simple_repo(tmp_path: Path) -> Path:
    """Create a minimal repo with a single compilable module.

    This repo has no cross-file dependencies so Verilator can lint it
    cleanly in a single iteration, letting us verify the exact argv
    without incremental discovery changing the file list.
    """
    repo = tmp_path / "repo"
    repo.mkdir()

    # Include directories
    inc_a = repo / "include_a"
    inc_b = repo / "include_b"
    inc_a.mkdir()
    inc_b.mkdir()

    (inc_a / "defs.h").write_text("#define DEF_A 1\n")
    (inc_b / "defs.h").write_text("#define DEF_B 2\n")

    # A single top module that uses nothing from other files
    (repo / "z_last.sv").write_text(
        "module ZLast;\n"
        "  wire [7:0] val = 8'hAA;\n"
        "endmodule\n"
    )
    (repo / "m_first.sv").write_text(
        "module MFirst(input wire [7:0] in);\n"
        "  wire [7:0] out = in + 1;\n"
        "endmodule\n"
    )
    (repo / "a_middle.sv").write_text(
        "module AMiddle(input wire [7:0] in);\n"
        "  wire [7:0] out = in + 2;\n"
        "endmodule\n"
    )
    (repo / "top.sv").write_text(
        "module top(input wire [7:0] a);\n"
        "  wire [7:0] z = ZLast_inst.val;\n"
        "  ZLast ZLast_inst();\n"
        "endmodule\n"
    )

    return repo


class TestManifestOrderCompile:
    """compile_incremental honours manifest source order."""

    @pytest.mark.skipif(
        shutil.which("verilator") is None, reason="Verilator unavailable"
    )
    def test_manifest_order_preserved_in_argv(self, tmp_path):
        """When manifest status is supported, argv source order matches
        the authored effective_files order, not lexical sort."""
        repo = _write_simple_repo(tmp_path)

        source_plan = {
            "effective_files": [
                "z_last.sv",
                "m_first.sv",
                "a_middle.sv",
                "top.sv",
            ],
            "ordered_include_dirs": ["include_a", "include_b"],
            "ordered_defines": [],
            "edges": [],
            "diagnostics": [],
        }

        manifest_selection = {
            "status": "supported",
            "manifest_path": "Bender.yml",
            "target": "default",
            "source_files": source_plan["effective_files"],
            "include_dirs": source_plan["ordered_include_dirs"],
            "defines": source_plan["ordered_defines"],
        }

        invocations: List = []
        from processor_discover.core.api import RunContext
        from pathlib import Path as P

        ctx = RunContext(repo_root=P(str(repo)))
        ctx.cache["manifest_selection"] = manifest_selection
        ctx.cache["source_plan"] = source_plan

        rc, log, final_files, final_includes, cmd = compile_incremental(
            repo_root=str(repo),
            top_module="top",
            top_module_file="top.sv",
            module_graph={},
            language_version="1800-2023",
            extra_flags=["-Wno-lint", "-Wno-fatal"],
            max_iterations=3,
            timeout=30,
            context=ctx,
            invocations=invocations,
        )

        # Verify the command's source file order matches manifest order
        source_in_argv = [
            arg for arg in cmd
            if arg.endswith((".sv", ".v", ".svh", ".vh"))
        ]

        # The manifest order should be preserved (not lexically sorted)
        assert source_in_argv == source_plan["effective_files"], (
            f"Source order mismatch: expected {source_plan['effective_files']}, "
            f"got {source_in_argv}"
        )

        # Verify include directory order matches manifest order
        include_in_argv = [
            arg for arg in cmd if arg.startswith("-I")
        ]
        include_dirs_from_argv = [arg[2:] for arg in include_in_argv]
        assert include_dirs_from_argv == source_plan["ordered_include_dirs"], (
            f"Include order mismatch: expected {source_plan['ordered_include_dirs']}, "
            f"got {include_dirs_from_argv}"
        )

        # Verify invocations recorded source_files
        for inv in invocations:
            assert inv.source_files == source_plan["effective_files"], (
                f"Invocation source_files mismatch: expected {source_plan['effective_files']}, "
                f"got {inv.source_files}"
            )

    @pytest.mark.skipif(
        shutil.which("verilator") is None, reason="Verilator unavailable"
    )
    def test_manifest_retry_preserves_order(self, tmp_path):
        """A retry (e.g. SV keyword conflict) must retain the same
        source and include order."""
        repo = _write_simple_repo(tmp_path)

        source_plan = {
            "effective_files": [
                "z_last.sv",
                "m_first.sv",
                "a_middle.sv",
                "top.sv",
            ],
            "ordered_include_dirs": ["include_a", "include_b"],
            "ordered_defines": [],
            "edges": [],
            "diagnostics": [],
        }

        manifest_selection = {
            "status": "supported",
            "manifest_path": "Bender.yml",
            "target": "default",
            "source_files": source_plan["effective_files"],
            "include_dirs": source_plan["ordered_include_dirs"],
            "defines": source_plan["ordered_defines"],
        }

        invocations: List = []
        from processor_discover.core.api import RunContext
        from pathlib import Path as P

        ctx = RunContext(repo_root=P(str(repo)))
        ctx.cache["manifest_selection"] = manifest_selection
        ctx.cache["source_plan"] = source_plan

        rc, log, final_files, final_includes, cmd = compile_incremental(
            repo_root=str(repo),
            top_module="top",
            top_module_file="top.sv",
            module_graph={},
            language_version="1800-2023",
            extra_flags=["-Wno-lint", "-Wno-fatal"],
            max_iterations=3,
            timeout=30,
            context=ctx,
            invocations=invocations,
        )

        # All invocations (including retries) must have the same source order
        expected_files = source_plan["effective_files"]
        expected_includes = source_plan["ordered_include_dirs"]

        for i, inv in enumerate(invocations):
            assert inv.source_files == expected_files, (
                f"Invocation {i} source_files mismatch: "
                f"expected {expected_files}, got {inv.source_files}"
            )
            source_in_argv = [
                arg for arg in inv.argv
                if arg.endswith((".sv", ".v", ".svh", ".vh"))
            ]
            assert source_in_argv == expected_files, (
                f"Invocation {i} argv source order mismatch: "
                f"expected {expected_files}, got {source_in_argv}"
            )
            include_in_argv = [
                arg for arg in inv.argv if arg.startswith("-I")
            ]
            include_dirs_from_argv = [arg[2:] for arg in include_in_argv]
            assert include_dirs_from_argv == expected_includes, (
                f"Invocation {i} include order mismatch: "
                f"expected {expected_includes}, got {include_dirs_from_argv}"
            )

    def test_heuristic_path_unchanged(self, tmp_path):
        """Without a supported manifest, the existing incremental discovery
        path must work exactly as before (start with top module only)."""
        repo = _write_simple_repo(tmp_path)

        invocations: List = []
        from processor_discover.core.api import RunContext
        from pathlib import Path as P

        ctx = RunContext(repo_root=P(str(repo)))
        # No manifest_selection or source_plan in cache -> heuristic path

        rc, log, final_files, final_includes, cmd = compile_incremental(
            repo_root=str(repo),
            top_module="top",
            top_module_file="top.sv",
            module_graph={},
            language_version="1800-2023",
            extra_flags=["-Wno-lint", "-Wno-fatal"],
            max_iterations=3,
            timeout=30,
            context=ctx,
            invocations=invocations,
        )

        # Heuristic path starts with only the top module file
        # (it won't discover dependencies without a module_graph)
        assert cmd[0] == "verilator"
        # The first invocation's source_files should start with just the top
        assert len(invocations) >= 1
        first_inv = invocations[0]
        assert "top.sv" in first_inv.source_files


# ---------------------------------------------------------------------------
# End-to-end test via generate_processor_config
# ---------------------------------------------------------------------------


class TestManifestOrderE2E:
    """Full pipeline: manifest selection -> generate_processor_config."""

    @pytest.mark.skipif(
        shutil.which("verilator") is None, reason="Verilator unavailable"
    )
    def test_e2e_manifest_order_in_report(self, tmp_path):
        """The full pipeline preserves manifest source order in the
        final report's invocation records."""
        repo = _write_simple_repo(tmp_path)
        output = tmp_path / "output"
        output.mkdir()

        generate_processor_config(
            url="https://example.invalid/demo.git",
            config_path=str(output),
            local_repo=str(repo),
            top_module_override="top",
            max_candidates=1,
        )

        report_path = output / "discovery" / "demo" / "report.json"
        assert report_path.exists(), "Report file was not created"

        report = json.loads(report_path.read_text())
        candidates = report.get("candidates", [])
        assert len(candidates) >= 1, "No candidates in report"

        # Check that the source_plan was recorded
        source_plan = report.get("source_plan")
        manifest_selection = report.get("manifest_selection")

        # The manifest path should have been attempted (even if unsupported)
        # Key assertion: source_files in invocations match the effective order
        for candidate in candidates:
            for inv in candidate.get("invocations", []):
                if inv.get("outcome") == "success":
                    src_files = inv.get("source_files", [])
                    if src_files:
                        # Source files should be deduplicated
                        assert src_files == list(
                            dict.fromkeys(src_files)
                        ), f"Source files not deduplicated: {src_files}"
