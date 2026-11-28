"""Focused tests for D3-D VHDL package order at GHDL execution.

Tests that ``compile_incremental`` consumes the accepted
``source_plan`` from ``RunContext.cache`` before the first
``-a`` (analyze) command, and that manifest-selected plans
operate in strict mode (no file addition on failure).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

from processor_discover.runners.ghdl_runner import (
    _build_plan_file_list,
    _collect_transitive_prerequisites,
    _resolve_top_entity_file,
    compile_incremental,
)
from processor_discover.core.api import RunContext


# ---------------------------------------------------------------------------
# Unit tests for source-plan helper functions
# ---------------------------------------------------------------------------


class TestHelperFunctions:
    """Pure-function tests for the source-plan helpers."""

    def test_resolve_top_entity_file_found(self):
        plan = {"effective_files": ["rtl/util_pkg.vhd", "rtl/adder.vhd"]}
        result = _resolve_top_entity_file("rtl/adder.vhd", plan)
        assert result == "rtl/adder.vhd"

    def test_resolve_top_entity_file_not_in_plan(self):
        plan = {"effective_files": ["rtl/util_pkg.vhd", "rtl/adder.vhd"]}
        result = _resolve_top_entity_file("rtl/other.vhd", plan)
        assert result is None

    def test_resolve_top_entity_file_empty_plan(self):
        plan: dict = {}
        result = _resolve_top_entity_file("rtl/adder.vhd", plan)
        assert result is None

    def test_collect_transitive_prerequisites_single(self):
        top = "rtl/adder.vhd"
        effective = ["rtl/util_pkg.vhd", "rtl/adder.vhd"]
        edges = [{"prerequisite": "rtl/util_pkg.vhd", "consumer": "rtl/adder.vhd",
                   "kind": "vhdl_package_use", "evidence": ""}]
        result = _collect_transitive_prerequisites(top, effective, edges)
        assert result == {"rtl/adder.vhd", "rtl/util_pkg.vhd"}

    def test_collect_transitive_prerequisites_chain(self):
        top = "rtl/top.vhd"
        effective = ["rtl/base.vhd", "rtl/mid.vhd", "rtl/top.vhd"]
        edges = [
            {"prerequisite": "rtl/base.vhd", "consumer": "rtl/mid.vhd",
             "kind": "vhdl_package_use", "evidence": ""},
            {"prerequisite": "rtl/mid.vhd", "consumer": "rtl/top.vhd",
             "kind": "vhdl_package_use", "evidence": ""},
        ]
        result = _collect_transitive_prerequisites(top, effective, edges)
        assert result == {"rtl/base.vhd", "rtl/mid.vhd", "rtl/top.vhd"}

    def test_collect_transitive_prerequisites_no_edges(self):
        top = "rtl/top.vhd"
        effective = ["rtl/top.vhd"]
        result = _collect_transitive_prerequisites(top, effective, [])
        assert result == {"rtl/top.vhd"}

    def test_build_plan_file_list_manifest_strict(self):
        plan = {
            "effective_files": ["rtl/a.vhd", "rtl/b.vhd", "rtl/top.vhd"],
            "edges": [],
        }
        files, strict = _build_plan_file_list("rtl/top.vhd", plan, has_dependency_target=True)
        assert files == ["rtl/a.vhd", "rtl/b.vhd", "rtl/top.vhd"]
        assert strict is True

    def test_build_plan_file_list_heuristic(self):
        plan = {
            "effective_files": ["rtl/util_pkg.vhd", "rtl/adder.vhd"],
            "edges": [{"prerequisite": "rtl/util_pkg.vhd", "consumer": "rtl/adder.vhd",
                       "kind": "vhdl_package_use", "evidence": ""}],
        }
        files, strict = _build_plan_file_list("rtl/adder.vhd", plan, has_dependency_target=False)
        assert files == ["rtl/util_pkg.vhd", "rtl/adder.vhd"]
        assert strict is False

    def test_build_plan_file_list_no_plan(self):
        files, strict = _build_plan_file_list("rtl/top.vhd", {}, False)
        assert files == []
        assert strict is False

    def test_build_plan_file_list_no_edges_heuristic(self):
        """No edges means only the top entity is selected."""
        plan = {"effective_files": ["rtl/top.vhd", "rtl/other.vhd"], "edges": []}
        files, strict = _build_plan_file_list("rtl/top.vhd", plan, False)
        assert files == ["rtl/top.vhd"]
        assert strict is False


# ---------------------------------------------------------------------------
# Integration tests for compile_incremental with source_plan
# ---------------------------------------------------------------------------


def _make_vhdl_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """Create a minimal VHDL repo at *tmp_path / "repo"* with *files*."""
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)
    return root


def _make_source_plan_record(
    effective_files: list[str],
    edges: list[dict] | None = None,
) -> dict:
    """Build a source_plan dict matching the shape stored in RunContext.cache."""
    return {
        "effective_files": effective_files,
        "edges": edges or [],
        "diagnostics": [],
        "ordered_include_dirs": [],
        "ordered_defines": [],
    }


def _mock_ghdl_success(cmd: list[str], *args, **kwargs) -> tuple[int, str]:
    """Return a successful GHDL response."""
    invocations = kwargs.get("invocations")
    source_files = kwargs.get("source_files") or []
    if invocations is not None:
        from processor_discover.core.api import CandidateInvocationRecord
        invocations.append(CandidateInvocationRecord(
            command="ghdl", argv=list(cmd), replay_argv=list(cmd),
            input_files=list(source_files), source_files=list(source_files),
            include_dirs=[], raw_log="Analysis succeeded\n",
            exit_code=0, outcome="success", reason="GHDL operation succeeded",
        ))
    return 0, "Analysis succeeded\n"


def _mock_ghdl_failure(cmd: list[str], *args, **kwargs) -> tuple[int, str]:
    """Return a GHDL failure simulating a missing package."""
    invocations = kwargs.get("invocations")
    source_files = kwargs.get("source_files") or []
    if invocations is not None:
        from processor_discover.core.api import CandidateInvocationRecord
        invocations.append(CandidateInvocationRecord(
            command="ghdl", argv=list(cmd), replay_argv=list(cmd),
            input_files=list(source_files), source_files=list(source_files),
            include_dirs=[], raw_log='rtl/adder.vhd:5:10:error: unit "util_pkg" not found in library "work"\n',
            exit_code=1, outcome="failure", reason="GHDL exited with code 1",
        ))
    return 1, (
        'rtl/adder.vhd:5:10:error: unit "util_pkg" not found in library "work"\n'
    )


def _mock_ghdl_entity_only(cmd: list[str], *args, **kwargs) -> tuple[int, str]:
    """Return a GHDL failure simulating a missing entity (not a package)."""
    invocations = kwargs.get("invocations")
    source_files = kwargs.get("source_files") or []
    if invocations is not None:
        from processor_discover.core.api import CandidateInvocationRecord
        invocations.append(CandidateInvocationRecord(
            command="ghdl", argv=list(cmd), replay_argv=list(cmd),
            input_files=list(source_files), source_files=list(source_files),
            include_dirs=[], raw_log='rtl/inst.vhd:10:5:error: unit "missing_top" not found in library "work"\n',
            exit_code=1, outcome="failure", reason="GHDL exited with code 1",
        ))
    return 1, (
        'rtl/inst.vhd:10:5:error: unit "missing_top" not found in library "work"\n'
    )


# ---------------------------------------------------------------------------
# Test 1 — Heuristic plan: package before entity on first analyze argv
# ---------------------------------------------------------------------------


def test_heuristic_plan_first_analyze_has_package_before_entity(tmp_path: Path):
    """The first GHDL ``-a`` argv must list the package file before the
    entity file, with no prior entity-only analyze attempt.

    The heuristic source_plan carries the edge ``util_pkg -> adder``;
    ``compile_incremental`` should build the initial file list from the
    top entity plus its transitive prerequisites in effective_files order,
    then invoke GHDL with that ordered list as the first ``-a`` argv.
    """
    files = {
        "rtl/util_pkg.vhd": (
            "package util_pkg is\n"
            "  function add(a : integer) return integer;\n"
            "end package;\n"
        ),
        "rtl/adder.vhd": (
            "use work.util_pkg.all;\n"
            "entity adder is port (a, b : integer);\n"
            "end entity;\n"
        ),
    }
    repo_root = _make_vhdl_repo(tmp_path, files)

    # Build the heuristic source_plan (no dependency_target)
    source_plan = _make_source_plan_record(
        effective_files=["rtl/util_pkg.vhd", "rtl/adder.vhd"],
        edges=[
            {
                "prerequisite": "rtl/util_pkg.vhd",
                "consumer": "rtl/adder.vhd",
                "kind": "vhdl_package_use",
                "evidence": "'util_pkg' declared in rtl/util_pkg.vhd, "
                            "imported/used in rtl/adder.vhd",
            }
        ],
    )

    context = MagicMock(spec=RunContext)
    context.cache = {"source_plan": source_plan}
    context.dependency_target = None  # heuristic, not manifest
    context.maximize_attempts = 3
    context.command_timeout = lambda t: t
    context.deadline = None
    context.note_invocation = MagicMock(return_value=False)

    invocations: list = []

    with patch("processor_discover.runners.ghdl_runner._run", _mock_ghdl_success):
        rc, log, final_files, _include_dirs, last_cmd = compile_incremental(
            repo_root=str(repo_root),
            repo_name="testrepo",
            top_entity="adder",
            top_entity_file="rtl/adder.vhd",
            modules=[("adder", str(repo_root / "rtl" / "adder.vhd"))],
            ghdl_extra_flags=["-frelaxed"],
            max_iterations=3,
            context=context,
            invocations=invocations,
        )

    assert rc == 0, f"Expected success, got: {log}"

    # The first invocation must have package before entity in argv
    first_inv = invocations[0]
    first_argv = first_inv.argv
    assert first_argv[0] == "ghdl", f"Expected ghdl command, got {first_argv}"
    assert "-a" in first_argv, f"Expected -a flag in argv, got {first_argv}"

    # Find the file arguments (after -a and flags)
    file_args = [a for a in first_argv if a.endswith(".vhd")]
    assert len(file_args) == 2, (
        f"Expected 2 file args in first argv, got {file_args} from {first_argv}"
    )

    pkg_idx = file_args.index("rtl/util_pkg.vhd")
    ent_idx = file_args.index("rtl/adder.vhd")
    assert pkg_idx < ent_idx, (
        f"Package must precede entity in first argv: {file_args}"
    )

    # Verify no prior entity-only analyze: the first argv has both files
    assert len(file_args) > 1, (
        "First argv must not be entity-only; plan should have provided package too"
    )


# ---------------------------------------------------------------------------
# Test 2 — Manifest plan: authored order preserved, no file addition on failure
# ---------------------------------------------------------------------------


def test_manifest_plan_authored_order_preserved_on_failure(tmp_path: Path):
    """When a supported manifest is selected (``dependency_target`` set),
    the full authored VHDL source list is used in its order.  A failure
    must NOT add unrelated files or reorder the requested target.
    """
    files = {
        "rtl/common.vhd": "entity common is end entity;\n",
        "rtl/top.vhd": "entity top is end entity;\n",
    }
    repo_root = _make_vhdl_repo(tmp_path, files)

    # Manifest plan: full authored list, dependency_target set
    source_plan = _make_source_plan_record(
        effective_files=["rtl/common.vhd", "rtl/top.vhd"],
        edges=[],  # manifest order is trusted
    )

    context = MagicMock(spec=RunContext)
    context.cache = {"source_plan": source_plan}
    context.dependency_target = "sim"  # explicit manifest target
    context.maximize_attempts = 3
    context.command_timeout = lambda t: t
    context.deadline = None
    context.note_invocation = MagicMock(return_value=False)

    invocations: list = []

    # Simulate a failure (e.g., elaboration error)
    call_count = [0]

    def _mock_fail(cmd, *args, **kwargs):
        call_count[0] += 1
        # _mock_ghdl_failure already records invocations
        return _mock_ghdl_failure(cmd, *args, **kwargs)

    with patch("processor_discover.runners.ghdl_runner._run", _mock_fail):
        rc, log, final_files, _include_dirs, last_cmd = compile_incremental(
            repo_root=str(repo_root),
            repo_name="testrepo",
            top_entity="top",
            top_entity_file="rtl/top.vhd",
            modules=[
                ("common", str(repo_root / "rtl" / "common.vhd")),
                ("top", str(repo_root / "rtl" / "top.vhd")),
            ],
            ghdl_extra_flags=["-frelaxed"],
            max_iterations=5,
            context=context,
            invocations=invocations,
        )

    # In strict mode, the failure should be reported without adding files
    assert rc != 0, "Expected failure in strict mode"

    # Only one analyze attempt should have been made (no retry with added files)
    analyze_invocations = [
        inv for inv in invocations
        if inv.argv and inv.argv[0] == "ghdl" and "-a" in inv.argv
    ]
    assert len(analyze_invocations) == 1, (
        f"Expected exactly 1 analyze in strict mode, got {len(analyze_invocations)}"
    )

    # The first argv must match the manifest order (common before top)
    first_argv = analyze_invocations[0].argv
    file_args = [a for a in first_argv if a.endswith(".vhd")]
    assert file_args == ["rtl/common.vhd", "rtl/top.vhd"], (
        f"Manifest order must be preserved: {file_args}"
    )

    # final_files should still be the manifest list (no files added)
    assert final_files == ["rtl/common.vhd", "rtl/top.vhd"], (
        f"final_files must match manifest order, got {final_files}"
    )


# ---------------------------------------------------------------------------
# Test 3 — Fallback when no usable plan
# ---------------------------------------------------------------------------


def test_fallback_incremental_behavior_without_plan(tmp_path: Path):
    """When no usable source_plan exists, the current incremental
    behaviour is preserved: start with the top entity only, discover
    dependencies through error parsing, and add files incrementally.
    """
    files = {
        "rtl/util_pkg.vhd": (
            "package util_pkg is\n"
            "  function add(a : integer) return integer;\n"
            "end package;\n"
        ),
        "rtl/adder.vhd": (
            "use work.util_pkg.all;\n"
            "entity adder is port (a, b : integer);\n"
            "end entity;\n"
        ),
    }
    repo_root = _make_vhdl_repo(tmp_path, files)

    # No source_plan in context
    context = MagicMock(spec=RunContext)
    context.cache = {}  # no source_plan
    context.dependency_target = None
    context.maximize_attempts = 5
    context.command_timeout = lambda t: t
    context.deadline = None
    context.note_invocation = MagicMock(return_value=False)

    invocations: list = []

    # Simulate: first call fails (missing package), second call succeeds
    # after the runner discovers and adds the package
    call_count = [0]

    def _mock_incremental(cmd, *args, **kwargs):
        call_count[0] += 1
        invocations = kwargs.get("invocations")
        source_files = kwargs.get("source_files") or []
        if invocations is not None:
            from processor_discover.core.api import CandidateInvocationRecord
            file_args = [a for a in cmd if a.endswith(".vhd")]
            raw_log = (
                'rtl/adder.vhd:5:10:error: unit "util_pkg" not found in library "work"\n'
                if call_count[0] == 1
                else "Analysis succeeded\n"
            )
            outcome = "failure" if call_count[0] == 1 else "success"
            invocations.append(CandidateInvocationRecord(
                command="ghdl", argv=list(cmd), replay_argv=list(cmd),
                input_files=file_args, source_files=file_args,
                include_dirs=[], raw_log=raw_log,
                exit_code=1 if call_count[0] == 1 else 0,
                outcome=outcome,
                reason="GHDL exited with code 1" if call_count[0] == 1 else "GHDL operation succeeded",
            ))
        file_args = [a for a in cmd if a.endswith(".vhd")]
        if call_count[0] == 1:
            return 1, (
                'rtl/adder.vhd:5:10:error: unit "util_pkg" not found in library "work"\n'
            )
        else:
            return 0, "Analysis succeeded\n"

    with patch("processor_discover.runners.ghdl_runner._run", _mock_incremental):
        with patch(
            "processor_discover.runners.ghdl_runner._find_file_declaring_package",
            return_value=[str(repo_root / "rtl" / "util_pkg.vhd")],
        ):
            with patch(
                "processor_discover.runners.ghdl_runner._detect_vendor_libraries",
                return_value=[],
            ):
                rc, log, final_files, _include_dirs, last_cmd = compile_incremental(
                    repo_root=str(repo_root),
                    repo_name="testrepo",
                    top_entity="adder",
                    top_entity_file="rtl/adder.vhd",
                    modules=[("adder", str(repo_root / "rtl" / "adder.vhd"))],
                    ghdl_extra_flags=["-frelaxed"],
                    max_iterations=5,
                    context=context,
                    invocations=invocations,
                )

    assert rc == 0, f"Expected success via incremental discovery, got: {log}"

    # Verify that the first argv was entity-only (proving fallback behavior)
    first_inv = invocations[0]
    first_file_args = [a for a in first_inv.argv if a.endswith(".vhd")]
    assert first_file_args == ["rtl/adder.vhd"], (
        f"First argv must be entity-only in fallback mode, got {first_file_args}"
    )

    # The second argv should include the discovered package
    second_inv = invocations[1]
    second_file_args = [a for a in second_inv.argv if a.endswith(".vhd")]
    assert len(second_file_args) == 2, (
        f"Second argv should have 2 files, got {second_file_args}"
    )


# ---------------------------------------------------------------------------
# Test 4 — compileall and diff check: heuristic plan with multiple packages
# ---------------------------------------------------------------------------


def test_heuristic_plan_multiple_packages_order_preserved(tmp_path: Path):
    """A top entity that depends on multiple packages through a chain
    should have ALL prerequisites in effective_files order on the first
    analyze argv.
    """
    files = {
        "rtl/base_pkg.vhd": "package base_pkg is end package;\n",
        "rtl/mid_pkg.vhd": (
            "use work.base_pkg.all;\n"
            "package mid_pkg is end package;\n"
        ),
        "rtl/top_entity.vhd": (
            "use work.mid_pkg.all;\n"
            "entity top_entity is end entity;\n"
        ),
    }
    repo_root = _make_vhdl_repo(tmp_path, files)

    source_plan = _make_source_plan_record(
        effective_files=[
            "rtl/base_pkg.vhd",
            "rtl/mid_pkg.vhd",
            "rtl/top_entity.vhd",
        ],
        edges=[
            {
                "prerequisite": "rtl/base_pkg.vhd",
                "consumer": "rtl/mid_pkg.vhd",
                "kind": "vhdl_package_use",
                "evidence": "",
            },
            {
                "prerequisite": "rtl/mid_pkg.vhd",
                "consumer": "rtl/top_entity.vhd",
                "kind": "vhdl_package_use",
                "evidence": "",
            },
        ],
    )

    context = MagicMock(spec=RunContext)
    context.cache = {"source_plan": source_plan}
    context.dependency_target = None
    context.maximize_attempts = 3
    context.command_timeout = lambda t: t
    context.deadline = None
    context.note_invocation = MagicMock(return_value=False)

    invocations: list = []

    with patch("processor_discover.runners.ghdl_runner._run", _mock_ghdl_success):
        rc, log, final_files, _include_dirs, last_cmd = compile_incremental(
            repo_root=str(repo_root),
            repo_name="testrepo",
            top_entity="top_entity",
            top_entity_file="rtl/top_entity.vhd",
            modules=[
                ("base_pkg", str(repo_root / "rtl" / "base_pkg.vhd")),
                ("mid_pkg", str(repo_root / "rtl" / "mid_pkg.vhd")),
                ("top_entity", str(repo_root / "rtl" / "top_entity.vhd")),
            ],
            ghdl_extra_flags=["-frelaxed"],
            max_iterations=3,
            context=context,
            invocations=invocations,
        )

    assert rc == 0, f"Expected success, got: {log}"

    # All three files should be in the first argv, in effective_files order
    first_inv = invocations[0]
    file_args = [a for a in first_inv.argv if a.endswith(".vhd")]
    assert file_args == [
        "rtl/base_pkg.vhd",
        "rtl/mid_pkg.vhd",
        "rtl/top_entity.vhd",
    ], f"Expected chain order in first argv, got {file_args}"

    # final_files should match
    assert final_files == file_args
