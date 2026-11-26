"""Diagnostic source excerpts stay inside the pinned checkout."""

from pathlib import Path

import pytest

from processor_discover.runners.verilator_runner import (
    _extract_source_context,
    build_verilator_diagnostics,
)
from processor_discover.runners.ghdl_runner import _extract_ghdl_source_context


@pytest.mark.parametrize("reader, extension", [
    (_extract_source_context, ".sv"),
    (_extract_ghdl_source_context, ".vhd"),
])
def test_context_readers_accept_in_root_and_reject_escape(tmp_path, reader, extension):
    root = tmp_path / "repo"
    root.mkdir()
    inside = root / f"core{extension}"
    inside.write_text("allowed source\n")
    outside = tmp_path / f"outside{extension}"
    outside.write_text("secret outside source\n")
    (root / f"link{extension}").symlink_to(outside)

    assert reader("", inside.name, 1, str(root)) == "allowed source"
    for path in (f"../{outside.name}", str(outside), f"link{extension}"):
        assert reader("", path, 1, str(root)) is None
    assert reader("", inside.name, 0, str(root)) is None


def test_verilator_diagnostic_keeps_raw_error_without_outside_excerpt(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.sv"
    outside.write_text("secret outside source\n")
    log = f"%Error: ../{outside.name}:1:1: unresolved module\n"
    records = build_verilator_diagnostics(log, "a" * 64, "b" * 64, repo_root=str(root))
    assert records
    assert records[0].source_context is None
    assert "unresolved module" in records[0].raw_message
