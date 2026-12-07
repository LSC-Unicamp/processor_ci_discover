# Pinned Scala generator replay: VexRiscv, chiselv, NutShell

Evaluation directory: `/home/gabcro/orca/evaluations/discover-scala/pinned-discover-rerun-20261206/` (`summary.json` contains report IDs, full commands, source revisions and tool manifests). MCP and agent repair were not used. The local source clones are disposable; the original RV-Bench configurations and upstream repositories were not edited.

Discover now accepts an explicit `--generator-tools` JSON manifest with SHA-256-pinned SBT, Mill, Java, firtool and Make executables plus an offline Maven mirror. The trusted caller supplies it; repository files only determine which source-owned build and entry point are selected. The sandbox keeps the mirror read-only and runs without network access. Makefile variables are explicit CLI selections and checked against the source Makefile. Generated `.sv` files and recursive generated RTL are retained; for a selected generated top, the module dependency closure is selected before lint.

| Core and source state | Discover result | Comparison to RV-Bench reference |
| --- | --- | --- |
| VexRiscv, pristine | Autonomous `VexRiscv`, one file, Verilator lint passed | Reference top and ordered file list match; `VexRiscv.v` bytes match the separately prepared native output. Source-owned `project/build.properties` selects SBT 1.6.0 when an unpinned `build.sc` also exists. |
| chiselv, pristine | Autonomous `RVFICPUWrapper`, nine files, lint passed | Different processor variant. The reference CPU entry point is absent from pristine upstream. |
| chiselv, RV-Bench patch applied | Autonomous `CPUSingleCycle`, ten files, lint passed | Reference top and file set match, and `CPUSingleCycle.sv` bytes match native preparation. File order differs from the reference but the selected Verilator job passes. The added `CorpusCpuEmit` is a declared benchmark patch, not a Discover-created source file. |
| NutShell, pristine | Generator failed at the source Makefile's `git log` after the Mill/Firtool job | Preparation dependent: the pristine Makefile requires Git metadata inside the isolated staged tree. The declared benchmark Makefile patch removes that dependency. |
| NutShell, patch applied, autonomous | Generated and linted `NutShell`, 88 files | Valid SoC output, but different from the reference `NutCore` processor. This is a remaining autonomous top-ranking limitation. |
| NutShell, patch applied, `--top-module NutCore` | Guided `NutCore`, 58 files, lint passed | Reference top and all 58 ordered files match; `NutCore.sv` bytes match native preparation. `BOARD=pynq` and `CORE=inorder` were explicitly selected, as required for the reference variant. |

The patch SHA-256 values are `bcd63f8199f5d1519922fb41b6ea02dcd8bbbd0c3ad152a448c60b09746c3f8e` for chiselv and `a054946e518d2e6a96d306b81da784ce166f0a399ce70e2d320035f8ae581c84` for NutShell. Pinned tool paths and hashes are in the three `*-tools.json` files in the evaluation directory. The results establish generation and frontend lint, not behavioral correctness.

Focused checks: 45 passed, one skipped across the changed Scala generator, sandbox and report paths. The final pristine VexRiscv report validates against `report-schema-v1.json` and records the executable pins and offline mirror. The prepared chiselv and NutShell reports were saved under the same evaluation directory.
