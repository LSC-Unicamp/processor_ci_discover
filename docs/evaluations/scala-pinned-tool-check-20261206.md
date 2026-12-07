# Pinned Scala generator check, 2026-12-06

This is a bounded diagnostic on VexRiscv, chiselv and NutShell. The source
inputs were fresh local clones at their RV-Bench pins; no original processor
checkout or reference configuration was edited. RV-Bench applied its declared
patches only to private prepared copies. Preparation used its receipt-pinned
tool assets with `RVBENCH_OFFLINE=1`. The exact [tool receipts and versions](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/tool-provision.json)
and [rerunnable preparation script](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/run_native_prepare.py)
are retained outside the repositories.

| Configuration | Source pin | Generator environment | Private generated output | RV-Bench validation | Discover guided RTL lint |
| --- | --- | --- | ---: | --- | --- |
| VexRiscv | `2130484` | SBT project 1.6.0, pinned SBT launcher, JDK 17 | 1/1 files | Passed | Passed |
| chiselv | `01305a2` | Mill 0.11.7, firtool 1.62.1, JDK 17; declared patch applied | 10/10 files | Passed | Passed |
| NutShell | `aa012af` | Make 4.4.1 selecting Mill 0.12.17 and firtool 1.144.0, JDK 17; declared patch and pinned `difftest` submodule present | 58/58 files | Passed | Passed |

All three preparations were executed anew (`reused=false`), and their
[VexRiscv](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/VexRiscv.json),
[chiselv](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/chiselv.json)
and [NutShell](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/NutShell.json)
records include generated-file SHA-256 values and native validation outcomes.
The [guided Discover check](/home/gabcro/orca/evaluations/discover-scala/provisioned-pinned-20261206/run_discover_guided_lint.py)
used each reference top and file list **only after preparation**. Discover's
Verilator gate returned exit 0 for all three prepared closures. This proves
that its downstream lint accepts these artifacts; it does not prove autonomous
top, recipe, variant or source discovery.

The final [autonomous Discover rerun](/home/gabcro/orca/evaluations/discover-scala/provisioned-autonomous-fixed-env-d30020b-20261206/manifest.json)
used revision `d30020b`, MCP disabled, the host `/usr/bin/bwrap` and the
project Python with required dependencies. It produced no usable config:

| Configuration | Discover's first attempted command | Observed result | Comparison with successful private preparation |
| --- | --- | --- | --- |
| VexRiscv | `mill test.runMain vexriscv.demo.VexRiscvCachedWishboneForSim` | Sought Mill 1.4.0 from Maven inside the network-disabled sandbox and failed. | Source has both `build.sc` and `build.sbt`; Discover prefers Mill, while the successful recipe uses SBT 1.6.0. |
| chiselv | `mill design.runMain chiselv.RVFI` | Sought Mill 0.11.7 from Maven inside the sandbox and failed. | The successful CPU-only `CorpusCpuEmit` entry point is added by the declared benchmark patch; the tested pristine source lacks it. |
| NutShell | `sbt "runMain system.GenerateVerilog"` | SBT failed at Isolate startup (code 801). | The successful recipe uses `make verilog BOARD=pynq CORE=inorder` and its pinned Mill/firtool environment. |

Two preliminary runs exposed evaluation-environment mistakes, not processor
results: RV-Bench's toolchain PATH selected an OSS CAD Bubblewrap that could
not create a namespace here, and a later PATH change selected a system Python
without PyYAML. The final autonomous run fixes both; the logs above are its
recorded outcomes.

The missing link is now specific: Discover's Bubblewrap runner fixes PATH to
`/usr/bin:/bin` and uses a fresh Coursier cache, so the pinned SBT/Mill/firtool
assets used by native preparation are not effective inputs to its generator
jobs. It also chooses a single build tool from file presence and guesses a
main command. The next focused implementation should accept a trusted,
versioned tool/dependency bundle and select a repository-evidenced recipe
(tool, project, entry point, arguments and workdir). Distinct VexRiscv
presets remain distinct candidates. For chiselv, the CPU-only reference path
is explicitly preparation-dependent because its entry point does not exist
before the benchmark patch. A separate prepared-RTL input path would allow
Discover to evaluate such cases without claiming it discovered the patch.
