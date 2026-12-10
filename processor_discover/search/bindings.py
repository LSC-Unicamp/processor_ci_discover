"""Reviewed, read-only dispositions for the 48 unbound rows.

This table describes possible inputs; it does not select values, edit source,
or claim that a compiler or generator accepted a choice.  Source references
below are relative to the named family's RV-Bench core checkout.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping

from processor_discover.search.catalog_parameters import CatalogParameterLedger


@dataclass(frozen=True)
class BindingDisposition:
    catalog_id: str
    family: str
    name: str
    status: str
    input_class: str
    binding: Mapping[str, str] | None
    reason: str
    evidence_refs: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BindingReview:
    denominator: int
    rows: tuple[BindingDisposition, ...]
    source_only_declarations: tuple[Mapping[str, Any], ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        return {status: sum(row.status == status for row in self.rows)
                for status in ("searchable", "unsupported", "unknown")}


# id -> (disposition, input class, extra source reference, reason).
# Only reviewed searchable classes receive their exact source-declared name
# as a target; every other row deliberately has no executable binding.
_REVIEW: dict[int, tuple[str, str, str, str]] = {}


def _add(numbers: tuple[int, ...], status: str, input_class: str,
         source: str, reason: str) -> None:
    for number in numbers:
        if number in _REVIEW:
            raise AssertionError(f"duplicate binding review: {number}")
        _REVIEW[number] = (status, input_class, source, reason)


_add((132, 133, 134, 135, 136), "searchable", "hdl_top_parameter",
     "RS5/rtl/RS5.sv:25-51", "RS5 declares this parameter on its module header")
_add((137, 138, 139, 140, 141, 142), "searchable", "hdl_top_parameter",
     "biriscv/src/top/riscv_top.v:37-55", "riscv_top declares this parameter on its module header")
_add((143,), "searchable", "hdl_top_parameter",
     "darkriscv/rtl/darkriscv.v:56-60", "darkriscv declares CPTR on its module header")

_add((144, 147), "searchable", "stage_macro",
     "darkriscv/rtl/config.vh:70-131", "commented source define is consumed by conditional HDL")
_add((145,), "unknown", "stage_macro",
     "darkriscv/rtl/config.vh:90,522-527",
     "zero in the catalog means no threads, while defining THREADS=0 enables threading")
_add((146,), "unknown", "stage_macro",
     "darkriscv/rtl/config.vh:113-116", "MAC16X16 is inside COPROCESSOR gating; the complete selectable input is unresolved")
_add((148, 149, 151), "unsupported", "source_edit_only",
     "darkriscv/rtl/config.vh:203-259", "source header defines this value unconditionally; a stage define cannot replace it")
_add((150, 152), "unknown", "stage_macro",
     "darkriscv/rtl/config.vh:225-230,406-489", "conditional header definitions may override or depend on other switches")
_add((153,), "searchable", "stage_macro",
     "darkriscv/rtl/config.vh:514-518", "ifndef guard permits an authored compiler define")

_add((154, 155, 156, 161), "unknown", "generator_recipe_input",
     "Flute/src_Core/CPU; builds/Resources/mkBuild_Dir.py",
     "BSV compile defines need a reviewed generator recipe and value translation")
_add((162,), "unknown", "generator_recipe_input",
     "Flute/src_Core/Core/Fabric_Defs.bsv:37-58",
     "FABRIC32/FABRIC64 BSV defines need a reviewed recipe and enum translation")
_add((157,), "unknown", "generator_recipe_input",
     "Flute/src_Core/Cache_Config/*_args.yaml", "YAML value is present, but no selectable recipe argument is established")
_add((158,), "unsupported", "source_edit_only",
     "Flute/src_Core/CPU/Branch_Predictor_NORMAL.bsv; Branch_Predictor_NULL.bsv",
     "choice requires source-file substitution; no reviewed selectable input exists")
_add((159, 160), "unsupported", "internal_constant",
     "Flute/src_Core/Near_Mem_VM_WT_L1/TLB.bsv:100,112",
     "BSV typedef is fixed in source; no external input exists")
_add((163,), "unknown", "generator_recipe_input",
     "Flute/builds/Resources/mkBuild_Dir.py:146-166",
     "tohost is an authored recipe option, but selected generation/effective RTL mapping is unreviewed")

_add((164, 165), "searchable", "hdl_top_parameter",
     "Grande-Risco-5/rtl/core/Grande_Risco5.sv:1-8",
     "Grande_Risco5 declares this parameter on its module header")
_add((166, 167), "searchable", "stage_macro",
     "Grande-Risco-5/rtl/core/defines.vh:2-3; rtl/core/fpu.sv:1; rtl/core/bmu.sv:1",
     "header definition is commented and guarded source consumes compiler define")
_add((168, 169), "searchable", "hdl_top_parameter",
     "ibex/rtl/ibex_top.sv:15-42", "ibex_top declares this parameter on its module header")

_add((170, 171), "unsupported", "internal_generic",
     "neorv32/rtl/core/neorv32_top.vhd:482-483",
     "CPU generic is driven by an internal index or derived constant, not a top generic")
_add((172, 173, 174), "unknown", "internal_generic",
     "neorv32/rtl/core/neorv32_top.vhd:484-486",
     "CPU generic is derived by the top; an equivalent selectable top input needs separate review")
_add((175, 177, 178), "searchable", "vhdl_top_generic",
     "neorv32/rtl/core/neorv32_top.vhd:63,71,75; :512,523,526",
     "same-name top generic is forwarded to neorv32_cpu")
_add((176,), "unknown", "internal_generic",
     "neorv32/rtl/core/neorv32_top.vhd:275,519",
     "CPU_TRACE_EN is derived from top trace switches; no exact direct binding")
_add((179,), "unsupported", "source_edit_only",
     "vexriscv/GenSmallest.scala resetVector; IBusCachedPlugin.scala:28",
     "Scala recipe literal or plugin default has no reviewed selectable input")

_NAMES = (
    "DEBUG", "PROFILING", "Environment", "START_ADDR", "LLEN",
    "SUPPORT_REGFILE_XILINX", "MEM_CACHE_ADDR_MIN", "MEM_CACHE_ADDR_MAX",
    "NUM_BTB_ENTRIES_W", "NUM_BHT_ENTRIES_W", "NUM_RAS_ENTRIES_W", "CPTR",
    "__BIG__", "__THREADS__", "__MAC16X16__", "__FLEXBUZZ__",
    "__RESETPC__", "__HARVARD__", "__CDEPTH__", "MLEN",
    "__RMW_CYCLE__", "__UARTSPEED__", "ISA_C", "SHIFT", "MULT",
    "CWords_per_CLine", "Branch_Predictor", "TLB1_Size", "TLB2_Size",
    "INCLUDE_TANDEM_VERIF", "FABRIC", "WATCH_TOHOST", "BOOT_ADDRESS",
    "CLK_FREQ", "ENABLE_FPU", "ENABLE_BMU", "LockstepOffset", "DmBaseAddr",
    "HART_ID", "VENDOR_ID", "BOOT_ADDR", "DEBUG_PARK_ADDR",
    "DEBUG_EXC_ADDR", "RISCV_ISA_Zmmul", "CPU_TRACE_EN",
    "CPU_RF_ARCH_SEL", "PMP_MIN_GRANULARITY", "reset_vector",
)
_FAMILIES = (
    (132, 136, "RS5"), (137, 142, "biriscv"),
    (143, 153, "darkriscv"), (154, 163, "flute"),
    (164, 167, "grande-risco-5"), (168, 169, "ibex"),
    (170, 178, "neorv32"), (179, 179, "vexriscv"),
)


def classify_unbound(ledger: CatalogParameterLedger, *,
                     source_only_declarations: tuple[Mapping[str, Any], ...] = ()) -> BindingReview:
    """Classify exact frozen IDs without changing the 179-row denominator.

    Source-only declarations are passed through separately and never counted
    as catalog rows.  Unknown IDs or a changed ledger fail closed.
    """
    unbound = tuple(row for row in ledger.parameters if row.is_unbound)
    expected = {f"parameter:{number:03d}" for number in range(132, 180)}
    all_ids = {f"parameter:{number:03d}" for number in range(1, 180)}
    if (ledger.denominator != 179 or len(ledger.parameters) != 179
            or {row.id for row in ledger.parameters} != all_ids or len(unbound) != 48):
        raise ValueError("expected frozen 179-row ledger with 48 unbound rows")
    if {row.id for row in unbound} != expected or set(_REVIEW) != set(range(132, 180)):
        raise ValueError("unbound IDs differ from reviewed Phase 8C rows")
    if any(row.parameter != _NAMES[int(row.id.split(":")[1]) - 132] for row in unbound):
        raise ValueError("unbound names differ from reviewed Phase 8C rows")
    if any(row.family != family for first, last, family in _FAMILIES
           for row in unbound if first <= int(row.id.split(":")[1]) <= last):
        raise ValueError("unbound families differ from reviewed Phase 8C rows")
    result = []
    for row in unbound:
        status, input_class, source, reason = _REVIEW[int(row.id.split(":")[1])]
        binding = None
        if status == "searchable":
            if input_class == "stage_macro":
                binding = {"kind": "stage_define", "stage": "simulation", "target": row.parameter,
                           "neutral_path": "tool_options.simulation.defines"}
            elif input_class in {"hdl_top_parameter", "vhdl_top_generic"}:
                binding = {"kind": "vhdl_generic" if input_class == "vhdl_top_generic"
                           else "verilog_top_param", "target": row.parameter}
            else:
                raise ValueError(f"searchable input class lacks reviewed binding: {input_class}")
        result.append(BindingDisposition(
            catalog_id=row.id, family=row.family, name=row.parameter,
            status=status, input_class=input_class, binding=binding,
            reason=reason, evidence_refs=(row.catalog_source_ref, source,
                                         row.audit_evidence_references),
        ))
    return BindingReview(ledger.denominator, tuple(result), tuple(source_only_declarations))
