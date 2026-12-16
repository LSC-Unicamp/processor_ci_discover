# PicoRV32 Perf source publication

The reviewed Phase 0 source selection is published as
[`published/core-config/perf/v1/picorv32.json`](../published/core-config/perf/v1/picorv32.json)
(SHA-256 `71b671e2b0ababa573fcfc40dcabff08a7139ec567f0e9008acc76da7ed86867`).
It is a new document; the earlier, unpublished one-file draft remains in Perf
at `docs/phase0/artifacts/picorv32_unpublished_neutral_candidate.json`
(SHA-256 `3658ab380d86e935a047fe4a0dba1974374fa17671326c9fd6637f1aac3ca792`).
Discover had no previously published PicoRV32 core config to overwrite.

Perf's pinned source review selected the same `picorv32.v` for `asic`,
`fpga_metrics`, and `fpga_hardware`. Each stage has explicit empty include and
exclude lists and no order override. The source is from PicoRV32 revision
`87c89acc18994c8cf9a2311e871818e87d304568`, with SHA-256
`0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622`.
Independent publication review validated the document against the v1.1 schema
and resolved all three stages through the shared contracts package to exactly
that one file, no include directories, and no VHDL libraries.

ASIC PDK files, the FPGA metrics board constraint, and FPGA hardware
Wrapper/Controller/board assets are target inputs outside this core source
selection. This publication does not qualify other core candidates, generic
source closure, or any synthesis outcome. Perf retains the stage graph, final
job, comparison, and outcome receipts in its Phase 0 checkpoint.
