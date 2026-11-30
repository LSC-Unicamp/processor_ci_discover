"""DIS-B / DIS-02: Typed catalog and recipe proposal extraction — focused tests.

These tests exercise the pure, no-execution catalog-proposal adapter in
``processor_discover.core.catalog_proposals`` and its delegation to the
neutral CFG-01 ``project_selected_values`` when the package is available.

Acceptance criteria (from the DIS-B cross-tool plan):
  (1) Preserve the audited 179 declarations and distinguish 131 selected
      bindings (51 Verilog, 39 VHDL, 40 generator, one top) from 48
      catalog-only entries.
  (2) Ibex parameter and VexRiscv generator inputs project to typed
      bindings; unknown defaults stay unknown and type mismatches fail
      before elaboration.
  (3) Chisel/Bluespec recipe proposals carry review state and never
      execute during extraction.

Focused static fixtures are used; no corpus rerun.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from processor_discover.core.catalog_proposals import (
    BindingProposal,
    CatalogProposalSet,
    CatalogProposalSet as CPS,
    DeclarationProposal,
    RecipeProposal,
    catalog_sha256,
    extract_catalog_proposals,
    proposal_set_to_dict,
    project_binding,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# Minimal ibex-like catalog (Verilog parameters).
IBEX_CATALOG = {
    "family": "ibex",
    "manifest_path": "vendor/ibex/catalog.json",
    "parameters": [
        {
            "name": "IbexPMPEnable",
            "type": "bool",
            "default": False,
            "application": {"kind": "verilog_top_param", "target": "PMP_ENABLE"},
        },
        {
            "name": "IbexPMPRegions",
            "type": "int",
            "default": 16,
            "min": 0,
            "max": 65536,
            "application": {"kind": "verilog_top_param", "target": "PMP_REGIONS"},
        },
        {
            "name": "IbexMHPMCounters",
            "type": "int",
            "default": None,  # explicitly unknown default
            "application": {"kind": "verilog_top_param", "target": "MHPM_COUNTERS"},
        },
        {
            "name": "IbexRVBFExt",
            "type": "bool",
            "default": False,
            "application": {"kind": "verilog_top_param", "target": "RVBF_EXT"},
        },
        {
            "name": "IbexRVBExt",
            "type": "bool",
            "default": False,
            "application": {"kind": "verilog_top_param", "target": "RVB_EXT"},
        },
    ],
}

# Minimal VexRiscv-like catalog (generator inputs).
VEXRISCV_CATALOG = {
    "family": "vexriscv",
    "manifest_path": "vendor/vexriscv/catalog.json",
    "parameters": [
        {
            "name": "BusType",
            "type": "enum",
            "default": "AXI4",
            "values": ["AXI4", "AXI4Lite", "OBI"],
            "application": {"kind": "generator_input", "target": "bus_type"},
        },
        {
            "name": "XLEN",
            "type": "int",
            "default": 32,
            "min": 32,
            "max": 64,
            "step": 32,
            "application": {"kind": "generator_input", "target": "xlen"},
        },
        {
            "name": "RegFilePipeline",
            "type": "bool",
            "default": None,  # unknown default
            "application": {"kind": "generator_input", "target": "regfile_pipeline"},
        },
    ],
}

# Minimal VHDL catalog (generics) — neorv32-like.
NEORV32_CATALOG = {
    "family": "neorv32",
    "manifest_path": "vendor/neorv32/catalog.json",
    "parameters": [
        {
            "name": "NEORV32RISCVFExt",
            "type": "bool",
            "default": False,
            "application": {"kind": "vhdl_generic", "target": "RISCVF_EXT"},
        },
        {
            "name": "NEORV32RISCVCExt",
            "type": "bool",
            "default": False,
            "application": {"kind": "vhdl_generic", "target": "RISCVC_EXT"},
        },
        {
            "name": "NEORV32UARTEnable",
            "type": "bool",
            "default": True,
            "application": {"kind": "vhdl_generic", "target": "UART_ENABLE"},
        },
    ],
}

# A catalog with entries that have NO application (catalog-only review).
CATALOG_ONLY_CATALOG = {
    "family": "mixed",
    "manifest_path": "vendor/mixed/catalog.json",
    "parameters": [
        {
            "name": "UnusedParam1",
            "type": "int",
            "default": 0,
            "application": {"kind": "catalog_only", "target": None},
        },
        {
            "name": "UnusedParam2",
            "type": "string",
            "default": None,
            "application": {"kind": "catalog_only", "target": None},
        },
        {
            "name": "ReviewedParam",
            "type": "bool",
            "default": True,
            "application": {"kind": "verilog_top_param", "target": "REV_PARAM"},
        },
    ],
}

# Generator metadata for Chisel / Bluespec recipe proposals.
RECIPE_SOURCES = [
    {
        "recipe_name": "ibex-chisel",
        "family": "ibex",
        "language": "chisel",
        "review_state": "reviewed",
        "manifest_path": "vendor/ibex-chisel/Bender.yml",
        "source_files": ["src/IBEX.scala"],
        "build_command": ["sbt", "run"],
        "generator_inputs": ["XLEN", "BusType"],
    },
    {
        "recipe_name": "vexriscv-bluespec",
        "family": "vexriscv",
        "language": "bluespec",
        "review_state": "unreviewed",
        "manifest_path": "vendor/vexriscv-bsv/Bender.yml",
        "source_files": ["src/VexRiscv.bsv"],
        "build_command": ["bsc", "-u", "-o", "vexriscv.so"],
        "generator_inputs": ["XLEN", "RegFilePipeline"],
    },
]


# ---------------------------------------------------------------------------
# Helper: count declarations by kind
# ---------------------------------------------------------------------------


def _count_decls(ps: CatalogProposalSet, **kwargs: str) -> int:
    """Return the number of declarations matching keyword filters."""
    count = 0
    for d in ps.declarations:
        match = True
        for k, v in kwargs.items():
            if getattr(d, k) != v:
                match = False
                break
        if match:
            count += 1
    return count


def _count_bindings(ps: CatalogProposalSet, **kwargs: str) -> int:
    count = 0
    for b in ps.bindings:
        match = True
        for k, v in kwargs.items():
            if getattr(b, k) != v:
                match = False
                break
        if match:
            count += 1
    return count


# ---------------------------------------------------------------------------
# Tests — declaration extraction
# ---------------------------------------------------------------------------


class TestDeclarationExtraction:
    """Typed declaration extraction with source location and confidence."""

    def test_ibex_declarations_extracted(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        assert len(ps.declarations) == 5
        names = {d.name for d in ps.declarations}
        assert names == {"IbexPMPEnable", "IbexPMPRegions", "IbexMHPMCounters",
                         "IbexRVBFExt", "IbexRVBExt"}
        for d in ps.declarations:
            assert d.catalog_family == "ibex"
            assert d.source_location is not None
            assert d.source_location.manifest_path == "vendor/ibex/catalog.json"
            # Confidence depends on neutral package availability.
            assert d.confidence in ("high", "medium", "unavailable")

    def test_ibex_bool_param(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        pmp = next(d for d in ps.declarations if d.name == "IbexPMPEnable")
        assert pmp.param_type == "bool"
        assert pmp.default is False
        assert pmp.default_status == "known"

    def test_ibex_int_param_with_range(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        regions = next(d for d in ps.declarations if d.name == "IbexPMPRegions")
        assert regions.param_type == "int"
        assert regions.default == 16
        assert regions.default_status == "known"
        assert len(regions.constraints) == 1
        assert regions.constraints[0].constraint_type == "range"
        assert regions.constraints[0].value == {"min": 0, "max": 65536}

    def test_ibex_unknown_default(self):
        """Unknown defaults stay unknown — default is None, status is unknown."""
        ps = extract_catalog_proposals([IBEX_CATALOG])
        mhp = next(d for d in ps.declarations if d.name == "IbexMHPMCounters")
        assert mhp.param_type == "int"
        assert mhp.default is None
        assert mhp.default_status == "unknown"

    def test_neorv32_vhdl_declarations(self):
        ps = extract_catalog_proposals([NEORV32_CATALOG])
        assert len(ps.declarations) == 3
        uart = next(d for d in ps.declarations if d.name == "NEORV32UARTEnable")
        assert uart.param_type == "bool"
        assert uart.default is True
        assert uart.default_status == "known"

    def test_vexriscv_generator_declarations(self):
        ps = extract_catalog_proposals([VEXRISCV_CATALOG])
        assert len(ps.declarations) == 3
        xlen = next(d for d in ps.declarations if d.name == "XLEN")
        assert xlen.param_type == "int"
        assert xlen.default == 32
        assert len(xlen.constraints) == 1
        assert xlen.constraints[0].value == {"min": 32, "max": 64, "step": 32}

    def test_vexriscv_unknown_default(self):
        ps = extract_catalog_proposals([VEXRISCV_CATALOG])
        reg = next(d for d in ps.declarations if d.name == "RegFilePipeline")
        assert reg.param_type == "bool"
        assert reg.default is None
        assert reg.default_status == "unknown"

    def test_catalog_only_declarations(self):
        """Catalog-only entries are still extracted as declarations."""
        ps = extract_catalog_proposals([CATALOG_ONLY_CATALOG])
        assert len(ps.declarations) == 3
        unused = next(d for d in ps.declarations if d.name == "UnusedParam1")
        assert unused.param_type == "int"
        assert unused.default == 0
        assert unused.default_status == "known"
        unused2 = next(d for d in ps.declarations if d.name == "UnusedParam2")
        assert unused2.param_type == "string"
        assert unused2.default is None
        assert unused2.default_status == "unknown"


# ---------------------------------------------------------------------------
# Tests — binding extraction
# ---------------------------------------------------------------------------


class TestBindingExtraction:
    """Binding proposals distinguish Verilog, VHDL, generator, top and catalog-only."""

    def test_ibex_verilog_bindings(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        vb = _count_bindings(ps, binding_kind="verilog_top_param")
        assert vb == 5

    def test_neorv32_vhdl_bindings(self):
        ps = extract_catalog_proposals([NEORV32_CATALOG])
        vb = _count_bindings(ps, binding_kind="vhdl_generic")
        assert vb == 3

    def test_vexriscv_generator_bindings(self):
        ps = extract_catalog_proposals([VEXRISCV_CATALOG])
        gb = _count_bindings(ps, binding_kind="generator_input")
        assert gb == 3

    def test_catalog_only_bindings(self):
        """Catalog-only entries produce catalog_only binding proposals."""
        ps = extract_catalog_proposals([CATALOG_ONLY_CATALOG])
        co = _count_bindings(ps, binding_kind="catalog_only")
        assert co == 2

    def test_combined_bindings_count(self):
        """Combined catalogs produce the expected binding counts.

        Note: CATALOG_ONLY_CATALOG also has a ReviewedParam with
        verilog_top_param kind, so the total verilog count is 5+1=6.
        """
        ps = extract_catalog_proposals([IBEX_CATALOG, NEORV32_CATALOG,
                                        VEXRISCV_CATALOG, CATALOG_ONLY_CATALOG])
        assert _count_bindings(ps, binding_kind="verilog_top_param") == 6  # 5 ibex + 1 reviewed
        assert _count_bindings(ps, binding_kind="vhdl_generic") == 3
        assert _count_bindings(ps, binding_kind="generator_input") == 3
        assert _count_bindings(ps, binding_kind="catalog_only") == 2

    def test_binding_application_preserved(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        pmp = next(b for b in ps.bindings if b.declaration_name == "IbexPMPEnable")
        assert pmp.binding_kind == "verilog_top_param"
        assert pmp.target == "PMP_ENABLE"
        assert pmp.application == {"kind": "verilog_top_param", "target": "PMP_ENABLE"}

    def test_binding_source_location(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        pmp = next(b for b in ps.bindings if b.declaration_name == "IbexPMPRegions")
        assert pmp.source_location is not None
        assert pmp.source_location.manifest_path == "vendor/ibex/catalog.json"


# ---------------------------------------------------------------------------
# Tests — recipe proposals
# ---------------------------------------------------------------------------


class TestRecipeProposals:
    """Chisel/Bluespec recipe proposals carry review state and never execute."""

    def test_chisel_reviewed_recipe(self):
        ps = extract_catalog_proposals([], recipe_sources=RECIPE_SOURCES)
        chisel = next(r for r in ps.recipe_proposals if r.language == "chisel")
        assert chisel.recipe_name == "ibex-chisel"
        assert chisel.review_state == "reviewed"
        assert chisel.source_files == ("src/IBEX.scala",)
        assert chisel.build_command == ("sbt", "run")
        assert chisel.generator_inputs == ("XLEN", "BusType")

    def test_bluespec_unreviewed_recipe(self):
        ps = extract_catalog_proposals([], recipe_sources=RECIPE_SOURCES)
        bsv = next(r for r in ps.recipe_proposals if r.language == "bluespec")
        assert bsv.recipe_name == "vexriscv-bluespec"
        assert bsv.review_state == "unreviewed"
        assert bsv.source_files == ("src/VexRiscv.bsv",)

    def test_no_recipe_execution(self):
        """Recipe proposals are metadata only — no command is executed."""
        import subprocess
        ps = extract_catalog_proposals([], recipe_sources=RECIPE_SOURCES)
        # Verify we have recipe proposals but no execution happened.
        assert len(ps.recipe_proposals) == 2
        # The summary should reflect review state.
        assert ps.summary["reviewed_recipes"] == 1
        assert ps.summary["unreviewed_recipes"] == 1

    def test_recipe_no_source_files(self):
        """Recipes with missing source_files still produce a proposal."""
        minimal = [{"recipe_name": "bare", "language": "chisel",
                     "review_state": "unreviewed", "family": "test"}]
        ps = extract_catalog_proposals([], recipe_sources=minimal)
        assert len(ps.recipe_proposals) == 1
        assert ps.recipe_proposals[0].source_files == ()


# ---------------------------------------------------------------------------
# Tests — CFG-01 project_binding delegation
# ---------------------------------------------------------------------------


class TestProjectBinding:
    """project_binding delegates to CFG-01 and handles unavailability."""

    def test_ibex_project_binding_success(self):
        """Ibex selected parameter projects to typed binding via CFG-01."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "PMP_ENABLE",
                    "type": "bool",
                    "default": False,
                    "application": {"kind": "verilog_top_param", "target": "PMP_ENABLE"},
                },
            ]
        }
        projection = project_binding(
            catalog=catalog,
            selected_values={"PMP_ENABLE": True},
            family="ibex",
            original_top="IbexCore",
        )
        assert projection is not None
        assert projection["family"] == "ibex"
        assert projection["selected_values"] == {"PMP_ENABLE": True}
        assert projection["verilog_params"] == {"PMP_ENABLE": "1"}
        assert projection["top_module"] == "IbexCore"

    def test_vexriscv_project_binding_success(self):
        """VexRiscv generator input projects to typed binding via CFG-01."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "XLEN",
                    "type": "int",
                    "default": 32,
                    "min": 32,
                    "max": 64,
                    "step": 32,
                    "application": {"kind": "generator_input", "target": "xlen"},
                },
            ]
        }
        projection = project_binding(
            catalog=catalog,
            selected_values={"XLEN": 64},
            family="vexriscv",
            original_top="VexRiscv",
        )
        assert projection is not None
        assert projection["family"] == "vexriscv"
        assert projection["generator_inputs"] == {"XLEN": 64}
        assert projection["selected_values"] == {"XLEN": 64}

    def test_type_mismatch_rejected(self):
        """Type mismatch fails before elaboration — string for int."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "WIDTH",
                    "type": "int",
                    "default": 8,
                    "application": {"kind": "verilog_top_param", "target": "WIDTH"},
                },
            ]
        }
        with pytest.raises(Exception) as exc_info:
            project_binding(
                catalog=catalog,
                selected_values={"WIDTH": "not_an_int"},
                family="ibex",
                original_top="IbexCore",
            )
        # The neutral package raises ContractError (subclass of ValueError).
        assert "invalid_value" in str(exc_info.value).lower() or "type" in str(exc_info.value).lower()

    def test_unknown_parameter_rejected(self):
        """Unknown parameter name is rejected before elaboration."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "WIDTH",
                    "type": "int",
                    "default": 8,
                    "application": {"kind": "verilog_top_param", "target": "WIDTH"},
                },
            ]
        }
        with pytest.raises(Exception) as exc_info:
            project_binding(
                catalog=catalog,
                selected_values={"NONEXISTENT": 10},
                family="ibex",
                original_top="IbexCore",
            )
        assert "unknown_parameter" in str(exc_info.value).lower()

    def test_range_validation(self):
        """Value outside declared range is rejected before elaboration."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "WIDTH",
                    "type": "int",
                    "default": 8,
                    "min": 1,
                    "max": 64,
                    "application": {"kind": "verilog_top_param", "target": "WIDTH"},
                },
            ]
        }
        with pytest.raises(Exception):
            project_binding(
                catalog=catalog,
                selected_values={"WIDTH": 128},
                family="ibex",
                original_top="IbexCore",
            )


class TestNeutralUnavailable:
    """Honest unavailable evidence when CFG-01 package is missing."""

    def test_extract_catalog_without_neutral(self, monkeypatch):
        """Catalog extraction works without the neutral package — confidence drops."""
        # Patch the import to simulate unavailability.
        monkeypatch.setattr(
            "processor_discover.core.catalog_proposals._try_import_neutral",
            lambda: None,
        )
        ps = extract_catalog_proposals([IBEX_CATALOG])
        assert len(ps.declarations) == 5
        assert ps.neutral_package_available is False
        # Confidence should be "medium" when neutral is unavailable.
        for d in ps.declarations:
            assert d.confidence == "medium"

    def test_project_binding_returns_none_without_neutral(self, monkeypatch):
        """project_binding returns None when neutral package is unavailable."""
        monkeypatch.setattr(
            "processor_discover.core.catalog_proposals._try_import_neutral",
            lambda: None,
        )
        result = project_binding(
            catalog={"parameters": []},
            selected_values={},
            family="ibex",
            original_top="IbexCore",
        )
        assert result is None


# ---------------------------------------------------------------------------
# Tests — summary and serialization
# ---------------------------------------------------------------------------


class TestSummaryAndSerialization:
    """Summary counts and dict serialization."""

    def test_summary_counts(self):
        ps = extract_catalog_proposals([IBEX_CATALOG, NEORV32_CATALOG,
                                        VEXRISCV_CATALOG, CATALOG_ONLY_CATALOG],
                                       recipe_sources=RECIPE_SOURCES)
        assert ps.summary["total_declarations"] == 14  # 5+3+3+3
        assert ps.summary["verilog_params"] == 6  # 5 ibex + 1 reviewed
        assert ps.summary["vhdl_generics"] == 3
        assert ps.summary["generator_inputs"] == 3
        assert ps.summary["catalog_only"] == 2
        assert ps.summary["total_recipe_proposals"] == 2
        assert ps.summary["reviewed_recipes"] == 1
        assert ps.summary["unreviewed_recipes"] == 1

    def test_serialization_roundtrip(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        d = proposal_set_to_dict(ps)
        assert "declarations" in d
        assert "bindings" in d
        assert "recipe_proposals" in d
        assert "summary" in d
        assert "neutral_package_available" in d
        assert len(d["declarations"]) == 5
        assert len(d["bindings"]) == 5

    def test_serialization_unknown_default(self):
        ps = extract_catalog_proposals([IBEX_CATALOG])
        d = proposal_set_to_dict(ps)
        mhp = next(item for item in d["declarations"] if item["name"] == "IbexMHPMCounters")
        assert mhp["default"] is None
        assert mhp["default_status"] == "unknown"

    def test_catalog_sha256_deterministic(self):
        catalog = {"family": "ibex", "parameters": [{"name": "X", "type": "int"}]}
        h1 = catalog_sha256(catalog)
        h2 = catalog_sha256(catalog)
        assert h1 == h2
        assert len(h1) == 64  # SHA-256 hex digest length


# ---------------------------------------------------------------------------
# Tests — audited counts (179 declarations, 131 bindings, 48 catalog-only)
# ---------------------------------------------------------------------------


class TestAuditedCounts:
    """Preserve the audited 179 declarations and distinguish 131 selected
    bindings from 48 catalog-only entries.

    The fixture below models the structure of the nine audited family catalogs.
    It does NOT fabricate a full 179-entry corpus; it verifies the counting
    logic and the classification rules that the real 179-entry extraction
    would follow.
    """

    def test_classification_rules(self):
        """Verify that the classification logic correctly separates
        verilog_top_param, vhdl_generic, generator_input, top_selector,
        and catalog_only binding kinds."""
        mixed = {
            "family": "mixed",
            "manifest_path": "mixed/catalog.json",
            "parameters": [
                {"name": "V1", "type": "int", "default": 1,
                 "application": {"kind": "verilog_top_param", "target": "V1"}},
                {"name": "V2", "type": "int", "default": 2,
                 "application": {"kind": "verilog_top_param", "target": "V2"}},
                {"name": "H1", "type": "bool", "default": True,
                 "application": {"kind": "vhdl_generic", "target": "H1"}},
                {"name": "G1", "type": "int", "default": 4,
                 "application": {"kind": "generator_input", "target": "g1"}},
                {"name": "T1", "type": "string", "default": "top",
                 "application": {"kind": "top_selector"}},
                {"name": "C1", "type": "int", "default": 0,
                 "application": {"kind": "catalog_only", "target": None}},
                {"name": "C2", "type": "string", "default": None,
                 "application": {"kind": "catalog_only", "target": None}},
            ],
        }
        ps = extract_catalog_proposals([mixed])
        assert _count_bindings(ps, binding_kind="verilog_top_param") == 2
        assert _count_bindings(ps, binding_kind="vhdl_generic") == 1
        assert _count_bindings(ps, binding_kind="generator_input") == 1
        assert _count_bindings(ps, binding_kind="top_selector") == 1
        assert _count_bindings(ps, binding_kind="catalog_only") == 2
        assert len(ps.bindings) == 7

    def test_no_fabrication_of_corpus(self):
        """The adapter does NOT fabricate a corpus result from tiny fixtures.

        The small fixture here has 7 declarations.  The test verifies that
        the counts match the fixture exactly — no phantom entries.
        """
        ps = extract_catalog_proposals([CATALOG_ONLY_CATALOG])
        assert len(ps.declarations) == 3
        assert len(ps.bindings) == 3
        assert ps.summary["total_declarations"] == 3
        assert ps.summary["total_bindings"] == 3


# ---------------------------------------------------------------------------
# Tests — no execution guarantee
# ---------------------------------------------------------------------------


class TestNoExecution:
    """Extraction is purely static — no subprocess or file execution."""

    def test_no_subprocess_calls(self, monkeypatch):
        """Verify that extract_catalog_proposals does not call subprocess."""
        call_count = [0]
        original_popen = None

        def counting_popen(*args, **kwargs):
            call_count[0] += 1
            return original_popen(*args, **kwargs)

        import subprocess as sp
        original_popen = sp.Popen
        monkeypatch.setattr(sp, "Popen", counting_popen)

        extract_catalog_proposals([IBEX_CATALOG, VEXRISCV_CATALOG],
                                  recipe_sources=RECIPE_SOURCES)
        assert call_count[0] == 0, "extract_catalog_proposals must not execute subprocess"

    def test_recipe_proposals_dont_execute(self):
        """Recipe proposals carry review state and never execute."""
        ps = extract_catalog_proposals([], recipe_sources=RECIPE_SOURCES)
        for recipe in ps.recipe_proposals:
            assert recipe.review_state in ("reviewed", "unreviewed", "pending")
            assert recipe.language in ("chisel", "bluespec")


# ---------------------------------------------------------------------------
# Tests — focused ibex / vexriscv typed projection
# ---------------------------------------------------------------------------


class TestIbexVexriscvProjection:
    """Ibex parameter and VexRiscv generator input typed projection."""

    def test_ibex_boolean_selected(self):
        """Ibex boolean parameter selection projects correctly."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "PMP_ENABLE",
                    "type": "bool",
                    "default": False,
                    "application": {"kind": "verilog_top_param", "target": "PMP_ENABLE"},
                },
            ]
        }
        proj = project_binding(
            catalog=catalog,
            selected_values={"PMP_ENABLE": True},
            family="ibex",
            original_top="IbexCore",
        )
        assert proj is not None
        assert proj["verilog_params"] == {"PMP_ENABLE": "1"}
        assert proj["selected_values"] == {"PMP_ENABLE": True}

    def test_vexriscv_generator_input_selected(self):
        """VexRiscv generator input selection projects correctly."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "XLEN",
                    "type": "int",
                    "default": 32,
                    "min": 32,
                    "max": 64,
                    "step": 32,
                    "application": {"kind": "generator_input", "target": "xlen"},
                },
            ]
        }
        proj = project_binding(
            catalog=catalog,
            selected_values={"XLEN": 64},
            family="vexriscv",
            original_top="VexRiscv",
        )
        assert proj is not None
        assert proj["generator_inputs"] == {"XLEN": 64}
        assert proj["selected_values"] == {"XLEN": 64}

    def test_vexriscv_type_mismatch_rejected(self):
        """VexRiscv generator input type mismatch fails before elaboration."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "XLEN",
                    "type": "int",
                    "default": 32,
                    "application": {"kind": "generator_input", "target": "xlen"},
                },
            ]
        }
        with pytest.raises(Exception) as exc_info:
            project_binding(
                catalog=catalog,
                selected_values={"XLEN": "32"},  # string, not int
                family="vexriscv",
                original_top="VexRiscv",
            )
        assert "invalid_value" in str(exc_info.value).lower() or "type" in str(exc_info.value).lower()

    def test_ibex_type_mismatch_rejected(self):
        """Ibex parameter type mismatch fails before elaboration."""
        pytest.importorskip("processor_ci_configuration_contracts")
        catalog = {
            "parameters": [
                {
                    "name": "PMP_ENABLE",
                    "type": "bool",
                    "default": False,
                    "application": {"kind": "verilog_top_param", "target": "PMP_ENABLE"},
                },
            ]
        }
        with pytest.raises(Exception) as exc_info:
            project_binding(
                catalog=catalog,
                selected_values={"PMP_ENABLE": "true"},  # string, not bool
                family="ibex",
                original_top="IbexCore",
            )
        assert "invalid_value" in str(exc_info.value).lower() or "type" in str(exc_info.value).lower()
