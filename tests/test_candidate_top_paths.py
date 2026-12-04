"""Candidate source paths at the incremental compilation boundary."""

from unittest.mock import patch

import pytest

from processor_discover.core.config_generator import try_incremental_approach
from processor_discover.core.api import RunContext


@pytest.mark.parametrize(
    ("candidate_path", "expected_path"),
    [
        ("FemtoRV/RTL/CpuCore.sv", "FemtoRV/RTL/CpuCore.sv"),
        ("FemtoRV/RTL/OuterCore.sv", "RTL/OuterCore.sv"),
        ("temp/FemtoRV/RTL/OuterCore.sv", "RTL/OuterCore.sv"),
        ("temp/FemtoRV/FemtoRV/RTL/CpuCore.sv", "FemtoRV/RTL/CpuCore.sv"),
    ],
)
def test_candidate_path_prefers_existing_repo_file(tmp_path, candidate_path, expected_path):
    root = tmp_path / "FemtoRV"
    for relative in ("FemtoRV/RTL/CpuCore.sv", "RTL/OuterCore.sv", "RTL/CpuCore.sv"):
        source = root / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("module CpuCore; endmodule\n", encoding="utf-8")

    with patch("processor_discover.core.config_generator.verilator_incremental") as compile_top:
        compile_top.return_value = (1, "compile error", [], set(), "verilator")
        try_incremental_approach(
            repo_root=str(root), repo_name="FemtoRV",
            top_candidates=[("CpuCore", candidate_path)],
            modules=[("CpuCore", candidate_path)], module_graph={},
            top_module_override="CpuCore",
        )

    compile_top.assert_called_once()
    assert compile_top.call_args.kwargs["top_module_file"] == expected_path


def test_candidate_symlink_cannot_escape_repository(tmp_path):
    root = tmp_path / "FemtoRV"
    root.mkdir()
    outside = tmp_path / "outside.sv"
    outside.write_text("module CpuCore; endmodule\n", encoding="utf-8")
    (root / "CpuCore.sv").symlink_to(outside)
    context = RunContext(repo_root=root, repo_name="FemtoRV")

    with patch("processor_discover.core.config_generator.verilator_incremental") as compile_top:
        try_incremental_approach(
            repo_root=str(root), repo_name="FemtoRV",
            top_candidates=[("CpuCore", "CpuCore.sv")],
            modules=[("CpuCore", "CpuCore.sv")], module_graph={},
            top_module_override="CpuCore", context=context,
        )

    compile_top.assert_not_called()
    assert context.candidates[0].status == "failure"
