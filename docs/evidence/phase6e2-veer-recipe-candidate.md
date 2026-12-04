# Phase 6E.2 VeeR EH1 recipe candidate

A clean source-only checkout at `d04b1c7ae675a63dc4307cacfd10547ec937b928` supplied the 43 ordered RTL files and two authored headers in `veer.core`. The checkpoint used Discover's bounded Verilator runner and saved the failed job with the Discover report model. The saved report validates against `report-schema-v1.json`. Its single `veer_wrapper` invocation exited 1 with an undefined `RV_LSU_NUM_NBLOAD_WIDTH` diagnostic. The pre-existing ordinary discovery probe selected `veer` with one RTL file, different flags and two attempts. That probe cannot serve as this candidate's matching parent.

`produce_veer_eh1_recipe` ran the default Perl recipe in Bubblewrap on the six repository inputs described in the [6C checkpoint](phase6c-veer-eh1-source-only.json). The publisher verified all eight artifacts independently. It reused the parent's `verilator --lint-only --no-timing -Wno-fatal --top-module veer_wrapper` options, ordered RTL files and `-Idesign/include`. It added only `-Igenerated` and the leading `generated/common_defines.vh` operand. Verilator 5.054 exited 0 using 44 ordered source operands and a 47-file verified input closure that also included authored and generated headers. The neutral config resolved to the same 44 ordered sources after rematerialization from the pinned checkout and candidate bytes.

| Record | Identifier |
| --- | --- |
| Failed Discover report | `bd6138193a438309f55693eb0f74d3605da06d799c553c760b968fb7e1fa3f35` |
| Saved report SHA-256 | `997e8e8a3b9b42c1fe41b0e6447df5ecf6cf5c4f0044a49b7c2b498fa530b51c` |
| Canonical proposal digest | `3984546b8df8634e0676fc9196f0a33db3058b214488f56c1c0f3d3d307d629f` |
| Matched lint invocation | `03adeec6e57f0e898adde60e2af1491ad02ec35c1093fbab57cb885911b654ed` |
| Published candidate SHA-256 | `5871f9c0eca64806f62832f3b14ff15afee2e55b7b32ee7101f701257387c7f6` |

The local checkpoint artifacts are under `/tmp/discover-6e2-veer-siq7q8_4`, with the successful candidate and producer record under `checked-7x1i5nci`. Duplicate publication was refused. The source checkout stayed clean, the parent file's SHA-256 stayed the same, and the existing output-directory sentinel kept its original bytes. This checkpoint exercises the core API with an explicitly assembled failed parent. Validation is RTL lint only, with interface, behavior and ASIC effects unresolved.
