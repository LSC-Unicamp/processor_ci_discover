# Verilog/SystemVerilog representative audit

This is the deterministic, pristine-source checkpoint for the 15 selected RV-Bench configurations. Discover received no reference top, source list, flags, parameters, MCP proposal, or agent correction. The reference was inspected only after each run. RV-Bench is pinned at `bc479527debe00bee704f16a86b2ae739114adad` and the baseline Discover revision is `5022376`. Raw baseline reports and logs are under `/home/gabcro/orca/evaluations/discover-verilog-sv/representative-baseline-20261204`.

The first baseline produced six lint-validated reference tops: `darkriscv`, `tinyriscv`, `serv`, `cv32e40s`, `Croc`, and `Fahad-Habib_RISC-V-Single-Cycle-Processor`. These are **validation outcomes**, not proven configuration equivalence. In several cases the explicit selected file set is much shorter than the reference set; Verilator can resolve included or searched modules implicitly, so the exact effective closure needs independent review. `Croc` also lacks the reference `VERILATOR` and `COMMON_CELLS_ASSERTS_OFF` defines. The Fahad reference has `PROCESSOR_CI`, which does not appear in the current source text but remains a recorded difference.

| Configuration | Pristine autonomous observation | Demonstrated disposition |
| --- | --- | --- |
| `picorv32` | HDL candidates linted; the selected FuseSoC preparation tool is unavailable | Environment/preparation limited; a successful HDL lint alone does not complete the job |
| `darkriscv` | Reference `darkriscv` selected and linted; 1 explicit file versus 2 reference files | Reference-top validation; source equivalence unproven |
| `tinyriscv` | Reference `tinyriscv` selected and linted; 2 explicit files versus 16 reference files | Reference-top validation; source equivalence unproven |
| `serv` | Reference `serv_top` selected and linted; 1 explicit file versus 12 reference files | Reference-top validation; source equivalence unproven |
| `riscv-multi-core-lotr` | First run failed with a source checkout named `source`; a corrected fresh checkout selected `core_4t` | Harness path artifact, then reference-top validation; not a Discover fix |
| `ibex` | Global ambiguous package stopped candidate execution | General source-plan issue, then candidate-preservation issue; focused reevaluation selected and linted `ibex_top` |
| `ibex_min` | Same baseline gate as `ibex` | Focused reevaluation selected and linted `ibex_top`; the reference's six experiment-specific parameter selections remain unselected |
| `cv32e40p` | Global package ambiguity and unrelated test/formal includes stopped candidates | Focused source-plan change allowed `cv32e40p_core` to lint |
| `cv32e40s` | Reference `cv32e40s_core` selected and linted; 5 explicit files versus 50 reference files | Reference-top validation; source equivalence unproven |
| `Croc` | `croc_soc` selected after two failed candidates | Reference-top lint; required reference defines and effective source closure differ |
| `cva6` | Global package/include diagnostics stopped candidate execution; Bender dependency checkouts are absent | Source-plan change exposed candidate validation, but an unrelated small gate validated while `cva6` still lacked dependencies; preparation-dependent for the reference design |
| `Cores-VeeR-EH1` | `veer_wrapper` absent from first five autonomous candidates; guided top still failed on generated headers | Preparation-dependent and separate top-ranking limit |
| `airisc_core_complex` | Global source plan has missing include and outside-root relative path | Fail-closed path boundary preserved; no candidate validated |
| `Fahad-Habib_RISC-V-Single-Cycle-Processor` | `Processor` selected and linted; 1 explicit file versus 11 reference files | Reference-top validation; source/define equivalence unproven |
| `Vroom` | `chip` candidate present but failed; guided `chip` also failed on generated inputs | Preparation-dependent |

## Bounded changes and reevaluation

The baseline exposed two general deterministic bugs. First, a broad heuristic source scan treated ambiguous packages and missing includes in unrelated files as a global fatal condition, preventing every candidate from running. Revision `5bdf2da` defers only those two diagnostic classes to candidate validation for heuristic multi-file scans; explicit manifests and unsafe paths retain their strict gates. Focused tests passed, and fresh runs allowed `cv32e40p_core` and the ibex candidates to execute. Second, the CPU-top filter discarded the ranked repository wrapper `ibex_top` before validation and then selected `ibex_wb_stage`. Revision `d74d5c1` preserves a bounded exact repository-top name; focused tests passed and fresh `ibex` and `ibex_min` runs selected and linted `ibex_top`.

The fixes do not establish architectural behavior, and neither resolves unprepared CVA6 or VeeR sources. No per-core source lists, defines, or reference tops were added to Discover. Later corpus assessment must keep compilation success, reference equivalence, and preparation limits distinct.

The final 15-case harness checkpoint on the two fixed algorithms produced 11 validated candidates: ten selected the reference top and CVA6 selected an unrelated small module. The conservative equivalence check keeps the ten top-matching cases partial because source, flag, include, language, or parameter agreement is not proven. CVA6, VeeR EH1, and Vroom are preparation-dependent; PicoRV32 is environment-limited by unavailable FuseSoC; and AIRISC remains a partial deterministic case with a fail-closed outside-root path. The checkpoint is evidence for the bounded changes and cohort launch, not a claim of 10 reproduced reference configurations.
