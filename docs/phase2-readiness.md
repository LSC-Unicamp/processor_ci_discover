# Phase 2 readiness and verified progress — 2026-11-26

Consolidation commit `7cbc713` merged the Phase 2 report and diagnostic work into the assigned Discover child. The merged branch passed `python -m pytest -q`: **205 passed**. Its GHDL/Verilator inherited-stdout timeout regression failed for GHDL before correction and passed for both after correction. See [consolidation review](consolidation-review-2026-11-26.md) for the preservation and merge record.

| Package | Implemented and independently checked | Still required before completion |
| --- | --- | --- |
| 2A report contract | `core/api.py` has candidate/invocation IDs and ordered invocation records; `schemas/report-schema-v1.json` and tests cover HDL reports; `core/output.py` records Git/tool provenance. | Generator command/artifact evidence, report/job digests, source revision pin/replay across two paths, schema checks for all output branches. |
| 2B diagnostics | Both HDL adapters classify common errors, retain raw logs and have table fixtures in `test_diagnostics_adapters.py`. | End-to-end real failed-tool fixtures, source context and exact candidate/invocation linkage for all errors, false-positive audit. |
| 2C bounds | Per-command timeout and process-group cleanup now cover partial output and an exited child whose descendants retain stdout. | Total run deadline, output/resource caps, exact stop reason, detached-descendant policy and candidate-limit semantics. |
| 2D isolation | No accepted isolation adapter. | Bounded disposable execution for Bender/FuseSoC/generator scripts; source/config immutability proof. |
| 2E CLI | Legacy CLI still returns 0/1 and prints a `Result:` prefix. | Stable JSON/text modes, distinct result codes and consumer migration tests. |

**Gate:** Phase 1 remains validated by the earlier merged implementation and 63-test main baseline; Phase 2 remains open. The HDL gate is source/include existence plus Verilator lint or GHDL analyze and elaborate. Neither successful lint nor the legacy `is_simulable` spelling proves executed simulation. `rv32i` and `two_memory=false` are labeled compatibility assumptions. Detailed next assignments and acceptance cases are in [phase2 implementation plan](phase2-implementation-plan.md); cross-tool additions are in [remaining implementation plan](remaining-implementation-plan.md). The proposed neutral schema/resolver must pass CFG-01/02 legacy effective-input comparison before any production migration.
