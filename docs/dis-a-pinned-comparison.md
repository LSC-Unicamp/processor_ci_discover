# DIS-A Pinned Effective-Job Comparison

## Scope

Read-only evidence assignment for the remaining DIS-A / DIS-01 pinned effective-job
comparison. Works only in the child path `discover-dis-a-pinned-jobs-v1`. Compares
candidate `source_sets` proposals (base/authored/stage/library) against independently
captured native effective-job inputs from the CFG-02 legacy baseline and the actual
source roots.

## Verification

- **pwd:** `/home/gabcro/orca/workspaces/processor_ci_discover/discover-dis-a-pinned-jobs-v1`
- **branch:** `gabcro/discover-dis-a-pinned-jobs-v1`
- **base:** `c880bd4` (Close DIS-C provisional report evidence and retain DIS-B review gate)
- **clean:** yes (no uncommitted changes at start)

### Pinned source roots

| Core | Path | Revision | Status |
| --- | --- | --- | --- |
| ibex | `/home/gabcro/Code/Processor_CI/RV-Bench/cores/ibex` | `19592a1f` | present, untracked `obj_dir/` |
| neorv32 | `/home/gabcro/Code/Processor_CI/RV-Bench/cores/neorv32` | `35253506` | present, clean |
| VexRiscv | `/home/gabcro/Code/Processor_CI/RV-Bench/cores/VexRiscv` | `2130484f` | present, clean |

All three revisions match the task specification. ibex has an untracked `obj_dir/`
from prior runs; neorv32 and VexRiscv are clean.

### DIS-01 criteria (frozen)

From `docs/remaining-implementation-plan.md` and `docs/cross-tool-implementation-plan.md`:

> **DIS-01 / DIS-A:** Pinned ibex, neorv32 and generated VexRiscv roles/order/library
> or explicit unavailable evidence match reviewed effective jobs in order.

Acceptance requires:
1. Exact-path exclusion then ordered inclusion, with duplicate/missing/unknown exclusion
   and unsupported mixed-language rejection.
2. Pinned ibex SV order, neorv32 VHDL libraries, and generated VexRiscv authored/generated
   split match reviewed effective jobs.
3. Failed lint preserves source list/diagnostics; no standalone candidate is misclassified
   as released config.

### DIS-A source-set proposal API

Uses `propose_source_sets(repo_root, files, source_files, simulation_files, default_library)`
from `processor_discover.core.api`. The API:
- Validates all base/authored paths exist in the repo root (or are listed as generated).
- Derives simulation effective files by exact-path exclusion from base, then ordered
  inclusion of new paths.
- Assigns VHDL library tags (default_library or library_overrides).
- Classifies file languages.
- Returns `proposed`, `invalid` (with errors), or `blocked` status.

### Native effective-job inputs

From the CFG-02 legacy baseline (`cfg02-legacy-baseline-v1.json`), each case carries:
- `normal_rtl`: ordered base RTL list
- `simulation_rtl`: ordered simulation RTL list
- `authored_sources`: ordered authored source list
- `top_module`, `march`, `two_memory`, `language_version`

### Bounded neutral comparison

The accepted neutral shadow API (`load_legacy` + `compare`) independently projects the
same 23 bounded fields. All three cases show 23 equal bounded fields with zero
differences at the bounded neutral level. This comparison is **not** the DIS-A source-role
comparison; it confirms the raw config digests match the baseline.

## Comparison Results

### Case 1: ibex — SV source order

**Disposition: difference**

| Evidence | Value |
| --- | --- |
| Config | `/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/ibex.json` (SHA-256 matches baseline) |
| Source root | `/home/gabcro/Code/Processor_CI/RV-Bench/cores/ibex` rev `19592a1f` |
| Native normal_rtl | 58 SystemVerilog files, ordered |
| Native simulation_rtl | 8 SystemVerilog files, ordered |
| Native authored_sources | 0 |
| DIS-A status | `invalid` |
| DIS-A errors | `simulation_order_unrepresentable: exact exclusion then ordered inclusion changes order` |
| DIS-A files | 58 |
| DIS-A source_files | 0 |
| DIS-A simulation.effective | 8 (preserves base order, not sim_files order) |
| DIS-A vhdl.default_library | None (all SystemVerilog) |
| Bounded neutral | 23 equal, 0 differences |

**Reason:** The DIS-A simulation stage model derives effective files by excluding paths
from the base list and then including new paths in order. The native `sim_files` for ibex
is an 8-file subset of the 58-file base list, but the simulation files appear in a
**different order** than they do in the base list. DIS-A preserves base order for the
excluded subset, producing an effective list that matches the native set but not the
native order. This is a genuine difference in the simulation stage delta.

The smallest original gate remaining is the simulation order preservation rule: DIS-A's
"exclude then include" model cannot represent an arbitrary reordering of a subset of base
files. The 23 bounded neutral fields (normal_rtl, top_module, march, two_memory, etc.) all
match; only the simulation_rtl order differs.

### Case 2: neorv32 — VHDL libraries

**Disposition: equal**

| Evidence | Value |
| --- | --- |
| Config | `/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/neorv32.json` (SHA-256 matches baseline) |
| Source root | `/home/gabcro/Code/Processor_CI/RV-Bench/cores/neorv32` rev `35253506` |
| Native normal_rtl | 20 VHDL files, ordered |
| Native simulation_rtl | 20 VHDL files (same as normal_rtl) |
| Native authored_sources | 0 |
| Native work_library | `neorv32` |
| DIS-A status | `proposed` |
| DIS-A errors | (none) |
| DIS-A files | 20 VHDL files |
| DIS-A source_files | 0 |
| DIS-A simulation.effective | 0 (defaults to files when no sim_files) |
| DIS-A vhdl.default_library | `neorv32` |
| Bounded neutral | 23 equal, 0 differences |

**Reason:** The DIS-A proposal matches the native effective job exactly. All 20 VHDL files
are present in the repo, the default VHDL library is `neorv32` (matching the config's
`work_library` field), there are no authored sources, and no simulation delta is needed
(the config has no `sim_files`, so simulation defaults to the base files). The VHDL-only
library proposal is correct and complete.

### Case 3: VexRiscv — authored/generated split

**Disposition: blocked**

| Evidence | Value |
| --- | --- |
| Config | `/home/gabcro/Code/Processor_CI/RV-Bench/config/cores/VexRiscv.json` (SHA-256 matches baseline) |
| Source root | `/home/gbcro/Code/Processor_CI/RV-Bench/cores/VexRiscv` rev `2130484f` |
| Native normal_rtl | 1 generated VHDL file (`VexRiscv.v`) |
| Native simulation_rtl | 1 file (same as normal_rtl) |
| Native authored_sources | 11 Scala files (including duplicate `MuraxUtiles.scala`) |
| Native top_module | `VexRiscv` |
| Native march | `rv32im` |
| Native two_memory | true |
| DIS-A status | `invalid` |
| DIS-A errors | `missing_base: VexRiscv.v`, `duplicate_authored: src/main/scala/vexriscv/demo/MuraxUtiles.scala` |
| DIS-A files | 0 (VexRiscv.v missing from repo) |
| DIS-A source_files | 10 (duplicate removed) |
| DIS-A simulation.effective | 0 |
| DIS-A vhdl.default_library | None |
| Bounded neutral | 23 equal, 0 differences |

**Reason:** The DIS-A proposal is blocked on two independent issues:

1. **Missing generated RTL:** `VexRiscv.v` is the generated output of the SBT build
   (`pre_script: sbt ... runMain vexriscv.demo.VexRiscvCachedWishboneForSim`). The file
   does not exist in the checked-out repo. DIS-A's base-file validation rejects it as
   missing. Without the generated artifact, the authored/generated split cannot be
   validated.

2. **Duplicate authored entry:** The config's `source_files` list contains
   `src/main/scala/vexriscv/demo/MuraxUtiles.scala` twice. DIS-A's duplicate detection
   rejects the config as invalid.

The smallest original gate remaining is the generated-file handling: DIS-A currently
requires all base files to exist in the repo root. Generated RTL (produced by SBT/Chisel)
is not available without executing the generator, which is outside the read-only scope.
The duplicate authored entry is a config data quality issue that DIS-A correctly rejects.

## Summary

| Case | Core | Disposition | Key Evidence |
| --- | --- | --- | --- |
| 1 | ibex | **difference** | Simulation order differs; DIS-A preserves base order, native specifies different order for 8-file subset |
| 2 | neorv32 | **equal** | 20 VHDL files with neorv32 library match native effective job exactly |
| 3 | VexRiscv | **blocked** | Generated RTL (VexRiscv.v) absent from repo; duplicate authored entry |

- **23 bounded neutral fields** match for all three cases (confirmed via accepted neutral shadow API).
- **DIS-A source-role comparison** shows 1 equal, 1 difference, 1 blocked.
- The ibex difference is a simulation-stage-order limitation in DIS-A's exclusion-then-inclusion model.
- The VexRiscv block is a generated-RTL availability issue; execution of the SBT generator is required to validate the authored/generated split.
- The neorv32 case is fully equal: VHDL libraries, source order, and library proposal all match.

## Limitations

- No 202-case corpus run was made. This comparison covers only the three DIS-A pinned
  cores (ibex, neorv32, VexRiscv).
- No compiler campaign, corpus execution, or toolchain invocation was performed.
- The ibex simulation order difference is a DIS-A model limitation, not a config error.
- The VexRiscv block requires SBT generation to resolve; the generated VHDL is the
  native effective-job input but is not present in the checked-out repo.
- DIS-D publication remains gated by CFG-02 and deferred 5C-2 per the task specification.

## Files

- `docs/dis-a-pinned-comparison.md` — this document (evidence assignment)
- `tests/test_dis_a_pinned_comparison.py` — focused test for the DIS-A pinned comparison
  against actual independent evidence (no synthetic equality)
