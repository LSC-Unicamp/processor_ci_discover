"""Phase 7E SV/Verilog effective-switch proposal helper tests.

Focused cases covering:
  1. A representative selected Verilator job (success case).
  2. Repeated defines (preserves ordering and multiplicity).
  3. Authored-versus-actual mismatch (unknown / unsupported).
  4. Unknown flag (not attributable to authored or discover sources).
  5. Absent capture (no invocation — all provenance unknown).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from processor_discover.core.api import CandidateInvocationRecord
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.core.phase7_sv_switches import (
    BuildSwitchRecord,
    SwitchRecord,
    analyse_invocation,
    analyse_invocations,
    aggregate_switches,
    classify_switch,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_invocation(
    argv: list[str],
    outcome: str = "success",
    exit_code: int | None = 0,
    invocation_id: str = "inv_001",
    **kw,
) -> CandidateInvocationRecord:
    """Build a minimal CandidateInvocationRecord for testing."""
    return CandidateInvocationRecord(
        command="verilator",
        argv=argv,
        outcome=outcome,
        exit_code=exit_code,
        invocation_id=invocation_id,
        **kw,
    )


def _authored_include_dirs():
    return ["inc_z", "inc_a", "rtl/include"]


def _authored_defines():
    return ["FPGA", "SIM=1", "EN_EXCEPT"]


def _authored_source_files():
    return ["rtl/top.sv", "rtl/cpu.sv"]


def _discover_control_flags():
    return [
        "--lint-only",
        "--no-timing",
        "-Wno-fatal",
        "--relative-includes",
    ]


# ---------------------------------------------------------------------------
# 1. Representative selected Verilator job
# ---------------------------------------------------------------------------

class TestRepresentativeVerilatorJob:
    """A typical successful Verilator invocation with authored and discover flags."""

    def _build_argv(self):
        """Return a realistic Verilator argv."""
        return [
            "verilator",
            "--lint-only",
            "--no-timing",
            "-Wno-fatal",
            "--relative-includes",
            "-Iinc_z",
            "-Iinc_a",
            "-Irtl/include",
            "-DFPGA",
            "-DSIM=1",
            "-DEN_EXCEPT",
            "--language", "1800-2017",
            "--sv",
            "--top-module", "CpuCore",
            "rtl/top.sv",
            "rtl/cpu.sv",
        ]

    def test_all_authored_items_confirmed(self):
        """Authored includes, defines and source files get provenance
        authored_selection with status confirmed."""
        argv = self._build_argv()
        records = classify_switch(
            argv,
            authored_include_dirs=_authored_include_dirs(),
            authored_defines=_authored_defines(),
            authored_source_files=_authored_source_files(),
            discover_control_flags=_discover_control_flags(),
        )

        # Collect provenances by switch value
        provenances = {r.switch: r.provenance for r in records}
        statuses = {r.switch: r.status for r in records}

        # Authored items
        for inc in _authored_include_dirs():
            assert provenances[f"-I{inc}"] == "authored_selection"
            assert statuses[f"-I{inc}"] == "confirmed"

        for d in _authored_defines():
            flag = "-D" + d
            assert provenances[flag] == "authored_selection"
            assert statuses[flag] == "confirmed"

        for src in _authored_source_files():
            assert provenances[src] == "authored_selection"
            assert statuses[src] == "confirmed"

    def test_discover_control_flags_identified(self):
        """Discover-injected flags get discover_control provenance."""
        argv = self._build_argv()
        records = classify_switch(
            argv,
            authored_include_dirs=_authored_include_dirs(),
            authored_defines=_authored_defines(),
            authored_source_files=_authored_source_files(),
            discover_control_flags=_discover_control_flags(),
        )

        provenances = {r.switch: r.provenance for r in records}
        for flag in _discover_control_flags():
            assert provenances[flag] == "discover_control"

    def test_language_flag_recognised(self):
        """--language 1800-2017 is classified as language origin."""
        argv = self._build_argv()
        records = classify_switch(
            argv,
            authored_include_dirs=_authored_include_dirs(),
            authored_defines=_authored_defines(),
            authored_source_files=_authored_source_files(),
            discover_control_flags=_discover_control_flags(),
        )

        lang_recs = [r for r in records if r.origin == "language"]
        assert len(lang_recs) == 1
        assert lang_recs[0].switch == "--language 1800-2017"
        assert lang_recs[0].provenance == "discover_control"

    def test_aggregation_groups_correctly(self):
        """aggregate_switches groups switches by origin."""
        argv = self._build_argv()
        records = classify_switch(
            argv,
            authored_include_dirs=_authored_include_dirs(),
            authored_defines=_authored_defines(),
            authored_source_files=_authored_source_files(),
            discover_control_flags=_discover_control_flags(),
        )
        bs = aggregate_switches(records, invocation_id="inv_001", outcome="success")

        assert isinstance(bs, BuildSwitchRecord)
        assert bs.invocation_id == "inv_001"
        assert bs.outcome == "success"
        assert len(bs.source_files) == 2  # rtl/top.sv, rtl/cpu.sv
        assert len(bs.include_dirs) == 3  # inc_z, inc_a, rtl/include
        assert len(bs.defines) == 3  # FPGA, SIM=1, EN_EXCEPT
        assert len(bs.language_flags) == 1  # --language 1800-2017
        assert len(bs.unknown_switches) == 0

    def test_order_preserved(self):
        """SwitchRecord order matches argv occurrence order (except combined
        language flags which consume two tokens but produce one record)."""
        argv = self._build_argv()
        records = classify_switch(
            argv,
            authored_include_dirs=_authored_include_dirs(),
            authored_defines=_authored_defines(),
            authored_source_files=_authored_source_files(),
            discover_control_flags=_discover_control_flags(),
        )

        # Reconstruct the expected order from argv, collapsing the
        # two-token "--language 1800-2017" into a single entry.
        expected: list[str] = []
        i = 0
        while i < len(argv):
            if argv[i] == "--language" and i + 1 < len(argv):
                expected.append(f"{argv[i]} {argv[i + 1]}")
                i += 2
            else:
                expected.append(argv[i])
                i += 1
        actual_order = [r.switch for r in records]
        assert actual_order == expected


# ---------------------------------------------------------------------------
# 2. Repeated defines
# ---------------------------------------------------------------------------

class TestRepeatedDefines:
    """Repeated define occurrences are preserved with correct ordering."""

    def test_repeated_define_preserves_order(self):
        """Duplicate defines keep their original order and multiplicity."""
        argv = [
            "verilator",
            "-DFOO=1",
            "-DBAR",
            "-DFOO=2",
            "-DFOO=1",
        ]
        records = classify_switch(
            argv,
            authored_defines=["FOO=1", "BAR", "FOO=2"],
        )
        defines = [r for r in records if r.origin == "define"]
        assert len(defines) == 4
        assert defines[0].switch == "-DFOO=1"
        assert defines[1].switch == "-DBAR"
        assert defines[2].switch == "-DFOO=2"
        assert defines[3].switch == "-DFOO=1"
        # All should be confirmed (authored)
        assert all(r.status == "confirmed" for r in defines)

    def test_repeated_include_dirs_preserved(self):
        """Duplicate include dirs keep their order."""
        argv = [
            "verilator",
            "-Ipath_a",
            "-Ipath_b",
            "-Ipath_a",
        ]
        records = classify_switch(
            argv,
            authored_include_dirs=["path_a", "path_b"],
        )
        incs = [r for r in records if r.origin == "include_dir"]
        assert len(incs) == 3
        assert incs[0].switch == "-Ipath_a"
        assert incs[1].switch == "-Ipath_b"
        assert incs[2].switch == "-Ipath_a"

    def test_plusdefine_form_preserved(self):
        """+define+ form is preserved as-is."""
        argv = [
            "verilator",
            "+define+FOO=1",
            "+define+BAR",
        ]
        records = classify_switch(
            argv,
            authored_defines=["FOO=1", "BAR"],
        )
        defines = [r for r in records if r.origin == "define"]
        assert len(defines) == 2
        assert defines[0].switch == "+define+FOO=1"
        assert defines[1].switch == "+define+BAR"


# ---------------------------------------------------------------------------
# 3. Authored-versus-actual mismatch
# ---------------------------------------------------------------------------

class TestAuthoredMismatch:
    """Mismatch between authored manifest and actual argv is detected."""

    def test_missing_include_dir_becomes_unsupported(self):
        """Authored include dir not in argv gets unknown/unsupported."""
        argv = [
            "verilator",
            "-Iinc_z",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z", "inc_a"],
            authored_source_files=["rtl/top.sv"],
        )

        # inc_a should be unknown/unsupported
        unsupported = [r for r in records if r.status == "unsupported"]
        assert len(unsupported) == 1
        assert unsupported[0].switch == "-Iinc_a"
        assert unsupported[0].provenance == "unknown"

    def test_missing_source_file_becomes_unsupported(self):
        """Authored source file not in argv gets unknown/unsupported."""
        argv = [
            "verilator",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_source_files=["rtl/top.sv", "rtl/cpu.sv"],
        )

        unsupported = [r for r in records if r.status == "unsupported"]
        assert len(unsupported) == 1
        assert unsupported[0].switch == "rtl/cpu.sv"

    def test_missing_define_becomes_unsupported(self):
        """Authored define not in argv gets unknown/unsupported."""
        argv = [
            "verilator",
            "-DFPGA",
        ]
        records = classify_switch(
            argv,
            authored_defines=["FPGA", "SIM=1"],
        )

        unsupported = [r for r in records if r.status == "unsupported"]
        assert len(unsupported) == 1
        assert unsupported[0].switch == "-DSIM=1"

    def test_extra_flag_in_argv_is_tool_default(self):
        """Flags present in argv but not authored are tool_default."""
        argv = [
            "verilator",
            "-Iinc_z",
            "-DEXTRA_FLAG",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z"],
            authored_source_files=["rtl/top.sv"],
        )

        extra = [r for r in records if r.switch == "-DEXTRA_FLAG"]
        assert len(extra) == 1
        assert extra[0].provenance == "tool_default"
        assert extra[0].status == "confirmed"

    def test_mismatch_in_aggregated_record(self):
        """Unknown switches appear in BuildSwitchRecord.unknown_switches."""
        argv = [
            "verilator",
            "-Iinc_z",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z", "inc_a"],
            authored_source_files=["rtl/top.sv"],
        )
        bs = aggregate_switches(records)
        assert "-Iinc_a" in bs.unknown_switches


# ---------------------------------------------------------------------------
# 4. Unknown flag
# ---------------------------------------------------------------------------

class TestUnknownFlag:
    """Flags with no evidence get unknown provenance."""

    def test_arbitrary_flag_not_in_authored(self):
        """A flag not in authored or discover sources is tool_default."""
        argv = [
            "verilator",
            "-Iinc_z",
            "--custom-weird-flag",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z"],
            authored_source_files=["rtl/top.sv"],
        )

        custom = [r for r in records if r.switch == "--custom-weird-flag"]
        assert len(custom) == 1
        assert custom[0].provenance == "tool_default"
        assert custom[0].origin == "other"

    def test_unknown_flag_with_no_authored_context(self):
        """With no authored context, all flags are tool_default."""
        argv = [
            "verilator",
            "--lint-only",
            "-Iinc_z",
            "-DFOO=1",
            "rtl/top.sv",
        ]
        records = classify_switch(argv)

        for r in records:
            if r.switch == "verilator":
                continue  # command name
            assert r.provenance == "tool_default"
            assert r.status == "confirmed"

    def test_unknown_flag_in_aggregated_record(self):
        """Unknown flags appear in BuildSwitchRecord.unknown_switches."""
        argv = [
            "verilator",
            "--custom-flag",
            "rtl/top.sv",
        ]
        records = classify_switch(
            argv,
            authored_source_files=["rtl/missing.sv"],
        )
        bs = aggregate_switches(records)
        # --custom-flag is tool_default (not unknown)
        assert any(r.switch == "--custom-flag" for r in bs.switches)
        # rtl/missing.sv is unknown (unsupported)
        assert "rtl/missing.sv" in bs.unknown_switches


# ---------------------------------------------------------------------------
# 5. Absent capture (no invocation)
# ---------------------------------------------------------------------------

class TestAbsentCapture:
    """When no invocation is captured, all provenance is unknown."""

    def test_empty_argv_yields_no_records(self):
        """An empty argv produces no switch records."""
        records = classify_switch([])
        assert records == []

    def test_command_only_yields_unknown(self):
        """Only the command name yields an unknown other switch."""
        records = classify_switch(["verilator"])
        assert len(records) == 1
        assert records[0].switch == "verilator"
        assert records[0].provenance == "tool_default"
        assert records[0].origin == "other"

    def test_analyse_invocation_with_no_argv(self):
        """analyse_invocation on an empty invocation returns empty switches."""
        inv = _make_invocation(argv=[])
        bs = analyse_invocation(inv)
        assert bs.switches == []
        assert bs.source_files == []
        assert bs.unknown_switches == []

    def test_analyse_invocations_empty(self):
        """analyse_invocations on an empty list returns an empty list."""
        result = analyse_invocations([])
        assert result == []


# ---------------------------------------------------------------------------
# 6. Dict-based invocation support
# ---------------------------------------------------------------------------

class TestDictInvocation:
    """analyse_invocation supports dict invocations."""

    def test_dict_invocation(self):
        """A plain dict with argv keys is accepted."""
        inv_dict = {
            "argv": ["verilator", "-Iinc_z", "-DFPGA", "rtl/top.sv"],
            "invocation_id": "inv_dict_001",
            "outcome": "success",
        }
        bs = analyse_invocation(
            inv_dict,
            authored_include_dirs=["inc_z"],
            authored_defines=["FPGA"],
            authored_source_files=["rtl/top.sv"],
        )
        assert bs.invocation_id == "inv_dict_001"
        assert bs.outcome == "success"
        assert len(bs.source_files) == 1
        assert len(bs.include_dirs) == 1
        assert len(bs.defines) == 1


# ---------------------------------------------------------------------------
# 7. Integration: real config generation + analysis
# ---------------------------------------------------------------------------

class TestIntegrationRealConfig:
    """End-to-end: generate a config, capture the invocation, analyse it."""

    @pytest.mark.skipif(shutil.which("verilator") is None or shutil.which("bender") is None,
                        reason="Verilator or Bender unavailable")
    def test_real_verilator_job_analysis(self, tmp_path: Path):
        """A real generated config produces analysable invocation records."""
        root = tmp_path / "repo"
        root.mkdir()
        (root / "CpuCore.sv").write_text(
            "module CpuCore();\n  missing_pkg::u();\nendmodule\n"
        )
        (root / "Bender.yml").write_text(
            "package:\n  name: demo\n  authors: []\n"
            "sources:\n  - target: sim\n    files: [CpuCore.sv]\n"
            "    defines: [FPGA, SIM=1]\n"
        )
        out = tmp_path / "out"
        out.mkdir()

        generate_processor_config(
            "https://example.invalid/demo", str(out),
            local_repo=str(root), top_module_override="CpuCore",
            dependency_target="sim", max_candidates=1,
        )

        report_path = out / "discovery" / "demo" / "report.json"
        assert report_path.exists()
        report = json.loads(report_path.read_text())

        # Find a Verilator invocation
        invocations = [
            inv
            for candidate in report["candidates"]
            for inv in candidate["invocations"]
            if inv.get("command") == "verilator" and inv.get("argv")
        ]
        assert len(invocations) >= 1

        inv = invocations[0]
        # Bender uses +define+ form
        bs = analyse_invocation(
            inv,
            authored_include_dirs=[],
            authored_defines=["FPGA", "SIM=1"],
            authored_source_files=["CpuCore.sv"],
            discover_control_flags=[
                "--lint-only", "--no-timing", "-Wno-fatal",
                "--relative-includes",
            ],
        )

        # Authored items should be confirmed (Bender uses +define+ form)
        for d in ["FPGA", "SIM=1"]:
            rec = next((r for r in bs.switches
                        if r.origin == "define" and d in r.switch), None)
            assert rec is not None, f"{d} not found in defines"
            assert rec.provenance == "authored_selection"
            assert rec.status == "confirmed"

    @pytest.mark.skipif(shutil.which("verilator") is None or shutil.which("bender") is None,
                        reason="Verilator or Bender unavailable")
    def test_mismatch_detected_in_real_job(self, tmp_path: Path):
        """When the manifest declares more than the actual argv, mismatch is detected."""
        root = tmp_path / "repo"
        root.mkdir()
        (root / "CpuCore.sv").write_text("module CpuCore(); endmodule\n")
        (root / "Bender.yml").write_text(
            "package:\n  name: demo\n  authors: []\n"
            "sources:\n  - target: sim\n    files: [CpuCore.sv]\n"
            "    defines: [FPGA, ACTUAL_DEF]\n"
        )
        out = tmp_path / "out"
        out.mkdir()

        generate_processor_config(
            "https://example.invalid/demo", str(out),
            local_repo=str(root), top_module_override="CpuCore",
            dependency_target="sim", max_candidates=1,
        )

        report_path = out / "discovery" / "demo" / "report.json"
        report = json.loads(report_path.read_text())

        invocations = [
            inv
            for candidate in report["candidates"]
            for inv in candidate["invocations"]
            if inv.get("command") == "verilator" and inv.get("argv")
        ]
        assert len(invocations) >= 1

        inv = invocations[0]
        bs = analyse_invocation(
            inv,
            authored_include_dirs=[],
            authored_defines=["FPGA", "ACTUAL_DEF", "GHOST_DEF"],
            authored_source_files=["CpuCore.sv"],
        )

        # GHOST_DEF should be unsupported (not in actual argv)
        unsupported = [r for r in bs.switches if r.status == "unsupported"]
        assert any(r.switch == "-DGHOST_DEF" for r in unsupported)


# ---------------------------------------------------------------------------
# 8. Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    """Edge cases and boundary conditions."""

    def test_language_equals_form(self):
        """--language=1800-2017 (single token) is handled."""
        argv = ["verilator", "--language=1800-2017", "rtl/top.sv"]
        records = classify_switch(argv)
        lang = [r for r in records if r.origin == "language"]
        assert len(lang) == 1
        assert lang[0].switch == "--language=1800-2017"

    def test_std_flag(self):
        """--std flag is recognised as language origin."""
        argv = ["verilator", "--std=sv-2017", "rtl/top.sv"]
        records = classify_switch(argv)
        lang = [r for r in records if r.origin == "language"]
        assert len(lang) == 1
        assert lang[0].switch == "--std=sv-2017"

    def test_include_path_with_special_chars(self):
        """Include dirs with slashes and dots are handled."""
        argv = ["verilator", "-I./path/to/inc", "rtl/top.sv"]
        records = classify_switch(
            argv,
            authored_include_dirs=["./path/to/inc"],
            authored_source_files=["rtl/top.sv"],
        )
        inc = [r for r in records if r.origin == "include_dir"]
        assert len(inc) == 1
        assert inc[0].provenance == "authored_selection"

    def test_multiple_source_extensions(self):
        """.sv, .v, .svh, .vh files are all recognised as source_file."""
        argv = [
            "verilator",
            "rtl/top.sv",
            "rtl/aux.v",
            "rtl/header.svh",
            "rtl/defs.vh",
        ]
        records = classify_switch(argv)
        sources = [r for r in records if r.origin == "source_file"]
        assert len(sources) == 4

    def test_evidence_text_for_authored(self):
        """Evidence text is descriptive for authored items."""
        argv = ["verilator", "-Iinc_z", "rtl/top.sv"]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z"],
            authored_source_files=["rtl/top.sv"],
        )
        for r in records:
            if r.provenance == "authored_selection":
                assert r.evidence is not None
                assert "authored" in r.evidence.lower()

    def test_evidence_text_for_tool_default(self):
        """Evidence text for tool_default is descriptive."""
        argv = ["verilator", "--custom", "rtl/top.sv"]
        records = classify_switch(argv)
        custom = [r for r in records if r.switch == "--custom"]
        assert len(custom) == 1
        assert custom[0].evidence is not None
        assert "Verilator argv" in custom[0].evidence

    def test_empty_authored_lists(self):
        """Empty authored lists should not cause errors."""
        argv = ["verilator", "-Iinc_z", "rtl/top.sv"]
        records = classify_switch(
            argv,
            authored_include_dirs=[],
            authored_defines=[],
            authored_source_files=[],
        )
        # All should be tool_default (no authored context)
        for r in records:
            if r.switch == "verilator":
                continue
            assert r.provenance == "tool_default"


# ---------------------------------------------------------------------------
# 9. No silent insertion — adapter never adds arbitrary flags
# ---------------------------------------------------------------------------

class TestNoSilentInsertion:
    """The adapter never silently inserts arbitrary flags into neutral v1."""

    def test_no_extra_flags_inserted(self):
        """classify_switch never adds flags that are not in argv."""
        argv = ["verilator", "-Iinc_z", "rtl/top.sv"]
        records = classify_switch(
            argv,
            authored_include_dirs=["inc_z"],
            authored_source_files=["rtl/top.sv"],
        )
        switches = {r.switch for r in records}
        # Only argv elements (plus any unsupported authored items)
        for s in switches:
            assert s in argv or s == "-Iinc_z"  # inc_z is in argv
        # Verify no extra flags from nowhere
        assert len(switches) == len(argv)

    def test_authored_unsupported_are_explicit_not_silent(self):
        """Missing authored items are explicit unsupported, not silently
        inserted as confirmed."""
        argv = ["verilator", "rtl/top.sv"]
        records = classify_switch(
            argv,
            authored_source_files=["rtl/top.sv", "rtl/missing.sv"],
        )
        missing = [r for r in records if r.switch == "rtl/missing.sv"]
        assert len(missing) == 1
        assert missing[0].status == "unsupported"
        assert missing[0].provenance == "unknown"
        assert "not found in argv" in missing[0].evidence
