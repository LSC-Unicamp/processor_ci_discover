# Discover without MCP: evidence inventory, 2026-12-09

This is a comparison of saved deterministic runs, not a new corpus run. The
202-key RV-Bench release comprises 150 native Verilog/SystemVerilog, 17 VHDL,
29 Scala/Chisel, five Bluespec, and one Minerva/Amaranth configuration. The
first four groups (201 keys) have language-specific evaluations; Minerva has
not been evaluated in this sequence. All results below are compilation or
lint evidence, not behavioral qualification. The RV-Bench references are
comparison inputs, not infallible ground truth.

| Language group | Saved no-MCP result | Remaining boundary |
| --- | --- | --- |
| Verilog/SystemVerilog, 150 | The [latest full 150-key frozen run](/home/gabcro/orca/evaluations/discover-verilog-sv/full-native-deterministic-acd80b4-20261205/summary.json) meets the interim reference-top criterion for 124: 94 selected reference-top validations, 20 validated alternatives, and ten preserved failed reference-top attempts after another top validated. | Five reference tops were untried, 13 cases were partial, six preparation-dependent, and two environment-limited. These categories are from this frozen run; later focused checks are not silently merged into its count. |
| VHDL, 17 | The [complete pristine-source rerun](/home/gabcro/orca/evaluations/discover-vhdl/all-warning-policy-ce313f1-20261206/manifest.json) validated the reference top in 15 cases. | ReonV's reference top validated only when guided (autonomous rank 76). NOEL-V reached elaboration but needs its benchmark source patch for generic defaults. Smaller-than-reference source closures and unbound-component warnings remain visible in several passing cases. |
| Scala/Chisel, 29 | The [full 29-key prepared-tool run](/home/gabcro/orca/evaluations/discover-scala/full-cohort-after-generator-fallback-20261209/manifest.json) validated a matching top in 20. Focused follow-ups raise the composite to 23, including NutShell's saved NutCore alternative. | NaxRiscv and Rift2Core hit bounded resource limits; riscv-boom and SiFive require offline dependencies or pinned source preparation; saturn and shuttle depend on external generator integration absent from their standalone source trees. |
| Bluespec, five | The [autonomous run](/home/gabcro/orca/evaluations/discover-bluespec/frozen-b875319-20261209/manifest.json) validated `mkCore` for all five, but generated one effective variant per Flute/Piccolo source tree. The later [explicit-selection run](/home/gabcro/orca/evaluations/discover-bluespec/guided-variants-e57ccf1-20261209/manifest.json) validated all five distinct variant closures. | Benchmark labels do not identify unique upstream presets. Exact variant selection requires caller-supplied BSC defines/paths and, for Flute maximum, five pinned source numeric values; guided results are separate from autonomous coverage. |

## Demonstrated limits and MCP relevance

1. **Top candidate budget and ranking.** Five native Verilog/SystemVerilog
   reference tops were never attempted in the frozen full run: the three
   VeeR wrappers, Iguana, and mriscv. ReonV's `leon3x` is another demonstrated
   autonomous ranking miss. MCP could propose a top, but the current
   deterministic candidate-preservation criterion remains a separate
   Discover problem.
2. **Source and compilation input evidence.** Thirteen native
   Verilog/SystemVerilog cases remained partial. Their saved diagnostics need
   individual classification; the category alone does not prove one shared
   Discover defect. VHDL has passing cases whose selected closure is shorter
   than the reference, and Bluespec may choose one of several static RTL
   providers. Lint success alone cannot resolve those semantic comparisons.
   Source ordering, includes, defines, flags and parameter bindings must be
   compared at the effective job stage rather than by raw JSON equality.
3. **Preparation and patches.** Six native Verilog/SystemVerilog cases were
   explicitly preparation-dependent in the frozen full run. NOEL-V needs
   patched VHDL generic defaults. VeeR EH1's ordinary report lacks its
   generated header; a separate source-only checkpoint demonstrates a
   repository-backed Perl preparation recipe and a validated RTL candidate.
   MCP is a plausible proposal source when the required preparation is not
   deterministically selected, but a proposal is not a validated job.
4. **Tool versions and environment.** Scala/Chisel's unresolved cases include
   absent offline dependencies, pinned submodule/source setup, and resource
   limits. Repository files or failed tool logs can often identify an exact
   version. MCP can report that evidence; it cannot by itself download a
   missing artifact or lift a sandbox memory cap. The [Scala audit](scala-chisel-cohort-20261209.md)
   identifies the six remaining cases individually.
5. **Experiment-specific variants.** KianV's board-specific defines,
   Ibex variants, and the five Bluespec labels are not uniquely determined
   by a shared source tree. Caller-supplied selections must be marked guided;
   MCP must not claim to discover an arbitrary benchmark choice from a label.

The [Verilog interim criterion](verilog-sv-reference-top-interim-criterion.md),
[VHDL audit](vhdl-warning-and-scala-baseline-20261206.md),
[Scala audit](scala-chisel-cohort-20261209.md), and
[Bluespec variant report](../evidence/bluespec-guided-variants-20261209.md)
give the detailed case evidence and limitations behind these counts.
