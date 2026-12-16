# RISCuinho Perf source publication

The reviewed neutral source selection is published as
[`published/core-config/perf/v1/riscuinho.json`](../published/core-config/perf/v1/riscuinho.json),
SHA-256 `e54d50d8c05b03d3722078cb779239a45b21d416d43827840725c832160eaa04`.
This is a new document. The earlier unpublished Perf draft remains intact at
`docs/phase0/artifacts/riscuinho_unpublished_neutral_candidate.json`, SHA-256
`a010564d75797c3136bd9412b23e095185f42e269395410c0f7367002ac3a753`.
There was no previously published RISCuinho Perf config to overwrite.

The candidate universe is the ten ordered RTL files from the pinned RV-Bench
config, at source revision `02ec99a8aae9d645face41c4d4e27f8529bf6f80`
and prepared patch SHA-256
`9367176813345ebb526e619dbdf2d828898bd995133bf41242cce1e957b820b7`.
An independent review checked the prepared source bytes against all ten
recorded hashes, the conditional instantiations in `RISCuin.v`, the Yosys
module-provider receipt, and the exact selected lists resolved by the shared
configuration contracts. Discover's v1.1 schema accepts the document.

The `asic` stage retains eight files. Its selected top requires
`DataBusControl.v` and `ProgramMemory.v`, and excludes the two providers that
are inactive without `RISCUIN_ControlSystemOperation` and `__ICARUS__`. The
`fpga_metrics` stage uses `SIMULATION`, selects six files, and also excludes
the two internal memory providers. Those optional providers remain in the
neutral base for other modes. The source and proposal receipts are in Perf at
`docs/phase0/artifacts/riscuinho_discovered_module_closures.json` and
`riscuinho_discovered_stage_proposals.json`.

Both reduced lists passed pinned Yosys structural checks. The six-file FPGA
metrics job produced a report byte-identical to the earlier nine-file job;
the eight-file ASIC synthesis produced mapped Verilog and ODB bytes identical
to the earlier ten-file job. Perf retains the exact commands, hashes and
outcomes in `docs/phase0/riscuinho-automatic-stage-discovery.md`. This
publication accepts source membership for these two modes. It does not select
`fpga_hardware`, establish arbitrary include closure, or qualify physical
route, timing, power, board behavior or core function.
