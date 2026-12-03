# Frozen Phase 8 representative checkpoint

The single Phase 8F.3 checkpoint combined one pinned real SV source, a real
GHDL VHDL selection, the saved real pinned VexRiscv generator result, one
preflight conflict, one job-budget stop, approved stage defines and legacy CLI
compatibility. The focused command below passed **9 tests** on the integrated
tree with the neutral contract package on `PYTHONPATH`:

```sh
PYTHONPATH=/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src:. \
python -m pytest -q \
  tests/test_phase8_hdl_search_cli.py::test_sv_seed_budget_and_report \
  tests/test_phase8_hdl_search_cli.py::test_vhdl_rejected_neighbor_has_no_config \
  tests/test_phase8_hdl_search_cli.py::test_conflicting_seed_and_required_budget_stop_before_job \
  tests/test_phase8_hdl_search_cli.py::test_reviewed_stage_macro_search_has_exact_effective_inputs \
  tests/test_phase8_generator_search.py::test_saved_generator_search_links_actual_jobs_and_neutral_variant \
  tests/test_phase8_generator_search.py::test_wrong_private_value_blocks_without_generator_job \
  tests/test_phase7_variant_cli.py
```

The pinned SV run used exact `picorv32.v` bytes from RV-Bench core revision
`87c89acc18994c8cf9a2311e871818e87d304568` in a disposable one-file
checkout. Its source SHA-256 was `0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622`.
Verilator 5.054 validated `ENABLE_COUNTERS=1`, the saved attempt referenced
its actual invocation, and the report and published neutral v1.1 variant
validated against their schemas. The compact [pinned SV evidence](evidence/phase8-checkpoint-picorv32.json)
records its report ID, complete vector ID, ordered command and artifact
digests. The full checkout's unrelated FuseSoC preparation failed, so this
checkpoint claims only the exact source-only RTL-validation profile.

The VHDL fixture executed a successful seed and a rejected neighbor with
GHDL 6.0.0; the rejected attempt retained invocation/report evidence and no
usable config. The conflict stopped before a tool job, and the one-job cap
left the remaining candidates explicitly untried. The approved macro fixture
validated distinct Boolean variants and exact integer define tokens without
placing macros in neutral `design.selected_values`.

The [pinned generator report](evidence/phase8c-generator-search/report.json)
records one real bounded offline SBT 1.6.0 and Verilator success for VexRiscv
`branch_prediction=STATIC`, eleven source-to-output links and a distinct
[neutral variant](evidence/phase8c-generator-search/neutral-config.json).
Other private values block before generation. The generator result was reused
as saved, digest-verified evidence; no duplicate expensive SBT run or broad
RV-Bench corpus was performed for this checkpoint. Compile success does not
establish behavioral qualification or legal values beyond the exact validated
vectors.
