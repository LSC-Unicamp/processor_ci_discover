# e603 Perf neutral source candidate

This candidate is stored at [the evidence JSON](evidence/perf-e603-neutral-source-candidate.json). It is not in `published/core-config`. It selects source membership for one pinned `e603_core_rams` top at upstream revision `b246aaa5343b195c0e73ab0776871a3a60b29e0d` and makes no functional, memory, timing or physical claim.

## Preparation and simulation base

The embedded reviewed patch is the existing RV-Bench `e603_hbird.patch` with SHA-256 `003f1de5d239cab9a46affcb7ac8bf2d480f4e965171c55d243acba0524714e0`. It changes only `design/core/e603_core_wrapper.v`. The recipe pins the pristine and prepared hash of that file and the prepared hashes of all seven selected core RTL files plus consumed `design/core/global.v`. It sets a bounded `source_budget` of 128 MiB and 2,000 files for this prepared checkout. The patch text, selected hashes and budget require an independent materializer replay before publication.

The proposed simulation base explicitly lists, in order, `design/core/e603_core_rams.v`, `design/soc/e603_soc_misc.v`, `design/tech/e603_hand_mux_bit.v`, and `design/core/e603_core_wrapper.v`. Its include directories are only `design/core`, `design/soc`, and `design/tech`. The simulation options carry the two selected defines, `EN_EXCEPT` and `EN_RVZICSR`, and the 14 warning switches used by the bounded four-file Verilator 5.054 replay. That replay exited 0; its stderr SHA-256 was `72690d186e1e5b0f3ebdba00f6e302543f08d3fd9165cce14c642ee2a820eccb`.

The replay argv, from the prepared source root, was:

```text
/usr/bin/verilator --lint-only -Wno-lint -Wno-fatal -Wno-style -Wno-UNOPTFLAT -Wno-UNDRIVEN -Wno-UNUSED -Wno-TIMESCALEMOD -Wno-PROTECTED -Wno-MODDUP -Wno-REDEFMACRO -Wno-BLKANDNBLK -Wno-SYMRSVDWORD -Wno-STMTDLY -Wno-SELRANGE --top-module e603_core_rams -Idesign/core -Idesign/soc -Idesign/tech -DEN_EXCEPT -DEN_RVZICSR design/core/e603_core_rams.v design/soc/e603_soc_misc.v design/tech/e603_hand_mux_bit.v design/core/e603_core_wrapper.v
```

The earlier three-authored-file Discover lint auto-loaded `e603_core_wrapper.v`; the four-file replay makes that RTL membership explicit. Both consume the pinned `global.v`. The four-file result comes from the existing Perf exact-config replay; the embedded Discover patch materializer and publication review remain separate gates.

## Exact stage selections

The selected six-file FPGA metrics list resolves by adding `e603_gnrl_tech_sync.v` and `e603_gnrl_tech_clkgate.v` to the base, with no exclusions, `FPGA_SOURCE`, and an ordered override. The checked ASIC seven-core-file list resolves by adding `e603_gnrl_tech_ram.v`, `e603_gnrl_tech_sync.v`, and `e603_gnrl_tech_clkgate.v`, with no exclusions, `SYNTHESIS`, and an ordered override. The overrides only reorder the selected members; the shared configuration-contract resolver accepted both with the pinned prepared source root.

The original checked FPGA Yosys frontend received **seven** files, including `e603_gnrl_tech_ram.v`, although its reachable graph selected six. To qualify the candidate's actual six-file input, [the bounded replay receipt](evidence/perf-e603-fpga-six-file-replay.json) records one new Yosys invocation with the same tool, top, `FPGA_SOURCE`, include directories and file order, removing only that RAM file from the archived argv. All six source hashes and `global.v` matched the pinned inputs. The replay exited 0 with zero `check` problems. Its 166 statistics sections shared with the archived seven-file run were byte-identical, and the complete top-level hierarchical aggregate was byte-identical. The old run alone retained one unused parameterized module statistics section; its declaration is in `e603_core_wrapper.v`, so its presence is not attributed to the excluded RAM file. Both selected the `e603_sim_ram` provider. This supports a **new six-file frontend selection** with the same observed reachable structure; it does not make the original seven-file argv equal to the candidate or qualify a later FPGA target job.

The eighth file in the checked final ASIC job, `syn/techlib/library/std_lvt/verilog/std_lvt.v`, is a target-owned technology-library member. It is deliberately absent from the neutral core source set. A final effective ASIC job must supply and pin that target asset separately. The prior target proof found it inactive under the selected defines; its functional binding is not qualified here.

## Publication boundary

The candidate JSON passes Discover's v1.1 schema. The reviewed external patch materializer at `f79868b9e1978dfab5be6d4bb5cd47df6ecadf69` was replayed from a clean upstream checkout in a disposable scratch root. It applied the embedded diff and matched all eight `selected_source_sha256` entries: the seven selected core RTL files and `global.v`. The shared source resolver then returned four simulation, six FPGA metrics, and seven ASIC core source files. The FPGA and ASIC arrays matched the selected source lists in Perf, including order. This was a source-only materializer replay; the separate six-file FPGA frontend check above is the only new synthesis frontend run in this checkpoint.

The replay used `processor_discover.repair.patch_config.materialize_patch_config(config, clean_upstream_root, scratch_root)` and `processor_ci_configuration_contracts.resolve_core_sources(config, stage=..., source_root=materialized_root)`. The clean checkout was RV-Bench's `cores/e603_hbird` at the pinned upstream revision; the scratch root was `/tmp/e603-neutral-materialize-20261218`. The selected source hashes were compared again after materialization. The materializer's generic synthetic and legacy tests are owned by its separate change.

Publication still requires independent review of the stage selections and target asset. No generated result or stage metric is claimed by this candidate.
