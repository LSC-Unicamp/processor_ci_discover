# Discover supervisor state

Updated: 2026-11-26. Assigned ORCA worktree `/home/gabcro/orca/workspaces/processor_ci_discover/hippocamp`, branch `Phase-1-Refactoring`.

## Verified foundation

- Consolidation commit `7cbc713` includes main `e8e480f`, the Phase 2 report branch `ac167b4`, the formerly dirty Verilator timeout fix, a matching GHDL fix and a focused inherited-stdout regression. Independent full suite: 205 passed in 20.69 s.
- Dirty old Phase 1 work was preserved in stash `stash@{0}` and `/home/gabcro/Code/Processor_CI/coordination/discover-preservation/`. It is superseded by merged Phase 1 implementation and must not be blindly applied. Original nested worktrees remain intact.
- Phase 1 checked tasks in `Roadmap.md` are backed by code and regression tests. Phase 2A/B/C have partial HDL implementations but remain open; 2D/2E remain open. The latest status is `docs/phase2-readiness.md` and consolidation rationale is `docs/consolidation-review-2026-11-26.md`.
- Detailed task contracts: `docs/phase2-implementation-plan.md` for 2A–2E and `docs/remaining-implementation-plan.md` for D3-A through D7-D and DIS-01 through DIS-04. The current cross-tool boundary is `/home/gabcro/Code/Processor_CI/coordination/shared-contract-v0.md`.

## Next eligible worker slices

1. `2A-GEN-EVIDENCE`: one generator-command invocation/evidence path, without changing report schema architecture. Supervisor must inspect current producer and define exact fields/files before assignment.
2. `2A-REPLAY-FIXTURE`: pinned HDL fixture replay across two checkout roots with ordered command and stable-ID comparison. Avoid overlap with generator evidence worker files.
3. `2C-OUTPUT-LIMIT-TEST`: add a focused failing subprocess fixture for excessive stdout before implementing the output cap; assign correction after review.

No new Discover implementation worker was launched before consolidation and planning. All implementation workers must use `ic-qwen/qwen3.6-35b-a3b-nvfp4`, with small self-contained assignments and ORCA completion reports. Supervisor model must be `gpt-6-sol` medium. Record each worker's task/dispatch ID, scope, model, test result, review decision and commit below before delegating its successor. Do not poll running workers; finish the turn and let ORCA wake the supervisor.

## Pending cross-tool decisions

- `CFG-01/02` neutral distribution API and 202-config effective-input comparison. No private schema/resolver implementation in Discover.
- Stage-specific source selection and parameter bindings may be planned/prototyped in report-only form, but publication migration waits for the shared contract.
- Wrapper owns interface/topology validation. Inspector remains untouched in this phase.

## Active assignments

- Active: `2A-INVOCATION-SOURCE-SNAPSHOT`, worker `DIS-P2A-002`, ORCA task `task_04fdb294d607`, dispatch `ctx_80c95bb6c147`, model `ic-qwen/qwen3.6-35b-a3b-nvfp4` (verified installed). Owns only `processor_discover/runners/verilator_runner.py`. Depends on pinned red replay fixture `b98c607`; fills ordered `source_files` on Verilator invocation records including failed and unavailable commands. Review/tests/commit pending.
- Reviewed as partial red fixture: `2A-REPLAY-FIXTURE`, worker `DIS-P2A-001`, ORCA task `task_e64a9127e1f2`, dispatch `ctx_37e0d86add9b`, model `ic-qwen/qwen3.6-35b-a3b-nvfp4` (verified installed). Owned only new `tests/fixtures/phase2a_fail/CpuCore.sv` and `tests/test_phase2a_failing_replay.py`. Verilator pinned to 5.054 2026-11-01 rev v5.054; fixture SHA-256 `d0e546f3cce3985ac1e22e6a94de8b20086204b5a23143d0c8d4359a6328dce5`. Worker test initially passed and executed failed lint from a fresh second root. Supervisor strengthened ordered invocation evidence and independently found `source_files=[]` despite `input_files=['CpuCore.sv']`; focused test now fails at this required source snapshot. `git diff --check` passed. The worker again ended without `worker_done`; supervisor stopped its idle dispatch. Do not claim 2A replay complete until the producer records ordered source files and the focused test passes. Commit: `b98c607`.
- Rejected: `2C-OUTPUT-LIMIT-GHDL` retry, worker `DIS-P2C-003`, ORCA task `task_1fad03823fcb`, dispatch `ctx_70bca393ad9a`, model `ic-qwen/qwen3.6-35b-a3b-nvfp4` (verified installed). Owned only `processor_discover/runners/ghdl_runner.py`; dependencies: red fixture `e324183`, rejected worker review `5849b76`. Worker first implemented post-hoc truncation, then changed to a bounded ring but set `output_limit` at its 90% prefix boundary. Independent negative probe of a 950,000-byte successful command returned rc 1 and `output_limit`, below the required 1,048,576-byte threshold. Existing 21 focused/integration tests passed but did not catch this defect. Worker again ended without `worker_done`; supervisor stopped dispatch and restored the uncommitted diff. No accepted commit; 2C remains open.
- Rejected: `2C-OUTPUT-LIMIT-GHDL`, worker `DIS-P2C-002`, ORCA task `task_80231a6021e4`, dispatch `ctx_a396b28892f5`, model `ic-qwen/qwen3.6-35b-a3b-nvfp4` (installed model verified). Allowed only `processor_discover/runners/ghdl_runner.py`; dependency was red fixture commit `e324183`. Worker stopped at a local prompt despite ORCA guidance, edited the out-of-scope Verilator runner, and added a 30-second post-cap wait that violates the prompt return requirement. Supervisor stopped dispatch and restored both uncommitted runner edits. No accepted commit; GHDL flood test remains red. A narrower retry will use bounded streaming to EOF/deadline.
- Reviewed: `2C-OUTPUT-LIMIT-TEST`, worker `DIS-P2C-001`, ORCA task `task_ac564f421379`, dispatch `ctx_4fedcdaa2101`, model `ic-qwen/qwen3.6-35b-a3b-nvfp4` (verified installed with `opencode models`). Owned only `tests/test_subprocess_runner.py`; dependency was consolidated runner foundation at `3956529`. Supervisor restored scope after worker's first diff and finalized outcome/byte/prefix/tail assertions. Independent tests: `python -m pytest -q tests/test_subprocess_runner.py -k output_flood` → expected 2 failed (both return >1 MiB); `-k 'not output_flood'` → 30 passed; `git diff --check` passed. Accepted as a red regression, not as a completed 2C implementation. Worker ended twice without required `worker_done`; supervisor closed its idle dispatch. Commit: `e324183`.
