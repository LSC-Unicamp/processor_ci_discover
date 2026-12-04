# Verilog/SystemVerilog deterministic source and candidate follow-up

This follow-up uses pristine Git source trees and disables MCP and agent
correction. It applies the interim reference-top criterion: a validated
configuration with the reference top counts, including an alternative
candidate. Compilation does not prove behavior or complete config equivalence.

| Demonstrated failure | General change | Focused result |
| --- | --- | --- |
| Ridecore's synthesizable RTL lives under `src/fpga`; the filtered scan found zero files. | Recover FPGA-path RTL only when the ordinary scan is empty, retaining the other verification exclusions. | `pipeline` validated as an alternative candidate. |
| NF5's heuristic scan included ISA compliance cases and Verilog-suffixed filelists with absolute paths, stopping before any candidate. Its `../src/common/Define.v` include needed `-Isrc`. | Exclude test suites and source filelists from RTL scans; infer a one-level parent include directory only when it uniquely resolves an in-repository file. Authored manifest order and include paths remain fixed. | `Core` validated autonomously. A direct Verilator run with the reference's 29 RTL files and `-Isrc` also passed. |
| Four FemtoRV variant configs ranked board blinker and tutorial tops before the shared `FemtoRV32` declaration. Initial correction validated the top but chose electron RTL for every variant. | Keep declared modules in the candidate set even without retained graph edges; recognize a project-family token in a variant config name; prefer active RTL over archives/tutorials and the matching variant filename among same-name declarations. | Electron, gracilis, quark and petitbateau each validated `FemtoRV32` from its corresponding RTL source file. |

The final focused evidence is under
`/home/gabcro/orca/evaluations/discover-verilog-sv/femtorv-variant-7171f81-20261204`
and `/home/gabcro/orca/evaluations/discover-verilog-sv/final-scan-7171f81-20261204`.
Those runs cover the four FemtoRV variants, NF5 and Ridecore. `ibex` also
remained validated as a ranking regression control. The earlier full 150-case
run was not overwritten or rerun; its aggregate count cannot be updated by
adding these separate focused results.

Nine of ten reviewed frontend-rejected configurations declare a singular
RV-Bench `patch` path. In five, the patch directly touches a file named in
the saved frontend diagnostics. These pristine-source failures need a separate
prepared-tree check before attributing each one to its patch. The tenth,
`riscv_vhdl`, has no patch and exercises a mixed-language frontend limit.

The remaining missing-input cases are not all the same bug. Black Parrot's
`bsg_defines.sv` exists in the populated RV-Bench external submodule but was
absent from the pristine Git export; PulseRain's UART sources likewise live
under a nested submodule. KianV's required TLB-size defines represent a
board-specific choice with no unique autonomous value. No reference defines,
patches or submodule contents were injected into these deterministic runs.
