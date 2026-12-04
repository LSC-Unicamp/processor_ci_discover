# Interim reference-top criterion for native Verilog/SystemVerilog evaluation

For the current evaluation, a Discover job is sufficient when any saved
candidate with the RV-Bench reference top name passed Discover validation.
The candidate may be the selected primary or a validated alternative. When a
different top validates after the reference-top candidate fails, preserving
the failed reference-top configuration and its diagnostics is also sufficient
for the current discovery checkpoint. A reference top that was never tried is
not sufficient. This criterion does not establish behavioral or source-set
equivalence, and a candidate lint pass cannot override a failed required
preparation gate.

The frozen 150-case run at
`/home/gabcro/orca/evaluations/discover-verilog-sv/full-native-followup-14971f2-20261204`
has 80 selected reference-top validations and 14 validated reference-top
alternatives. Of those 14 alternatives, 11 have standalone saved configs in
that run. Ten other selected-top validations have a failed reference-top
attempt; eight have at least one saved failed reference-top config. Thus 99
of the frozen run's 150 cases already meet the interim criterion with saved
artifacts. Three validated alternatives and two failed reference-top attempts
were recorded only in the report, because the old `candidates/` export kept
selected roles rather than every attempt. Seven selected other tops without
ever attempting the reference top. The 39 cases with no overall validated
candidate retain their preparation, environment and discovery dispositions.

Discover now additionally saves every attempt under
`discovery/<core>/attempts/`, keyed by attempt index and candidate ID. The
existing role-selected `candidates/` export remains intact. The evaluation
harness checks exact candidate ID, top name, status and source file against a
saved standalone config before crediting preservation. Its source/flag/
parameter comparisons remain diagnostics rather than acceptance gates.

The five missing-artifact cases were rerun from the new revision under
`/home/gabcro/orca/evaluations/discover-verilog-sv/reference-top-artifacts-five-20261204`:
`RISCV_Single_Cycle`, `riscv-atom`, and `riscv_pipeline` each preserved a
validated reference-top alternative; `OpenXuantie_C906` and `openc910`
each preserved a failed reference-top config after a different top validated.
All five passed the interim criterion in that focused run. The original full
manifest and summary are unchanged. Its derived, read-only interim audit is
`analysis/reference-top-interim-assessment.json` alongside the frozen run.
