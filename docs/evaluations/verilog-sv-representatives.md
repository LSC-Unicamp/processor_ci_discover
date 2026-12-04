# Verilog/SystemVerilog deterministic evaluation representatives

The reference inventory is RV-Bench `config/release-selection-v1.3.json` at `bc479527debe00bee704f16a86b2ae739114adad`. Its 202 configuration keys include 150 native Verilog/SystemVerilog variants. Scala/Chisel, Bluespec, VHDL, and Amaranth configurations are excluded even when generated RTL has a `.v` or `.sv` extension. Each row below is an actual `config/cores/<key>.json` configuration, not merely a repository.

| Configuration key | Capability exercised | Baseline source consideration |
| --- | --- | --- |
| `picorv32` | One-file Verilog core; top ranking amid example and FPGA tops | Pristine source available |
| `darkriscv` | Small Verilog source closure and ordinary include layout | Pristine source available |
| `tinyriscv` | Multi-file Verilog module dependencies | Pristine source available |
| `serv` | Small serial core with include dependencies | Pristine source available |
| `riscv-multi-core-lotr` | Multiple plausible CPU tops and candidate preservation | Pristine source available |
| `ibex` | Large SV base with an eight-file simulation selection and multiple include directories | Pristine checkout has untracked build output; use a fresh Git checkout |
| `ibex_min` | Same repository, explicitly selected parameter variant | Score autonomous top separately from the experiment-specific parameter selection |
| `cv32e40p` | SV package and dependency ordering across 28 reference files | Pristine source available |
| `cv32e40s` | Larger SV closure and a related but distinct core variant | Pristine source available |
| `Croc` | Large SV project, defines, and authored preparation command | Record preparation separately |
| `cva6` | Large SV project with Bender dependencies and frontend flags | 161 selected simulation files absent before dependency checkout |
| `Cores-VeeR-EH1` | Generated header and repository preparation requirement | `config/common_defines.vh` absent in pristine source |
| `airisc_core_complex` | Large Verilog source set, defines, and extra flags | Pristine source available |
| `Fahad-Habib_RISC-V-Single-Cycle-Processor` | Nonstandard top name, alternate simulation set, and `PROCESSOR_CI` define | Pristine source available |
| `Vroom` | Mixed SV/Verilog, many frontend flags, generated inputs | Two selected files absent before preparation |

The primary run gives Discover no reference top, source list, define, or flags. The reference JSON is loaded only after the run for comparison. Any guided top or explicitly supplied variant evaluation is a separate diagnostic and cannot become an autonomous success. Missing generated inputs and required source preparation are recorded as preparation-dependent when they prevent execution.
