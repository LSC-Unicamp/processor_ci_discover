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

## Generator recipe selection follow-up

The [eight-case rerun](/home/gabcro/orca/evaluations/discover-scala/recipe-selection-rerun-20261209/manifest.json) used Discover `38636af`, pinned offline generator tools, a 150-second case budget, two jobs, and no MCP or agent fallback. Discover now chooses a source-owned root build compatible with the pinned tool profile, excludes generator Apps belonging to nested dependency builds, and refuses to synthesize a build file for a pinned source tree with no authored build. A [focused VexiiRiscv rerun](/home/gabcro/orca/evaluations/discover-scala/vexii-recipe-rerun-20261209/manifest.json) at `24d927d` used a 300-second budget and one job after the Spinal companion-object generator correction.

| Case | Observed result after recipe correction | Remaining boundary |
| --- | --- | --- |
| MagiCore | Source-owned SBT `magicore.isa.riscv.GenCorpusMagi` succeeded; `CorpusMagiCore` passed Verilator. | None at the requested reference-top lint gate. |
| nucleusrv | Source-owned SBT `nucleusrv.components.CorpusCoreEmit` succeeded; `Core` passed Verilator. | None at the requested reference-top lint gate. |
| VexiiRiscv | Source-owned SBT `vexiiriscv.Generate` succeeded; `VexiiRiscv` passed Verilator with the reference source order. | None at the requested reference-top lint gate. |
| NaxRiscv | Correct SBT target `naxriscv.GenerateVerilog` launched and compiled Scala sources, then exited 137. | Resource or generator execution limit; no RTL validation result. |
| Rift2Core | Authored Mill Cross test target `rift2Core[chisel].test.runMain test.testMain` was found from `build.sc` and `src/test/scala`; the final [focused rerun](/home/gabcro/orca/evaluations/discover-scala/rift-target-final-20261209/manifest.json) at `2dcc29c` invoked it without arguments from comments, but compilation exited 137. An earlier attempt reached the forked JVM and could not reserve the build's 20 GB requested heap. | Generator resource requirement; no RTL validation result. |
| riscv-boom | Correct pinned Mill launched. | Offline mirror lacks `mill-contrib-bloop_2.13:0.11.12`; dependency provisioning is required. |
| saturn, shuttle | No source-owned SBT or Mill build exists in the pinned source trees; no generator was launched. | Repository preparation or an externally supplied generator project is required. |

The additional rocket-chip recipe case uses a source-owned `Makefile` `verilog` target. Discover now supplies its pinned Mill executable through the authored `MILL` variable. The [focused rocket-chip rerun](/home/gabcro/orca/evaluations/discover-scala/rocket-pinned-make-rerun-20261209/manifest.json) at `82a3bb9` completed generation, then Verilator rejected the selected ten-file closure because it omitted generated `plusarg_reader.v` needed by `PlusArgTimeout.sv`. That is a separate generated RTL dependency-closure gap, not a generator target failure. The final fallback-order change at `2dcc29c` did not affect the Make route.

The generated RTL closure scanner now recognizes module instances with nested parameter expressions. In the [rocket-chip closure rerun](/home/gabcro/orca/evaluations/discover-scala/rocket-closure-rerun-20261209/manifest.json) at `ce5fb5b`, the source-owned Make/Mill generation and Verilator lint both succeeded. The selected ordered closure grew from ten to eleven files and includes `plusarg_reader.v`. Discover validated `Rocket`; RV-Bench selects `RocketTile`, which was not preserved as a candidate in this run. The source-closure failure is resolved, while reference-top selection remains a distinct open difference.

These reruns raise the known matching-reference-top validated count from 10 to 13 of 29 Scala-source configurations. This is a composite of focused runs, not a new full-cohort result. Lint success does not establish behavioral or arbitrary variant equivalence.

## Generated candidates and legacy Scala entry points

At Discover `fe66b0f`, generated RTL alternatives are selected from the intersection of emitted module declarations and source-owned Scala class/object declarations. Each retained alternative gets its own ordered generated-RTL closure and lint result. The Scala entry-point scan also recognizes authored `chisel3.Driver.execute` Apps and `emitVerilog(new Core, args)` calls. The [ten-case targeted run](/home/gabcro/orca/evaluations/discover-scala/candidate-entry-rerun-20261209/manifest.json) used pinned offline tools, no MCP, a 180-second case budget, two jobs, and three candidate slots. `Fuxi` and `mr1` now have validated saved reference-top candidates. `homemade-riscv` reached its source-owned `PencilRocketCorpus` App and `learn-rv32i-asap` reached `rvtop.elaborate`, but both stopped on missing offline Chisel/IOTesters Maven metadata before RTL validation.

The first run also exposed a pinned-tool recipe regression: `riscv32-cpu-chisel` selected an authored Make target that attempted a network SBT download. At `63a2c51`, Discover prefers its authored root SBT build when the pinned profile supplies SBT and not Mill, and maps a source App under an authored SBT subproject to `project NAME; runMain APP`. The [five-case follow-up](/home/gabcro/orca/evaluations/discover-scala/entry-project-rerun-20261209/manifest.json) validated the reference `Core` for `riscv32-cpu-chisel`. All four Sodor variants reached their corresponding source-declared `rv32_Nstage` subprojects and the legacy `Sodor.elaborate` entry point. They stopped while resolving unavailable `chisel3_2.11:latest.release` metadata in the offline mirror; no generated RTL or matching-top validation is claimed for them. The later synthetic fallback additionally lacks the compiler bridge artifact.

The concurrent ten-case rocket-chip attempt stopped during generator compilation. A [solo rocket-chip rerun](/home/gabcro/orca/evaluations/discover-scala/rocket-candidate-solo-20261209/manifest.json) at `63a2c51`, with one job and a 300-second budget, completed the source-owned Make/Mill generator. `Rocket` remains the validated primary candidate with an eleven-file closure. The reference `RocketTile` is separately preserved and passes Verilator lint with a 72-file ordered generated closure. This is a validated alternative candidate, not a primary-top match or behavioral-equivalence claim.

These focused reruns increase the known matching-reference-top validated or validated-alternative count to 17 of 29 Scala-source configurations: four new cases (`Fuxi`, `mr1`, `riscv32-cpu-chisel`, `rocket-chip`) beyond the prior 13. The count combines focused runs at recorded revisions; it is not a new full-cohort measurement. The remaining entry-point cases above are preparation-dependent offline artifact gaps rather than evidence of failed RTL dependency discovery.

## Offline Chisel dependency provision and rerun

The pinned mirrors already contained the required Chisel and IOTesters JARs and POMs. A [provision receipt](/home/gabcro/orca/evaluations/discover-scala/offline-dependency-provision-20261209.json) records six added files and their SHA-256 hashes: one local version index per previously unresolved `chisel3_2.11` or `chisel-iotesters_2.11` dependency, plus the Maven Central `compiler-bridge_2.12-1.3.2-sources.jar` for Sodor. Each local index lists only the exact version already archived in that core's offline mirror: Sodor Chisel 3.4.3, homemade-riscv Chisel 3.1.8 and IOTesters 1.2.10, and learn-rv32i-asap Chisel 3.0.2 and IOTesters 1.1.2. These indexes resolve the source-declared dynamic version expressions within the pinned offline artifact set; they do not assert that those versions are Maven Central's current latest releases. Neither source checkouts nor RV-Bench reference configurations were edited.

The [six-case deterministic rerun](/home/gabcro/orca/evaluations/discover-scala/offline-deps-rerun-20261209/manifest.json) used Discover `3420082`, RV-Bench `bc47952`, no MCP, two jobs, a 300-second case budget, and the same pinned tool profiles. All four Sodor variants used their own source-declared `rv32_Nstage` SBT project and `Sodor.elaborate`; each saved a validated `Core` candidate matching its reference top. learn-rv32i-asap used `rvtop.elaborate` and saved a validated `rvcore` candidate matching its reference top. These five outcomes add to the known matching-reference-top count, now 22 of 29 across focused checkpoints, not a new complete cohort run.

homemade-riscv passed dependency resolution but autonomous discovery selected the authored board-level `PencilRocketPC` generator. It emitted `Chiba`, whose lint failed on the `SlowClock` blackbox, then stopped without trying the already discovered `PencilRocketCorpus` generator. In a separate [guided diagnostic](/home/gabcro/orca/evaluations/discover-scala/homemade-guided-after-deps-20261209/manifest.json), supplying the reference `PencilRocketII` top selected `PencilRocketCorpus`; generation and Verilator lint passed. The remaining autonomous limitation is generator candidate selection and fallback after lint failure, not an offline dependency or demonstrated HDL closure failure. The evaluator's broad `preparation_dependent_pending_audit` label for this autonomous case should be read with this narrower evidence-based disposition; guided validation is not counted as autonomous success.

## Autonomous generator fallback after successful but invalid emission

Discover now checks a bounded set of emitted RTL tops before accepting a source-owned Scala generator App. A successful generator command whose emitted candidates all fail lint is retained as a failed candidate, and the next source-owned App can be tried within the same disposable staged source tree. The final selected generator and its RTL are verified again after copying into the evaluation checkout. This keeps generator success distinct from usable RTL validation; unavailable validation or unsafe generated paths stop the fallback without a success claim.

The [final autonomous homemade-riscv rerun](/home/gabcro/orca/evaluations/discover-scala/homemade-generator-final-20261209/manifest.json) at Discover `d3bb8e2`, with pinned offline tools, no MCP, one job and a 180-second budget, records two candidate rows. `PencilRocketPC` generated `Chiba`, whose Verilator lint failed and whose failed candidate config was saved. Discover then ran `PencilRocketCorpus`, generated `PencilRocketII`, and saved a validated reference-top configuration with verified lineage. A focused [Fuxi and Sodor regression rerun](/home/gabcro/orca/evaluations/discover-scala/generator-fallback-regression-20261209/manifest.json) at the preceding implementation revision validated both reference tops. The known matching-reference-top validated or validated-alternative count across focused checkpoints is now 23 of 29, not a new full-cohort result or a behavioral qualification.
