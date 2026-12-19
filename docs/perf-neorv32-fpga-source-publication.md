# NEORV32 Perf FPGA source publication

The reviewed `fpga_metrics` source selection is published as
[`neorv32.json`](../published/core-config/perf/v1/neorv32.json), SHA-256
`9c94af894d38db97b54ca880addd4b4b2d638c81ab7f72b6926887b123a11d6c`.
It is byte-identical to Perf's earlier unreviewed candidate at
`docs/phase3/artifacts/neorv32_fpga_metrics_unreviewed_candidate.json`.
The independent [source-stage receipt](evidence/perf-neorv32-fpga-source-stage-receipt.json)
has SHA-256 `8ee334d5afc9e4bc39664ab3a664262cbc6a2c82873b8c3bac4e9da05ba4769b`.

The clean nested NEORV32 checkout is at
`352535060d629fe2d268020e85b7959b83774581`. The checked RV-Bench flat
config hashes to `9077b2f91b1e5d154ed38bf36a9b173d4c19cc15c3b3a9529a7e9d720705efba`.
Its 20 ordered `files` equal the published source list and Perf's candidate
manifest, SHA-256 `91e0f5302e0666d41bf86800342d46b8a92274c5a6d03245a26ae152915ab007`.
Every file's size and SHA-256 match that manifest. The shared neutral resolver
selects the same 20 files, assigns all to library `neorv32`, retains top
`neorv32_cpu`, and yields source-list digest
`2e353585640bad803a8513bcc0373fc22506294249143f7e86d19ba3817ff9f3`.
There is no stage source delta, include directory or order override.

Perf's `docs/phase3/neorv32-independent-source-stage-review.md`
examined a saved conversion and synthesis run. In this publication review,
the saved job plan (SHA-256
`7ecff92273a5ee76c5a72f9448ddcf05a85f089e2f91289c6ada77ea54739e69`),
execution receipt (`13db21461c5e9c7692306c57c149de70dc520a6d969f4679787ac2b97a5bdd6c`),
and every referenced artifact were rehashed. The one GHDL `--std=08
--work=neorv32` conversion used those 20 files in order and emitted
`neorv32_cpu` Verilog at SHA-256
`650273ade7bc4fa08a70abb6ba30df440b10328235d94ea2f583a978b4b633ff`.
One selected Yosys `read_verilog_sv`/`abc9` attempt then synthesized a
2,617-cell `neorv32_cpu` top; synthesis JSON SHA-256 is
`f198310e854b5ad4f6ab18924dabf1332f0b28a379d7941acec2929dc0b60284`.
The saved nextpnr stage aborted with `std::invalid_argument: stoi`. Its empty
PNR JSON, absent placement report and missing bitstream do not qualify
implementation timing or a board result. The zero outer process exit reflects
Perf's partial-report fallback, not successful placement.

This publication accepts only the pinned VHDL source membership, order,
library and successful conversion/synthesis source stage. A focused source-only
test rechecks the clean revision, config, flat input, 20 file hashes, resolved
job and a mutation/order drift rejection. No conversion or synthesis was run
while publishing. Historical final-job equality, the FPGA target, timing and
hardware behavior remain for Perf to qualify separately.
