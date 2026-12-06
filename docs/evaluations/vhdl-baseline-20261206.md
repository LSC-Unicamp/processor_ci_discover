# Deterministic VHDL baseline, 2026-12-06

The RV-Bench release selection has 202 configurations. Seventeen have authored
VHDL inputs, including NOEL-V and ReonV, whose flat reference entries specify
per-file GHDL libraries. `riscv_vhdl` lists SystemVerilog reference
inputs and is outside this authored-VHDL cohort. All 17 selected reference
files exist at their pinned source revisions. No source preparation or MCP
assistant was used. Discover received a pristine Git checkout, repository URL,
and configuration key, with no reference top, files, libraries, flags, or
parameters. Separate guided diagnostics supplied only the reference top.
Several VHDL reference configurations declare RV-Bench patches. Those patches
were absent from this pristine baseline; see the
[source-planning follow-up](vhdl-source-planning-followup-20261206.md) for the
NOEL-V/ReonV patched-validation comparison and corrected evaluator metadata.

The reusable evaluator is `scripts/evaluate_rvbench_vhdl.py`. It preserves
reports, candidates, configs, and logs under two bounded runs:

- [First ten cases](/home/gabcro/orca/evaluations/discover-vhdl/representative-baseline-966e7b1-20261206/manifest.json), harness `966e7b1`.
- [Remaining seven cases](/home/gabcro/orca/evaluations/discover-vhdl/remaining-baseline-9d31ac1-20261206/manifest.json), harness `9d31ac1`.
- [Corrected combined comparison](/home/gabcro/orca/evaluations/discover-vhdl/baseline-audit-20261206.json), computed with `9d31ac1` without rerunning successful cases.

Both runs used Discover implementation `7ec3538`, GHDL 6.0.0, two concurrent
jobs, four attempted candidates per case, and a 90-second per-run timeout.
The harness revision changed only to stop treating flat reference paths as
an assertion of library `work`. Validation means GHDL analysis/elaboration,
not behavioral correctness.

| Reference config | Autonomous result | Observed limit |
| --- | --- | --- |
| RPU | Reference top validated | Same 11 paths; different valid order. |
| Rudi-RV32I | Reference top validated | Same 11 paths; different valid order. |
| T02x | Reference top validated | Same seven paths and order. |
| T03x | Reference top validated | Same seven paths; different valid order. |
| f32c | Reference top validated | Same seven paths; different valid order. |
| harv | Reference top validated | Same 13 paths; different valid order. |
| leaf | Reference top validated | Same 17 paths; different valid order. |
| neorv32 | Reference top validated | Same 20 paths; different valid order; Discover assigned the GHDL `neorv32` library, while the flat reference does not state a library. |
| neorv32_max | Reference top validated | Same 20 paths. Reference's 28 experiment-selected generics were not supplied to Discover; this is a validated default selection, not reproduction of the max variant. |
| neorv32_min | Reference top validated | Same 20 paths. Reference's 14 experiment-selected generics were not supplied to Discover; this is a validated default selection, not reproduction of the min variant. |
| riscv-hls | Reference top validated | Same three paths; different valid order. |
| potato | Alternate `pp_core` validated; failed `pp_potato` candidate preserved | The reference top's candidate has the same 24 files but places `pp_execute` before its direct-entity dependencies. GHDL reports `pp_alu_mux` and others missing. Native reference order analyzes and elaborates with strict binding. General VHDL ordering gap. |
| ORCA | Blocked; guided top also blocked | Discover's `orca` closure omits `oimm_throttler.vhd` and puts `cache_controller.vhd` before `cache.vhd` and `bram_sdp_write_first.vhd`; component binding fails. The upstream `ip/orca/hdl/Filelist` names the missing file. Native reference order analyzes and elaborates with strict binding. General dependency and ordering gap. |
| NOEL-V | Blocked; guided top also blocked | Reference top `noelvcpu` is present, but Discover selects 1,034 file occurrences (586 distinct), including unrelated design/testbench VHDL, versus 108 reference files. Analysis cannot find library `grlib`; the reference gives explicit `grlib`, `gaisler`, and `techmap` libraries. General multi-library and closure-selection gap. |
| ReonV | Blocked; guided top also blocked | Reference top `leon3x` is absent from autonomous candidates under the four-attempt budget. Guided selection reaches it but chooses 926 file occurrences (483 distinct) versus 109 reference files and fails for missing `grlib`. Candidate ranking/preservation plus multi-library and closure-selection gaps. |
| T13x | Alternate `DSP_Unit` validated; failed reference-top candidate preserved | The 17-occurrence candidate repeats two files and fails strict GHDL binding for `instr_rvalid_WB`. The native 15-file order elaborates only without `--warn-error=binding`; adding Discover's strict binding flag reproduces the same failure. This is a validation-policy difference, not evidence of a repairable source-order failure by itself. |
| F03x | Alternate `CSR_Unit` validated; failed reference-top candidate preserved | Candidate repeats its top file and reaches a source interface-width error at `RTL-Processing_Pipeline_TMR.vhd:297`. The native nine-file order produces the same error with or without strict binding. This is a source/reference limitation; duplicate source occurrence remains a separate planner quality issue. |

Totals: 11/17 autonomous runs validated the reference top with the same
reference file multiset. Three more validated an alternative top while
preserving a failed reference-top candidate. Three were blocked. The 11
matching-top configurations are not a claim that the two NEORV32 experiment
variants were inferred or that any core is behaviorally qualified.

Native-source diagnostics for F03x, T13x, potato, and ORCA are saved as
[/home/gabcro/orca/evaluations/discover-vhdl/native-reference-diagnostics-20261206.json](/home/gabcro/orca/evaluations/discover-vhdl/native-reference-diagnostics-20261206.json)
and the strict-binding repeat as
[/home/gabcro/orca/evaluations/discover-vhdl/native-reference-strict-binding-20261206.json](/home/gabcro/orca/evaluations/discover-vhdl/native-reference-strict-binding-20261206.json).
The unsupported historical `--latches` reference flag was omitted from those
diagnostic GHDL commands; GHDL 6.0.0 rejects that flag before source analysis.
The diagnostic flags and omissions are recorded in each artifact.

The strongest deterministic improvement target is VHDL source closure and
ordering: potato and ORCA both pass the same strict GHDL gate in native order.
GRLIB library assignment and selective source planning form a separate large
project gap. F03x's source error and T13x's strict-binding mismatch should
remain explicit limitations instead of being counted as ordinary Discover
source-discovery defects.
