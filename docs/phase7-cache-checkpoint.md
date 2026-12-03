# Phase 7H representative checkpoint

The frozen 7H.5 checkpoint ran once on 2026-12-03 as one focused command:

```sh
PYTHONPATH=.:/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src python -m pytest -q tests/test_phase7_variant_cli.py::test_two_cpu_batch_and_legacy_bytes tests/test_phase7d_assembled_sweep_cli.py::test_verilog_bounded_dedup_and_authored_values tests/test_phase7_checkpoint.py::test_selected_generator_report_links_projection_and_real_output tests/test_phase7g_report_clues.py::test_selected_top_clue_and_read_only_reference tests/test_phase7_generated_cache_runner.py::test_selected_generated_lint_miss_hit_corruption_and_changed_bytes --tb=short
```

Result: **6 passed in 2.57s**. The two-CPU and bounded-sweep fixtures ran
through the current opt-in CLI and Verilator. The generator check validated the
schema and selected-value/output linkage of the already accepted real pinned
VexRiscv SBT/Verilator report; it did not repeat that producer run. The clue
fixture checked the saved digest-bound read-only handoff. The cache fixture
intercepted Verilator to exercise miss, verified hit without a fabricated lint
invocation, corrupt-entry rebuild, changed-byte bypass and report/schema
evidence. It is a fixture check, not a claim of a corpus cache hit.

The opt-in cache is limited to a selected generated-Verilog lint job with
complete source, command, version and environment evidence. Unknown or dirty
inputs bypass reuse. The current `generated-verilator-lint-v2` gate identity
also rejects an exit-zero log with a `%Error` line. Ordinary discovery and
neutral core-config/v1 remain unchanged.
