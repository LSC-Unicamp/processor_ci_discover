# Phase 8C pinned generator search

The [saved search report](report.json) and [neutral variant](neutral-config.json)
come from one successful bounded `search` attempt on the reviewed VexRiscv
`branch_prediction=STATIC` recipe. The source checkout was revision
`2130484fe93c04edc0f17a4991108fdef9db89b3`; the accepted source,
legacy config, recipe, `build.sbt`, and `project/build.properties` digests were
checked before generation. The request used the source-verified STATIC seed,
not a catalog default. Its variant ID is
`201dd24d3576fa3cde24ced624c721790fbca601b50cc5962377bed7a8237917`.

Report ID `49af0f58475ae2bc3cb79fe87de01f8c747286d841535aed938b0473b98902a3`
records successful SBT and Verilator invocation IDs
`7e41b75520e06032f6eb1a3a30440ca4ca484f2e745555c0ed8aaf2a4360357f`
and `354cc3f0266e5820da65ee7c711bbff01fbc8b094ecff701222793b8815bc612`.
The generated `VexRiscv.v` digest is
`465818cbe2ff15dce9fc73f1508b9513eb5eefdaa8700ed75757ca7001167b8f`.
The report has eleven source-to-output links and no lineage errors. Both
saved documents validate against their repository schemas.

The local run used JDK 17, SBT 1.6.0, and the existing 274-artifact RV-Bench
mirror after checking every artifact SHA-256. A disposable test harness pointed
SBT at that `file://` mirror; Bubblewrap disabled network access and the
search budget was 180 seconds. The original checkout was unchanged. An
earlier attempt failed because SBT's isolated scratch cache was empty; another
successful SBT/Verilator attempt exposed the Chisel candidate handoff gap,
which was fixed before the saved validated run. This evidence covers only the
one reviewed STATIC recipe and does not close the assembled Phase 8 review.
