# VexRiscv opt-in final lint boundary

The [machine-readable capture](profile-boundary.json) records one actual
`rv_bench.core.rtl_validation._validate_with_verilator` call and one actual
`normalize_generated_config` profile lint call. Both ran Verilator 5.054 on
`/tmp/cfg02-vex-native/producer/VexRiscv.v` in the same checkout. Before
execution, the file's raw SHA-256 was verified as
`8cd791c31056ee17e37799366f6046e95ac6c5f0edbbdf5362ba287a476f1b96`.
The native config's byte digest was also verified against the pinned request.

The native call was captured by wrapping its `_run_command` boundary, then
calling the original function. Discover used the same
`normalize_generated_config` invocation path used by the Chisel report route;
the opt-in profile is passed from the reviewed SBT request into that path.
The complete 28-element argv and cwd are identical. Both calls succeeded.
The captured argv includes ordered category suppressions, `1800-2017`, two
defines, `VexRiscv` top and the same absolute RTL path. There are no include
directories or extra flags for this pinned config.

The earlier [Discover report](report.json) remains the accepted generator
report and used its own metadata-comment-free RTL. The [raw comparison](native-comparison.json)
retains both distinct RTL hashes and the exact one-line Git hash comment diff.
This comparison accepts that pinned metadata-only difference; it does not
claim byte equality or normalize RTL. No SBT generation was repeated for this
focused final-boundary capture.
