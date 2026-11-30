"""Focused DIS-A pinned effective-job comparison against actual evidence.

Compares DIS-A source-set proposals for the three pinned cores (ibex, neorv32,
VexRiscv) against independently captured native effective-job inputs from the
CFG-02 legacy baseline. No synthetic equality: each assertion is grounded in
real config, real source roots, and the real DIS-A proposal API.

Read-only: does not modify source roots, run corpus, or invoke compilers.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from processor_discover.core.api import propose_source_sets


# ---------------------------------------------------------------------------
# Pinned paths (read-only, local)
# ---------------------------------------------------------------------------
CORPUS = Path("/home/gabcro/Code/Processor_CI/RV-Bench/config/cores")
BASELINE = Path("/home/gabcro/Code/Processor_CI/coordination/cfg02-legacy-baseline-v1.json")
REPO_ROOTS = {
    "ibex": Path("/home/gabcro/Code/Processor_CI/RV-Bench/cores/ibex"),
    "neorv32": Path("/home/gabcro/Code/Processor_CI/RV-Bench/cores/neorv32"),
    "VexRiscv": Path("/home/gabcro/Code/Processor_CI/RV-Bench/cores/VexRiscv"),
}


class DISAPinnedComparisonTest(unittest.TestCase):
    """DIS-A pinned effective-job comparison: one test per case."""

    @classmethod
    def setUpClass(cls):
        """Load baseline and configs once."""
        with BASELINE.open(encoding="utf-8") as fh:
            cls.baseline = json.load(fh)
        cls.cases = {}
        for key in REPO_ROOTS:
            cfg_path = CORPUS / f"{key}.json"
            with cfg_path.open(encoding="utf-8") as fh:
                cls.cases[key] = json.load(fh)

    # ------------------------------------------------------------------
    # ibex — SV source order: difference
    # ------------------------------------------------------------------
    def test_ibex_simulation_order_is_difference(self):
        """ibex simulation_rtl order differs from DIS-A base-order preservation.

        The native config specifies 8 simulation files in an order that does not
        match their order in the 58-file base list.  DIS-A's exclusion-then-inclusion
        model preserves base order, producing a different effective order.
        """
        key = "ibex"
        raw = self.cases[key]
        repo = REPO_ROOTS[key]

        # Source root exists
        self.assertTrue(repo.is_dir(), f"{key} source root must exist")

        # DIS-A proposal
        proposal = propose_source_sets(
            str(repo),
            files=raw.get("files", []),
            source_files=raw.get("source_files", []),
            simulation_files=raw.get("sim_files", []),
        )

        # DIS-A marks simulation order as invalid
        self.assertEqual(proposal["status"], "invalid")
        self.assertTrue(
            any("simulation_order_unrepresentable" in e for e in proposal["errors"]),
            "ibex must fail simulation_order_unrepresentable",
        )

        # Compare against native effective job from baseline
        native = self.baseline["cases"][key]["native"]
        native_sim = native["simulation_rtl"]
        effective = proposal.get("simulation", {}).get("effective_files", [])

        # Same set but different order
        self.assertEqual(set(effective), set(native_sim))
        self.assertNotEqual(effective, native_sim,
                            "ibex simulation order must differ from native")

        # 58 base files, 0 authored, all SystemVerilog
        self.assertEqual(len(proposal["files"]), 58)
        self.assertEqual(len(proposal["source_files"]), 0)
        self.assertIsNone(proposal["vhdl"]["default_library"])

    # ------------------------------------------------------------------
    # neorv32 — VHDL libraries: equal
    # ------------------------------------------------------------------
    def test_neorv32_vhdl_libraries_are_equal(self):
        """neorv32 DIS-A proposal matches native effective job exactly.

        20 VHDL files, work_library=neorv32, no authored sources, no simulation
        delta.  DIS-A correctly proposes all 20 with the neorv32 library.
        """
        key = "neorv32"
        raw = self.cases[key]
        repo = REPO_ROOTS[key]

        self.assertTrue(repo.is_dir(), f"{key} source root must exist")

        proposal = propose_source_sets(
            str(repo),
            files=raw.get("files", []),
            source_files=raw.get("source_files", []),
            simulation_files=raw.get("sim_files", []),
            default_library=raw.get("work_library"),
        )

        # DIS-A proposes successfully
        self.assertEqual(proposal["status"], "proposed")
        self.assertEqual(proposal["errors"], [])

        # 20 VHDL files with neorv32 library
        self.assertEqual(len(proposal["files"]), 20)
        self.assertEqual(proposal["vhdl"]["default_library"], "neorv32")
        self.assertEqual(len(proposal["source_files"]), 0)

        # All files are VHDL
        lang_set = {fl["language"] for fl in proposal["file_languages"]}
        self.assertEqual(lang_set, {"vhdl"})

        # Compare against native effective job
        native = self.baseline["cases"][key]["native"]
        self.assertEqual(proposal["files"], native["normal_rtl"])
        self.assertEqual(proposal["source_files"], native["authored_sources"])

    # ------------------------------------------------------------------
    # VexRiscv — authored/generated split: blocked
    # ------------------------------------------------------------------
    def test_vexriscv_generated_rtl_is_blocked(self):
        """VexRiscv DIS-A proposal is blocked on missing generated RTL.

        VexRiscv.v is generated by SBT and does not exist in the checked-out
        repo.  The config also has a duplicate authored entry.  DIS-A correctly
        rejects both.
        """
        key = "VexRiscv"
        raw = self.cases[key]
        repo = REPO_ROOTS[key]

        self.assertTrue(repo.is_dir(), f"{key} source root must exist")

        proposal = propose_source_sets(
            str(repo),
            files=raw.get("files", []),
            source_files=raw.get("source_files", []),
            simulation_files=raw.get("sim_files", []),
        )

        # DIS-A rejects due to missing generated file and duplicate authored
        self.assertEqual(proposal["status"], "invalid")
        error_texts = proposal["errors"]
        self.assertTrue(
            any("missing_base" in e for e in error_texts),
            "must report missing generated base file (VexRiscv.v)",
        )
        self.assertTrue(
            any("duplicate_authored" in e for e in error_texts),
            "must report duplicate authored entry (MuraxUtiles.scala)",
        )

        # 0 base files (VexRiscv.v missing), 10 unique authored (duplicate removed)
        self.assertEqual(len(proposal["files"]), 0)
        self.assertEqual(len(proposal["source_files"]), 10)

        # Compare against native: 1 generated VHDL, 11 authored (with dup)
        native = self.baseline["cases"][key]["native"]
        self.assertEqual(native["normal_rtl"], ["VexRiscv.v"])
        self.assertEqual(len(native["authored_sources"]), 11)


if __name__ == "__main__":
    unittest.main()
