# Scala/Chisel deterministic cohort, 2026-12-09

This checkpoint covers all 29 Scala-source configurations in RV-Bench's 202-key release selection. Discover ran without MCP, an LLM fallback, a reference top, a reference file list, or a reference generator command. The evaluation caller supplied SHA-pinned offline host tools and applied a declared RV-Bench patch where one exists. The original RV-Bench configurations and source checkouts were not edited. Results prove the recorded frontend lint gate, not processor behavior or variant equivalence beyond the explicitly checked top and source evidence.

## NutCore alternative

In the patched NutShell source tree, autonomous Discover selected and linted the NutShell SoC first. It also retained NutCore as a distinct fallback candidate, extracted its ordered 58-file generated RTL closure, and ran a separate successful Verilator 5.054 lint job. Those 58 files exactly match the RV-Bench NutCore reference order. The standalone `NutShell_NutCore_success.json` and schema-valid report are in [the saved NutShell discovery directory](/home/gabcro/orca/evaluations/discover-scala/alternative-nutcore-20261207/output/discovery/NutShell/report.json). NutShell remains the primary candidate; the reference top is a validated alternative.

## Cohort result

The 26 configurations beyond VexRiscv, chiselv, and NutShell were run through [the prepared cohort manifest](/home/gabcro/orca/evaluations/discover-scala/prepared-corrected-all-20261207/manifest.json). Fuxi, microrv32, and yatcpu were then [rerun after the fallback publication fix](/home/gabcro/orca/evaluations/discover-scala/fallback-reeval-20261209/manifest.json). The first manifest used Discover `42d8271`; the focused rerun used `c813085`. The evaluator's read-only alternative-artifact comparison was corrected at `7d04dea`. Each manifest records the RV-Bench and source revisions, tool pins, patches, commands, timeout, and saved reports. The 26-case run used two workers, a 150-second per-case budget, and at most three candidates.

| Result | Configurations | Count |
| --- | --- | ---: |
| Reference top validated as primary | VexRiscv, patched chiselv, riscv-self, yatcpu, vexriscv_intermediate, vexriscv_maximum, vexriscv_minimal | 7 |
| Reference top validated and saved as alternative | patched NutShell, microrv32, riscv-mini | 3 |
| A different top validated; reference top absent | Fuxi (`Core`), mr1 (`Fetch`) | 2 |
| Generator or preparation blocked before usable RTL validation | The 17 cases below | 17 |

Thus 10/29 meet the current matching-reference-top acceptance rule. Another 2/29 have a validated configuration for a different top. The remaining 17/29 did not establish a usable RTL validation result; they are not counted as HDL dependency or top-ranking failures without a generated source closure.

## Remaining 17 cases

| Case(s) | Observed boundary | Disposition |
| --- | --- | --- |
| MagiCore, NaxRiscv, VexiiRiscv, nucleusrv | Discover selected a source-owned Mill wrapper that attempted to download Mill 0.9.8, 0.11.6, 1.1.0, or 1.4.0 inside the offline sandbox. The benchmark's pinned tool profile for these cases is SBT. | Generator recipe/tool choice differs from the reference; selected Mill is unavailable offline. |
| Rift2Core, riscv-boom | Discover selected SBT while the benchmark's pinned profile uses Mill. The SBT invocation tried unavailable network repositories. | Generator recipe/tool choice differs from the reference. |
| saturn, shuttle | Discover selected an unpinned SBT invocation while the benchmark's pinned profile uses Mill; the selected launcher failed to create its isolate. | Generator recipe/tool choice differs from the reference. |
| homemade-riscv, learn-rv32i-asap | SBT launched with the corrected local mirror but dynamic Chisel/IOTesters versions require missing Maven metadata. | Offline artifact mirror/preparation limitation. |
| sodor_1stage, sodor_2stage, sodor_3stage, sodor_5stage | SBT launched from the local mirror but `compiler-bridge_2.12-1.3.2-sources.jar` is absent. | Offline artifact mirror limitation shared by four variants. |
| riscv32-cpu-chisel | The selected source generator exited because `--memoryHexFile` had no nonempty path. | Generator argument/source preparation requirement. |
| rocket-chip | Pinned Mill launched after local submodules were staged, but `rocketchip.runMain` is not a resolvable target in that build. | Generator target selection gap. |
| SiFive_Freedom_E310 | Local submodule staging stopped at a missing pinned nested `riscv-qemu` checkout, before Discover ran. | Source preparation unavailable in the local benchmark checkout. |

The first prepared pass exposed two evaluator setup errors: repository files referring to `/mnt/rvbench` and omitted Git submodules. The corrected pass rewrote only the offline mirror location for this host and staged only locally available submodules at their pinned commits. This changed mr1 and riscv-self to validated results and let the other cases reach their actual generator boundary.

The generated Scala path also exposed a general fallback bug: when the first heuristic top failed lint, a later successful candidate was saved but the overall result stayed `no_success`. The correction selects the first validated fallback as canonical and keeps the failed first candidate. Focused reruns confirmed this for Fuxi, microrv32, and yatcpu; microrv32's reference `SBRV32Core` remains a separately validated and saved alternative even though `RiscV32Core` becomes canonical. The evaluator now recognizes a saved alternative only when its top, status, ordered source closure, and validation command agree with the report.

### Limits of this checkpoint

- Several source repositories expose multiple build systems. The selected generator command and the host-provisioned benchmark tool profile can differ; the table records that difference without treating a blocked launch as an HDL validation failure.
- Some reference configurations select an explicit generator variant or argument. A matching top with lint success meets the current requested acceptance rule; this checkpoint does not prove behavioral or experiment-preset equivalence.
- Prepared-source results are separate from the earlier pristine-source baseline. In particular, patched chiselv and NutShell need their declared benchmark patches for the reference variant.
