# riscv_fpga Perf v1 candidate: prepared-source handoff

This neutral config candidate was prepared at
[riscv_fpga-perf-v1.json](riscv_fpga-perf-v1.json). Its config SHA-256 is
`02e71d4b2c460b7208ae87ef3f0eba963819ef39648b41881a91225ba04df98d`;
its shared-contract core digest is
`ca8421b248eb5666cbb9473dff26c39cfaf36bce1f3ca916ee3d761b8c49fe15`.
The source revision is upstream
`def2d90ed133fc0c052478dcbe6663295cdf8c21`, with one embedded reviewed
RV-Bench patch. Its exact diff SHA-256 is
`f682f10d947338c843615f64611ab8bebe4faf4baa904377eec6e72ca6f105ee`.
The embedded patch adds `rom.txt` and modifies `src/ciscv.v` and
`src/riscv_mandel.v`; before hashes pin the existing RTL, after hashes pin
all three resulting paths, and selected-source hashes pin all nine possible
stage RTL files. `consumed_headers=[]` matches the
[pinned final-input comparison](../../../processor_ci_perf/docs/phase0/artifacts/riscv_fpga_final_compile_input_comparison.json).
The source budget is 32 MiB and 200 files; the clean upstream checkout has
37 tracked files totaling 122,447 bytes, and the patch adds a 9,216-byte ROM.
The ROM is a prepared image, not a `source_sets` RTL member.

The explicit simulation base is `src/ciscv.v`, `src/eeprom.v`,
`src/mandelbrot.v`, in that order. The
[one-file lint dependency check](../../../processor_ci_perf/docs/phase0/riscv-fpga-simulation-base-lint-checkpoint.md)
showed that Verilator opened all three through `-Isrc` even when the authored
`sim_files` listed only `ciscv.v`. The candidate pins all three explicitly
and sets `PROCESSOR_CI` for simulation and FPGA metrics. Simulation also
selects Verilator `-Wno-fatal`, preserving the measured lint warning policy.
FPGA metrics has an
empty core source patch. ASIC, with no `PROCESSOR_CI` define, adds
`src/spi.v`, `src/peripherals.v`, `src/rom.v`, `src/ram.v`,
`src/memory_bus.v`, and `src/uart.v`; an evidence-referenced
`ordered_override` reproduces the checked nine-file ASIC input order.
The core top remains `riscv` for every selected stage. Board constraints,
ORFS clock cells, and generated Wrapper/Controller inputs are not core
source-set members.

I applied the embedded diff to a fresh disposable Git worktree at the pinned
upstream revision using Discover's bounded `apply_pinned_patch`. It returned
the exact three touched paths in patch order; every before/after/selected
SHA-256 matched the config. Shared-contract `load_core`,
`resolve_core_sources`, and `resolve_job` accepted the candidate and produced
exactly three simulation files, three FPGA metrics files and nine ASIC files,
with `include_dirs=["src"]`, top `riscv`, and defines `PROCESSOR_CI`,
`PROCESSOR_CI`, and none respectively. The ordered files and bytes match the
[Perf source comparison](../../../processor_ci_perf/docs/phase0/riscv-fpga-neutral-base-comparison.md).
These are source-only checks; no ASIC/FPGA synthesis, timing, board, metric,
ROM behavior, or RTL correctness job ran here.

The candidate copy remains here for review. The preparation-aware
`materialize_patch_config` at Discover commit
`f79868b9e1978dfab5be6d4bb5cd47df6ecadf69` accepted this exact config
against a clean upstream checkout: all patch and selected-source hashes
matched and the three stage selections retained their checked order. The
independent source-list review accepted the selected scope; the identical
bytes are published separately, with their limits in the
[publication receipt](../evidence/perf-riscv-fpga-source-publication.md).
The original ASIC Slang attempt stopped on an RTL diagnostic, and a later
mapped run used an unpublished private source correction. Neither result
qualifies operational ASIC synthesis for the published source selection.
