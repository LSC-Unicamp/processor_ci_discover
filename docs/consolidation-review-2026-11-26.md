# Discover worktree consolidation review — 2026-11-26

## Inputs and preservation

- Assigned child `Phase-1-Refactoring` started at `6947f26`. Its dirty Phase 1 snapshot was saved as stash `stash@{0}` (message `Preserve pre-merge Phase 1 refactoring snapshot 2026-11-26`) and as binary patch plus untracked archive at `/home/gabcro/Code/Processor_CI/coordination/discover-preservation/`. It was independently run before preservation: 26 tests passed.
- `main` at `e8e480f` contains the later Phase 1 implementation (`7afeff7`, `8071280`) and its evidence fixes, Phase 2 preparation, and six local configuration-roadmap commits. Before integration, its 63 tests passed. The assigned child was fast-forwarded to this revision.
- Nested `gabcro/phase2-report-contract` at `ac167b4` contains 18 report, diagnostics and subprocess commits based on the merged Phase 1 line. Its dirty `verilator_runner.py` patch was separately preserved. The nested tree independently passed 203 tests. Its committed branch merged cleanly into the assigned child; the dirty patch was reviewed and applied there.

## Disposition

The old dirty Phase 1 implementation was **not** reapplied. Against current `main` it removes `processor_discover/core/candidate_export.py` and ten newer test modules, including `tests/test_phase1_gaps.py`; it replaces the later candidate/export logic with a partially implemented version. Its own `Phase1-review.md` records missing candidate exports, incomplete roles/evidence and a validation gate. The later merged work and 63-test suite supersede it. The stash, patch and archive preserve every original change for recovery; the Phase 1 and Phase 2 nested worktrees have not been deleted.

The Phase 2 branch's report contract, ordered invocation records, diagnostic adapters and timeout classification were retained. The dirty Verilator change removed a blocking pipe read and ensured group cleanup after the direct child exits. An added regression reproduced the remaining defect in GHDL: a direct child could exit while a descendant held stdout open, causing GHDL to return success only after the descendant finished, past a one-second deadline. The same bounded read and cleanup correction was applied to GHDL. Both runners now preserve partial output and classify this case as timeout within the deadline.

## Independent validation

1. Nested Phase 2 before integration: `python -m pytest -q` → **203 passed** in 19.59 s.
2. Current main before integration: `python -m pytest -q` → **63 passed** in 1.99 s.
3. Old dirty Phase 1 before preservation: `python -m pytest -q` → **26 passed** in 0.38 s.
4. New inherited-pipe regression before GHDL fix: GHDL failed (returned `rc=0` after the deadline), Verilator passed.
5. Consolidated child after both runner fixes: `python -m pytest -q` → **205 passed** in 20.69 s; `git diff --check` and staged diff checks passed.

## Remaining review and scope

The 205 green tests establish the covered behavior, not full Phase 2 completion. The proposed report contract still needs representative fixture replay and consumer review. Timeout cleanup is process-group scoped: a child that starts a new session can escape its parent's group; current tests explicitly demonstrate that case. Broader descendant cleanup policy and bounded output/resource limits remain open Phase 2C work. Repository-script isolation and stable CLI result/exit modes are also open. No Discover implementation workers should start until the roadmap and detailed plan have been reconciled against this foundation.
