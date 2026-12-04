# Native Verilog/SystemVerilog evaluation follow-up

The unchanged full-corpus baseline is in
`/home/gabcro/orca/evaluations/discover-verilog-sv/full-native-20261204`.
It evaluated 150 native Verilog/SystemVerilog configurations from RV-Bench
revision `bc479527debe00bee704f16a86b2ae739114adad` with Discover revision
`84008ee9dfe0941975c48d0d541fc1cc63fab5f9`. All follow-up runs below
are separate and keep MCP and agent correction out of discovery.

## Applied changes and measured effects

| Change | Evidence | Result |
| --- | --- | --- |
| Compare the selected lint source set with reference `sim_files` when present; retain base `files` as a separate comparison. Inspect selected argv defines, flags, and known language-standard aliases. | `comparison-v2.json` under the baseline `analysis/` directory; 23 focused evaluator tests. | Among the baseline's 78 validated reference-top selections, exact selected-source order matches rise from 12 base-only matches to 18 simulation/base matches. This is a comparison correction, not six newly successful cores. |
| Resolve in-root include files in search order and preserve candidate paths that are already repository relative. | `path-fix-six-20261204` (six cases). | `RV32i-Verilog` and `yarvi` validate the reference top. Four FemtoRV variants now reach existing source paths; three remain blocked and `femtorv_petitbateau` validates a different top. |
| Reject demonstrated nonprocessor utility fallbacks after candidate failure. | `fallback-filter-five-20261204` and `cva5-fallback-check-20261204`. | `RS5`, `muntjac`, `kronos`, `cva5`, and `cva6` no longer present a validated helper as a reproduced CPU. Their underlying CPU discovery failures remain. |
| Bound graph instance scanning and structural ranking scans on large HDL sources; cache per-file instantiation analysis within a ranking run. | `graph-fix-riscv-simple-20261204`, `ranking-linear-openpiton-20261204`, `ranking-linear-checkpoint-20261204`, `ranking-cache-e603-20261204`. | All five original 150-second timeout cases now finish within 60 seconds in the focused runs: `riscv-simple` about 4 s, `OpenPiton_Ariane` about 11 s, `openc910` about 20 s, `soric_project` about 52 s, and `e603_hbird` about 55 s. The last two validated unrelated tops, while the other three remain blocked or without success. |
| Stop treating an `initial` block alone as testbench evidence for a module with ports. | `femtorv-ranking-20261204`; 51 focused graph/ranking/evaluator tests and `ranking-regression-three-20261204`. | The ported `FemtoRV32` declarations are no longer mislabeled solely by optional bench initialization. `nerv`, `ibex`, and `cv32e40p` still validate their reference tops. FemtoRV autonomous selection remains unresolved. |

The six-case path rerun and the five timeout cases were independent focused
runs. None of these counts modifies the frozen 150-case baseline. Validation
means the selected candidate passed Discover's frontend gate; it does not by
itself prove RV-Bench simulation or behavioral equivalence.

## Remaining bounded limitations

- The FemtoRV repository contains many tutorial modules named `Processor`
  and many distinct files declaring `FemtoRV32`. The current candidate budget
  tries tutorial declarations first; reference `FemtoRV32` files are preserved
  around ranking positions 164–175 but never attempted. The four rerun
  outcomes are three blocked and one validated wrong top. This requires a
  separately measured candidate-ranking change, not a larger attempt budget
  or a repository-specific rule.
- `riscv-simple`, `OpenPiton_Ariane`, and `e603_hbird` now produce reports
  inside the budget but still lack a validated reference-top configuration.
  `openc910` and `soric_project` validate other tops, so their timeout removal
  does not establish reproduction.
- A bounded increase in RSD's dependency-attempt budget passed additional
  package errors but reached pin/type errors without a usable configuration;
  it was reverted. Sargantana's referenced `fpnew_pkg.sv` is in an unpopulated
  nested submodule in the pristine source export, so that case needs source
  preparation. KianV has multiple board-specific macro values without a
  unique autonomous choice. No reference-derived flags were injected.
- Strict reference equality remains an intentionally narrow diagnostic. The
  evaluator records top, source, include, define, flag, language and parameter
  evidence separately; it does not infer functional equivalence from lint.

The follow-up implementation revision is `56c8400`. The changed paths were
checked with 51 focused tests; the three previously successful representative
cores were rerun once after the final ranking change. No complete corpus
rerun, later HDL group, Wrapper, Inspector, MCP, or agent-assisted fallback
was started as part of this follow-up.
