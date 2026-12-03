# Phase 7D.4 pinned generator selection

The [saved schema-valid report](report.json) records a real, bounded selection of
`design.selected_values.branch_prediction = "STATIC"` for VexRiscv. The
approved neutral `project_selected_values` contract projected it to the
`vexriscv` private recipe. This adapter accepted only the reviewed SBT main
class `vexriscv.demo.VexRiscvCachedWishboneForSim`, whose pinned authored Scala
file (SHA-256 `3f1faab1c1988a8a36216f681e91b4993a846f9b70c0cdde44760b3f46c81ff2`)
sets `prediction = STATIC`. Other private values remain blocked before a
generator command and cannot become generic CLI options.

The disposable source checkout was at revision
`2130484fe93c04edc0f17a4991108fdef9db89b3` with no tracked changes.
The existing reviewed VexRiscv config and recipe digests were checked before
execution. JDK 17, SBT 1.6.0, and all 274 cached artifacts were provisioned
from the pinned RV-Bench artifact manifest, each checked by SHA-256. Bubblewrap
disabled network access, and the run had a 180-second budget. No original
source checkout was modified.

Report ID `c713dc3d580cf9cdd4417361d9a47a25b3efcd9e08747b5f4ba1c7759f2d0e81`
has `final_status=success` and candidate `compilation_success`. The actual
producer argv was `sbt -java-home /usr/lib/jvm/java-17-openjdk "runMain
vexriscv.demo.VexRiscvCachedWishboneForSim"`; its invocation succeeded in
Bubblewrap, followed by successful Verilator lint. The generated
`VexRiscv.v` digest is `465818cbe2ff15dce9fc73f1508b9513eb5eefdaa8700ed75757ca7001167b8f`.
The report records eleven digested authored sources, eleven source-to-output
recipe links, and no lineage errors. This is one selected recipe value, not
evidence for other VexRiscv parameters or arbitrary SBT/Mill recipes.
