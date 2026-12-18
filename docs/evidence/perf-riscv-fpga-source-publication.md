# riscv_fpga Perf v1 source-selection publication

The independently reviewed source-list scope is published as a **new**
[Perf v1 core config](../../published/core-config/perf/v1/riscv_fpga.json).
The [candidate copy](../candidates/riscv_fpga-perf-v1.json) is byte-identical;
both have SHA-256
`02e71d4b2c460b7208ae87ef3f0eba963819ef39648b41881a91225ba04df98d`
and shared-contract core digest
`ca8421b248eb5666cbb9473dff26c39cfaf36bce1f3ca916ee3d761b8c49fe15`.
The prior published Perf configs were not replaced. This publication selects
core sources; it does not certify operational ASIC synthesis or hardware.

The upstream revision is
`def2d90ed133fc0c052478dcbe6663295cdf8c21`. Discover's reviewed
external-patch materializer at commit
`f79868b9e1978dfab5be6d4bb5cd47df6ecadf69` reconstructed the prepared
source from a **clean upstream checkout** using the config's embedded diff,
SHA-256 `f682f10d947338c843615f64611ab8bebe4faf4baa904377eec6e72ca6f105ee`.
Its only touched paths were the new `rom.txt` and modified `src/ciscv.v` and
`src/riscv_mandel.v`. The config pins their before/after hashes and all nine
possible selected RTL hashes. The prepared ROM SHA-256 is
`5fbc9a32dfde6899b697ccc69d223cd9f8637562f795f034d0d6028bf6c9fd86`.
The [pinned source-input receipt](../../../processor_ci_perf/docs/phase0/artifacts/riscv_fpga_qualified_discovery_inputs.json)
is SHA-256 `4ea20ed136df97b50a98210b8f9d92cdc1086f15cce56c576e1af6064c71bbc9`.
The selected real frontend comparison records **no consumed textual headers**;
the config pins `consumed_headers=[]`. The ROM image is prepared data, not
one of the core RTL filelist members.

| Stage | Resolved core sources and options | Comparison |
| --- | --- | --- |
| Simulation | `src/ciscv.v`, `src/eeprom.v`, `src/mandelbrot.v`; top `riscv`, `-Isrc`, `PROCESSOR_CI`, Verilator `-Wno-fatal` | These are the three files the authored one-file command actually opened through module lookup. The explicit config lint exited 0 without `%Error`; stderr SHA-256 `1658aab4df02811531844d4d9afb185c2208ae4d31b895622cfa24cd2167ce47`, Verilator 5.054 binary SHA-256 `d74a5f9cbe9665135fcdcfe2415894e26951d98eb5f01621c38955e6845003d9`. Warnings remain visible. |
| FPGA metrics | Same three ordered files and `PROCESSOR_CI`; empty core delta | Exact selected file order, byte hashes, `src` include directory and core top match the completed pinned metrics final job. Final script SHA-256 `664a71301066be8215d0c9d61810186a339dadc950836f5c828d6aa1fbbad335`; log SHA-256 `bf4722812cd67fc8c08e96c43d1c4dc50edbd3e3a1d621a1fc45a200339a68f6`. |
| ASIC | Add `src/spi.v`, `src/peripherals.v`, `src/rom.v`, `src/ram.v`, `src/memory_bus.v`, and `src/uart.v`; reviewed order override produces the nine checked core files; no `PROCESSOR_CI` define | Exact nine-file order and byte hashes match the saved bounded Yosys input and the original ORFS filelist, as recorded in the [final-input receipt](../../../processor_ci_perf/docs/phase0/artifacts/riscv_fpga_final_compile_input_comparison.json), SHA-256 `8abbba307a44de376cdf497658ce01a6e02e931517e704171c359a0d9bb4942e`. |

Verilator stdout embeds elapsed time and is not used as a byte-equality gate.
The same prepared source bytes, `riscv` top and ordered stage inputs were
rechecked with shared-contract `load_core`, `resolve_core_sources`, and
`resolve_job` after clean-upstream materialization. The
[neutral-base comparison](../../../processor_ci_perf/docs/phase0/riscv-fpga-neutral-base-comparison.md)
explains why the explicit three-file simulation closure is preferable to
the broader nine-file alternative. The Colorlight board constraint, ORFS
clock-gate cell and any Wrapper/Controller integration files belong to
target or derived inputs, not this core-source delta. No default target or
board timing profile is selected by this publication.

**ASIC outcome remains blocked:** the original ORFS Slang run opened the
nine original core files and stopped at `mandelbrot.v:66` on mixed blocking
and nonblocking state assignment, before producing a mapped ASIC output.
The later mapped experiment used an unpublished private source correction;
it is not evidence of operational synthesis for the source bytes published
here. The bounded Yosys structural pass supports source membership only.
Neither an RTL correctness repair nor a new ASIC/FPGA synthesis run was made
for this publication. The frozen Phase 0 checks and denominator are unchanged.
