# VHDL warning policy and Scala-source baseline, 2026-12-06

## VHDL: complete pristine-source rerun

Discover revision `ce313f1` stopped promoting GHDL component-binding warnings
to fatal errors. A real GHDL regression confirms that an unbound component
warns but does not prevent elaboration. The deterministic evaluator reran all
17 VHDL release configurations with GHDL 6.0.0, two concurrent cases, a
90-second case budget, four autonomous candidates and a guided diagnostic.
The pinned RV-Bench revision was `bc47952`; MCP and agent assistance were off.
The [manifest](/home/gabcro/orca/evaluations/discover-vhdl/all-warning-policy-ce313f1-20261206/manifest.json)
retains every candidate, report and invocation.

| Result | Cases | Interpretation |
| --- | ---: | --- |
| Reference top selected and GHDL gate passed | 15 | Top and compile/elaboration gate agree; this does not prove source equivalence or behavior. |
| Validated other top; reference top untried | 1 | ReonV selected `sgmii`; `leon3x` was rank 76 and validated only in the guided run. |
| No validated candidate on pristine source | 1 | NOEL-V reached elaboration with 51 ordered files, then failed on out-of-range generic defaults. Its RV-Bench patch changes those defaults and the patched native validator passes. |

Only six successful selected candidates use exactly the reference source-path
multiset: ORCA, f32c, the three neorv32 configurations and potato. Nine
matching-top successes use smaller closures. For example, Rudi-RV32I uses
1 of 11 reference files, leaf 2 of 17, and F03x 3 of 9. Their unbound
component warnings remain visible in the saved GHDL logs. These outcomes
satisfy the narrow matching-top plus validation gate, but do not establish a
functionally equivalent source closure. ReonV's guided `leon3x` uses 65 files
against the reference's 109. The prior [source-planning audit](vhdl-source-planning-followup-20261206.md)
explains the repository manifests and benchmark patches. NOEL-V and ReonV
were evaluated on pristine commits here; patched native validation is a
separate preparation comparison.

## Scala/Chisel: representative deterministic baseline

The release has 29 configurations with Scala in the authored `source_files`.
They are classified by source language, not by the generated Verilog suffix.
All 29 declare preparation and all reference generated RTL inputs are absent
from their pinned Git trees. The new
[`evaluate_rvbench_scala.py`](../../scripts/evaluate_rvbench_scala.py)
pins source-tree, reference config, recipe and patch digests; it runs a clean
checkout without MCP, agent fallback or benchmark recipe injection. A prior
inventory erroneously observed ignored files in RV-Bench's working checkout;
revision `16a80fa` corrects this by checking `git ls-tree` at each pin.

Thirteen representatives were run at Discover revision `16a80fa` with two
concurrent cases, a 60-second case budget and four candidates. The
[corrected manifest](/home/gabcro/orca/evaluations/discover-scala/representative-16a80fa-20261206/manifest.json)
retains invocation logs and reports. All 13 stopped before generated RTL
validation. Eleven needed an SBT/Mill distribution or dependency unavailable
in the isolated offline runtime; NutShell and homemade-riscv instead failed
at SBT Isolate startup. These are **preparation/environment-blocked** results,
not 13 demonstrated HDL discovery failures. None establishes matching top,
source equivalence, or a usable neutral config.

The same pinned implementation then ran the full 29-configuration Scala-source
cohort. The [full manifest](/home/gabcro/orca/evaluations/discover-scala/all-16a80fa-20261206/manifest.json)
and digest-bound [audited outcomes](/home/gabcro/orca/evaluations/discover-scala/all-16a80fa-20261206/audited_outcomes.json)
record 23 unavailable offline dependencies/distributions and six SBT Isolate
startup failures. All 29 have absent reference generated RTL in their pinned
trees, so the primary audited outcome is **preparation-dependent** for 29/29,
with the environment blocker retained separately for each case. SiFive
Freedom E310 also lacks 319 authored Scala paths at its pin; source checkout
or submodule preparation must be resolved before any top/source assessment.
No Scala configuration passed or failed the RTL validation gate because none
reached it. The denominator is all 29 Scala-source configurations, not just
the 13 representatives.

| Representative | Distinct question | Observed boundary |
| --- | --- | --- |
| VexRiscv and vexriscv_minimal | Shared repository, different generator presets | Discover selected Mill because `build.sc` exists, while the reference invokes SBT; Mill distribution download failed. |
| MagiCore | Multiple plausible generator entry points | Discover first selected a SoC generator, whereas the reference selects `GenCorpusMagi`; Mill download failed. |
| NutShell | Make/FIRTOOL preparation | Reference invokes `make verilog BOARD=pynq CORE=inorder`; Discover tried a synthetic SBT main and SBT Isolate failed. |
| sodor_1stage and sodor_5stage | Variant-specific project selection | Reference uses different SBT projects; Discover tried the same synthetic `Sodor.GenerateVerilog` for both; dependency download failed. |
| Fuxi and homemade-riscv | Repository preparation and working directory | Fuxi needed offline SBT/firtool inputs; homemade-riscv's reference runs SBT from a chapter subdirectory while Discover tried root SBT, which failed at Isolate startup. |
| NaxRiscv, VexiiRiscv, chiselv, riscv-mini, riscv32-cpu-chisel | Diverse SBT/Mill projects and generated tops | Every attempt stopped at unavailable build dependencies, before RTL or candidate-top validation. |

The first four rows expose *recipe-selection differences*, but no run yet
shows whether a corrected recipe produces equivalent RTL. The next empirical
step is to provide reproducible offline tool/dependency inputs or a separately
pinned prepared source tree, then compare generated artifacts and Discover's
top/source/parameter decisions. Do not count the current tentative Scala
class-name guesses as successful top discovery. The benchmark recipes were
used only after the run for this audit.
