# VHDL source planning follow-up, 2026-12-06

This bounded follow-up used pristine RV-Bench source checkouts and deterministic
Discover only. No reference top or source list entered autonomous discovery.
The evaluator ran with GHDL 6.0.0, 90 seconds per run, two parallel cases and
four attempted candidates. Its saved reports and candidate configurations are
in the directories linked below.

| Configuration | Baseline | Rerun | Evidence |
| --- | --- | --- | --- |
| potato | Reference `pp_potato` failed after its direct VHDL entity dependencies were ordered late. | `pp_potato` validated with the same 24 reference source paths. The order differs but compiles and elaborates. | [Source-order rerun](/home/gabcro/orca/evaluations/discover-vhdl/source-order-cf9d1c7-20261206/cases/potato/autonomous/evaluation.json) |
| ORCA | `orca` omitted `oimm_throttler.vhd` and placed component dependencies late. | `orca` validated with the exact 23 reference source paths in order, read from its own `ip/orca/hdl/Filelist`. | [Source-order rerun](/home/gabcro/orca/evaluations/discover-vhdl/source-order-cf9d1c7-20261206/cases/ORCA/autonomous/evaluation.json) |
| NOEL-V | `noelvcpu` attempted 1,034 source occurrences in one GHDL work library and failed on missing `grlib`. | Source-owned manifests select 51 ordered files across `gaisler`, `grlib` and `techmap`. All analyze; strict elaboration stops at an unbound component in `techmult.vhd`. The reference's 108-file list fails at the same error under the same strict gate. | [Discover rerun](/home/gabcro/orca/evaluations/discover-vhdl/library-plan-bf188fa-20261206/cases/NOEL-V/autonomous/discovery-report.json), [reference replay](/home/gabcro/orca/evaluations/discover-vhdl/library-plan-bf188fa-20261206/reference-strict-replay.json) |
| ReonV | Guided `leon3x` attempted 926 source occurrences in one work library and failed on missing `grlib`; the autonomous four-candidate budget did not reach it. | Guided `leon3x` selects 65 ordered files across the three libraries. All analyze; strict elaboration stops at the same `techmult.vhd` binding error as the 109-file reference. The autonomous ranking still leaves `leon3x` untried at rank 76. | [Guided rerun](/home/gabcro/orca/evaluations/discover-vhdl/library-plan-bf188fa-20261206/cases/ReonV/guided/discovery-report.json), [reference replay](/home/gabcro/orca/evaluations/discover-vhdl/library-plan-bf188fa-20261206/reference-strict-replay.json) |

The general source-order fix adds unique direct `entity work.<name>` edges to
the static planner. A bounded local `Filelist` parser preserves an authored
VHDL compilation order when the selected top appears in the file. The
multi-library planner uses repository `dirs.txt`, `vhdlsyn.txt` and
`vhdlsim.txt` evidence, with uniquely named source dependencies under the
same library layout where the manifests omit a required file. It analyzes
each selected file in its source-owned library and records those assignments
in the failed candidate evidence. The GRLIB-style route uses a single
effective VHDL-93 command standard; its first saved run exposed and then
corrected a duplicate `--std=08` flag.

The NOEL-V/ReonV results establish the original library and overbroad-source
planning gap as repaired at the analyze boundary. They do not establish a
validated equivalent configuration: the strict binding rule also rejects the
reference file lists, and the selected closures are smaller. ReonV candidate
ranking is an independent remaining gap. These cases need a separate
validation-policy and source-equivalence review; this follow-up did not relax
binding checks or claim behavioral correctness.
