"""Focused behavioral tests for the D4-E/F target-language closure classifier.

Three test groups:
1. Independent targets — SV-only and VHDL-only closures stay separate.
2. Explicit language selection — an explicit VHDL/SV target selects its own
   closure regardless of other language files in the input.
3. Mixed-language closure — a single required target containing both
   SV/Verilog and VHDL with no reviewed combined frontend returns an exact
   ``unsupported_mixed_language`` proposal with all required paths and
   missing capability.

Additional checks:
- Authored source order is preserved in every result.
- Unselected independent files are distinguished from a truly mixed required
  closure (``independent_files`` vs ``unsupported_mixed``).
- Diff/compile sanity: the classifier never drops a language silently and
  never claims validation for a mixed closure.
"""

from __future__ import annotations

from pathlib import Path

from processor_discover.core.target_language import (
    classify_target_closure,
    FileLanguage,
    MixedLanguageEvidence,
    TargetClosure,
    TargetClosureResult,
)


# ---------------------------------------------------------------------------
# Test group 1 — independent targets
# ---------------------------------------------------------------------------


def test_sv_only_target_yields_independent_sv_closure(tmp_path: Path) -> None:
    """An SV-only target produces an independent SV closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu_top.sv").write_text(
        "module cpu_top; endmodule\n"
    )
    (tmp_path / "rtl/alu.sv").write_text(
        "module alu; endmodule\n"
    )

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/cpu_top.sv", "rtl/alu.sv"],
    )

    assert result.target_id == "cpu_core"
    assert result.closure is not None
    assert result.closure.language == "sv"
    assert result.closure.files == ("rtl/cpu_top.sv", "rtl/alu.sv")
    assert result.closure.source_order_preserved is True
    assert result.unsupported_mixed is None
    assert result.independent_files == ()


def test_verilog_only_target_yields_independent_verilog_closure(tmp_path: Path) -> None:
    """A Verilog-only target produces an independent verilog closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.v").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/mem.v").write_text("module mem; endmodule\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/cpu.v", "rtl/mem.v"],
    )

    assert result.closure is not None
    assert result.closure.language == "sv"  # verilog grouped with sv
    assert result.closure.files == ("rtl/cpu.v", "rtl/mem.v")
    assert result.unsupported_mixed is None


def test_vhdl_only_target_yields_independent_vhd_closure(tmp_path: Path) -> None:
    """A VHDL-only target produces an independent VHDL closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/uart.vhd").write_text(
        "entity uart is end entity;\n"
    )
    (tmp_path / "rtl/baud_gen.vhd").write_text(
        "entity baud_gen is end entity;\n"
    )

    result = classify_target_closure(
        str(tmp_path),
        target_id="uart",
        source_files=["rtl/uart.vhd", "rtl/baud_gen.vhd"],
    )

    assert result.closure is not None
    assert result.closure.language == "vhd"
    assert result.closure.files == ("rtl/uart.vhd", "rtl/baud_gen.vhd")
    assert result.unsupported_mixed is None
    assert result.independent_files == ()


def test_sv_cpu_and_vhdl_peripheral_remain_separate(tmp_path: Path) -> None:
    """SV CPU and unrelated VHDL peripheral stay separate when classified
    under different target IDs (no cross-target source leakage)."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    # Classify the SV CPU target — VHDL file is independent (unselected)
    sv_result = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
    )

    # Without explicit language, mixed closure → unsupported
    assert sv_result.unsupported_mixed is not None
    assert sv_result.closure is None

    # Explicit SV constraint isolates the CPU
    sv_isolated = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
        explicit_language="sv",
    )
    assert sv_isolated.closure is not None
    assert sv_isolated.closure.files == ("rtl/cpu.sv",)
    assert "rtl/uart.vhd" in sv_isolated.independent_files

    # Explicit VHDL constraint isolates the peripheral
    vhd_isolated = classify_target_closure(
        str(tmp_path),
        target_id="uart",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
        explicit_language="vhd",
    )
    assert vhd_isolated.closure is not None
    assert vhd_isolated.closure.files == ("rtl/uart.vhd",)
    assert "rtl/cpu.sv" in vhd_isolated.independent_files


# ---------------------------------------------------------------------------
# Test group 2 — explicit language selection
# ---------------------------------------------------------------------------


def test_explicit_vhdl_target_selects_own_closure(tmp_path: Path) -> None:
    """An explicit VHDL target selects its own closure even when SV files
    are present in the input evidence."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="uart",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
        explicit_language="vhd",
    )

    assert result.target_id == "uart"
    assert result.closure is not None
    assert result.closure.language == "vhd"
    assert result.closure.files == ("rtl/uart.vhd",)
    assert result.explicit_language == "vhd"
    assert result.unsupported_mixed is None
    assert result.independent_files == ("rtl/cpu.sv",)


def test_explicit_sv_target_selects_own_closure(tmp_path: Path) -> None:
    """An explicit SV target selects its own closure even when VHDL files
    are present in the input evidence."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
        explicit_language="sv",
    )

    assert result.closure is not None
    assert result.closure.language == "sv"
    assert result.closure.files == ("rtl/cpu.sv",)
    assert result.explicit_language == "sv"
    assert "rtl/uart.vhd" in result.independent_files


def test_explicit_language_no_match_returns_empty_closure(tmp_path: Path) -> None:
    """When explicit_language is set but no files match, the result has no
    closure and all files are listed as independent."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu_core",
        source_files=["rtl/uart.vhd"],
        explicit_language="sv",
    )

    assert result.closure is None
    assert result.explicit_language == "sv"
    assert result.independent_files == ("rtl/uart.vhd",)
    assert len(result.diagnostics) >= 1
    assert "no files matched" in result.diagnostics[0].lower()


# ---------------------------------------------------------------------------
# Test group 3 — mixed-language closure (D4-F)
# ---------------------------------------------------------------------------


def test_mixed_closure_returns_unsupported_with_all_paths(tmp_path: Path) -> None:
    """A single required target containing both SV and VHDL produces an
    exact ``unsupported_mixed_language`` proposal with all required paths
    and missing capability.  No language is dropped."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu_top.sv").write_text("module cpu_top; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")
    (tmp_path / "rtl/alu.sv").write_text("module alu; endmodule\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="soc_top",
        source_files=[
            "rtl/cpu_top.sv",
            "rtl/alu.sv",
            "rtl/uart.vhd",
        ],
    )

    assert result.target_id == "soc_top"
    assert result.closure is None
    assert result.unsupported_mixed is not None

    evidence = result.unsupported_mixed
    assert evidence.required_sv_files == ("rtl/cpu_top.sv", "rtl/alu.sv")
    assert evidence.required_vhd_files == ("rtl/uart.vhd",)
    assert "combined" in evidence.missing_capability.lower()

    # No files are independent — all are required for the closure
    assert result.independent_files == ()


def test_mixed_closure_preserves_authored_source_order(tmp_path: Path) -> None:
    """Even in an unsupported mixed closure, the authored order of files
    within each language group is preserved."""
    (tmp_path / "rtl").mkdir()
    files_order: list[str] = [
        "rtl/uart.vhd",
        "rtl/cpu_top.sv",
        "rtl/alu.sv",
        "rtl/bram.vhd",
    ]
    for name in files_order:
        ext = Path(name).suffix
        if ext in (".sv", ".svh"):
            (tmp_path / name).write_text(f"module {Path(name).stem}; endmodule\n")
        else:
            (tmp_path / name).write_text(f"entity {Path(name).stem} is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="mixed_top",
        source_files=files_order,
    )

    assert result.unsupported_mixed is not None
    # SV files should appear in authored order
    assert result.unsupported_mixed.required_sv_files == (
        "rtl/cpu_top.sv",
        "rtl/alu.sv",
    )
    # VHDL files should appear in authored order
    assert result.unsupported_mixed.required_vhd_files == (
        "rtl/uart.vhd",
        "rtl/bram.vhd",
    )


def test_mixed_closure_never_publishes_config(tmp_path: Path) -> None:
    """A mixed closure must never produce a usable closure — the classifier
    must not silently drop one language to obtain a passing lint."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="soc",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
    )

    # closure must be None (no usable config)
    assert result.closure is None
    # unsupported_mixed must be present
    assert result.unsupported_mixed is not None
    # Both languages must be present in evidence
    assert len(result.unsupported_mixed.required_sv_files) == 1
    assert len(result.unsupported_mixed.required_vhd_files) == 1


# ---------------------------------------------------------------------------
# Additional edge cases
# ---------------------------------------------------------------------------


def test_empty_source_list_returns_empty_closure(tmp_path: Path) -> None:
    """An empty source list produces a closure with no files."""
    result = classify_target_closure(
        str(tmp_path),
        target_id="empty",
        source_files=[],
    )
    assert result.closure is not None
    assert result.closure.files == ()
    assert result.unsupported_mixed is None


def test_unknown_extension_is_diagnosed(tmp_path: Path) -> None:
    """Files with unknown extensions are diagnosed but do not break the
    classifier."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/readme.txt").write_text("readme\n")
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu",
        source_files=["rtl/readme.txt", "rtl/cpu.sv"],
    )

    assert result.closure is not None
    assert result.closure.files == ("rtl/cpu.sv",)
    assert len(result.diagnostics) >= 1
    assert "unknown language" in result.diagnostics[0].lower()


def test_path_escape_is_diagnosed(tmp_path: Path) -> None:
    """Paths that escape the repository root are rejected and diagnosed."""
    result = classify_target_closure(
        str(tmp_path),
        target_id="bad",
        source_files=["../outside/file.sv", "rtl/cpu.sv"],
    )

    assert result.closure is not None
    assert result.closure.files == ("rtl/cpu.sv",)
    escape_diags = [d for d in result.diagnostics if "escape" in d.lower()]
    assert len(escape_diags) >= 1


def test_vhdl_file_order_preserved(tmp_path: Path) -> None:
    """VHDL file order is preserved in the closure."""
    (tmp_path / "rtl").mkdir()
    files = [
        "rtl/uart.vhd",
        "rtl/bram.vhd",
        "rtl/cpu.vhd",
    ]
    for name in files:
        (tmp_path / name).write_text(f"entity {Path(name).stem} is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu",
        source_files=files,
    )

    assert result.closure is not None
    assert result.closure.files == tuple(files)
    assert result.closure.source_order_preserved is True


def test_multiple_sv_files_preserve_order(tmp_path: Path) -> None:
    """SystemVerilog file order is preserved in the closure."""
    (tmp_path / "rtl").mkdir()
    files = [
        "rtl/cpu_top.sv",
        "rtl/alu.sv",
        "rtl/mem.sv",
    ]
    for name in files:
        (tmp_path / name).write_text(f"module {Path(name).stem}; endmodule\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu",
        source_files=files,
    )

    assert result.closure is not None
    assert result.closure.files == tuple(files)
    assert result.closure.source_order_preserved is True


def test_mixed_evidence_files_are_not_independent(tmp_path: Path) -> None:
    """In a truly mixed required closure, files are NOT listed as
    independent — they are all required for the closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="soc",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
    )

    assert result.unsupported_mixed is not None
    # independent_files must be empty — all files are required
    assert result.independent_files == ()
    # Both languages present in evidence
    assert len(result.unsupported_mixed.required_sv_files) == 1
    assert len(result.unsupported_mixed.required_vhd_files) == 1


def test_explicit_language_makes_files_independent(tmp_path: Path) -> None:
    """When an explicit language is set, non-matching files become
    independent (unselected), not part of a mixed closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")
    (tmp_path / "rtl/bram.vhd").write_text("entity bram is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="cpu",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd", "rtl/bram.vhd"],
        explicit_language="sv",
    )

    assert result.closure is not None
    assert result.closure.language == "sv"
    assert result.closure.files == ("rtl/cpu.sv",)
    assert "rtl/uart.vhd" in result.independent_files
    assert "rtl/bram.vhd" in result.independent_files
    assert result.unsupported_mixed is None


def test_mixed_vhdl_verilog_grouped_as_sv(tmp_path: Path) -> None:
    """Verilog (.v/.vh) files are grouped with SystemVerilog (.sv/.svh)
    and do not trigger a mixed-language diagnostic against VHDL."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/alu.v").write_text("module alu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="soc",
        source_files=["rtl/cpu.sv", "rtl/alu.v", "rtl/uart.vhd"],
    )

    assert result.unsupported_mixed is not None
    assert result.unsupported_mixed.required_sv_files == (
        "rtl/cpu.sv",
        "rtl/alu.v",
    )
    assert result.unsupported_mixed.required_vhd_files == ("rtl/uart.vhd",)


def test_invalid_target_id_raises_value_error() -> None:
    """An empty or None target_id raises ValueError."""
    try:
        classify_target_closure("/tmp", "", source_files=[])
        assert False, "expected ValueError"
    except ValueError:
        pass

    try:
        classify_target_closure("/tmp", None, source_files=[])  # type: ignore[arg-type]
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_vhdl_only_with_explicit_sv_constraint(tmp_path: Path) -> None:
    """When only VHDL files exist but explicit_language=sv is set, the
    result has no closure and all files are independent."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="uart",
        source_files=["rtl/uart.vhd"],
        explicit_language="sv",
    )

    assert result.closure is None
    assert result.explicit_language == "sv"
    assert result.independent_files == ("rtl/uart.vhd",)
    assert result.unsupported_mixed is None


def test_single_file_closure(tmp_path: Path) -> None:
    """A single file produces a valid independent closure."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/top.sv").write_text("module top; endmodule\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="single",
        source_files=["rtl/top.sv"],
    )

    assert result.closure is not None
    assert result.closure.files == ("rtl/top.sv",)
    assert result.closure.language == "sv"
    assert result.unsupported_mixed is None
    assert result.independent_files == ()


def test_diagnostics_are_present_for_mixed_closure(tmp_path: Path) -> None:
    """A mixed closure includes a diagnostic explaining the missing capability."""
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/cpu.sv").write_text("module cpu; endmodule\n")
    (tmp_path / "rtl/uart.vhd").write_text("entity uart is end entity;\n")

    result = classify_target_closure(
        str(tmp_path),
        target_id="soc",
        source_files=["rtl/cpu.sv", "rtl/uart.vhd"],
    )

    assert result.unsupported_mixed is not None
    assert len(result.diagnostics) >= 1
    assert "mixed" in result.diagnostics[0].lower() or "combined" in result.diagnostics[0].lower()


def test_file_language_classification(tmp_path: Path) -> None:
    """Verify that _classify_file correctly identifies file languages."""
    from processor_discover.core.target_language import _classify_file

    assert _classify_file("rtl/top.sv") == "sv"
    assert _classify_file("rtl/top.svh") == "sv"
    assert _classify_file("rtl/top.v") == "verilog"
    assert _classify_file("rtl/top.vh") == "verilog"
    assert _classify_file("rtl/top.vhd") == "vhd"
    assert _classify_file("rtl/top.vhdl") == "vhd"
    assert _classify_file("rtl/top.txt") == "unknown"
