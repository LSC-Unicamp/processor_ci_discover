# e603 Perf source publication

The reviewed e603 source selection is published as [the Perf v1 neutral config](../published/core-config/perf/v1/e603_hbird.json), SHA-256 `4f33a1c645bee4c7ccfc5c0108891b77a7cc7a0703fb2f5f03ad86947eafc737`. It is byte-identical to the retained [candidate](evidence/perf-e603-neutral-source-candidate.json). There was no earlier published e603 Perf config to replace.

The config pins upstream revision `b246aaa5343b195c0e73ab0776871a3a60b29e0d` and embeds the existing reviewed RV-Bench preparation diff, SHA-256 `003f1de5d239cab9a46affcb7ac8bf2d480f4e965171c55d243acba0524714e0`. Discover's reviewed external patch materializer at `f79868b9e1978dfab5be6d4bb5cd47df6ecadf69` replayed it from the clean upstream checkout in a disposable workspace. The seven selected core RTL hashes and consumed `global.v` hash matched. The v1.1 schema accepted the published bytes.

| Selection | Resolved result | Evidence |
| --- | --- | --- |
| Simulation | Four explicit RTL files, `e603_core_rams.v`, `e603_soc_misc.v`, `e603_hand_mux_bit.v`, `e603_core_wrapper.v`; narrowed `design/core`, `design/soc`, `design/tech` includes. | [Candidate review](perf-e603-neutral-source-candidate.md) records the exact passing Verilator 5.054 replay and patch pins. |
| FPGA metrics | Six core RTL files in the selected order, with `FPGA_SOURCE`; no exclusions. | [Six-file Yosys replay](evidence/perf-e603-fpga-six-file-replay.json) passed and matched all 166 shared statistics sections plus the top hierarchical aggregate of the archived seven-file run. This is a new checked six-file input, not historical argv equality. |
| ASIC | Seven core RTL files in the checked order, with `SYNTHESIS`; no exclusions. | The shared source resolver matched the seven core members of Perf's pinned `docs/phase0/artifacts/e603_asic_synthesis_qualification.json` final-job receipt after separating its target library. |

The eighth checked ASIC file, `syn/techlib/library/std_lvt/verilog/std_lvt.v`, remains a **target-owned technology-library asset** outside the neutral core source list. The publication replay checked its prepared bytes separately at SHA-256 `efc129d7d85dbc7985bdf55aca6303a9688137a37aba2101b5ab6c2d4b9d1d1e` and its position at index 5 in the archived final-job filelist. A target job must provide and pin it. The selected final job's library binding was inactive under its checked defines.

This publication accepts source membership and order for the pinned top and preparation. It does not certify processor correctness, target timing, physical routing, FPGA metrics, arbitrary source revisions or broader e603 variants. The original seven-file FPGA frontend and the new six-file replay remain separate evidence. No RTL or frozen roadmap check changed in this publication.
