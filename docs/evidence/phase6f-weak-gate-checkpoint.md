# Phase 6F.2 — Weak-Gate Checkpoint Evidence

## Summary

This checkpoint validates that a fake-agent proposed patch which passes the weak
check (valid diff syntax, clean patch application) is still rejected when the
exact required parent lint gate (Verilator) fails. The Phase 6D revalidation
records rejection with no usable config, and the Phase 6E publication policy
blocks publication.

## Test Matrix

| Test | Scenario | Weak Check | Parent Gate | Phase 6D | Phase 6E |
|------|----------|-----------|-------------|----------|----------|
| `test_fake_agent_patch_weak_check_passes` | Valid patch, correct fix | Pass | Pass | — | — |
| `test_weak_check_passes_but_parent_lint_gate_fails` | Invalid fix | Pass | Fail | Rejected | Blocked |
| `test_phase6d_revalidation_records_rejection_no_usable_config` | Bad fix | Pass | Fail | Rejected, no config | — |
| `test_phase6e_policy_blocks_rejected_patch` | Validation failed | — | — | — | No publish, no review |
| `test_phase6e_policy_syntax_gate_cannot_publish` | Syntax-level gate | — | — | — | No publish (weak gate) |
| `test_phase6e_policy_build_only_no_gate_blocked` | No deterministic gate | — | — | — | No publish |
| `test_unavailable_verilator_gate_blocks_revalidation` | Verilator unavailable | — | Blocked | Blocked | No publish |
| `test_unavailable_gate_policy_blocked` | Gate unavailable | — | — | — | No publish (blocked) |
| `test_stale_source_blocks_revalidation` | Source tampered | — | Blocked | Blocked | — |

## Key Findings

1. **Weak check is insufficient**: A patch with valid diff syntax and clean
   application can still fail the exact required parent lint gate.
2. **Phase 6D revalidation correctly rejects**: The revalidation records
   `outcome: "rejected"` and `usable_config: null` when the lint gate fails.
3. **Phase 6E policy blocks publication**: No auto-publish, no review, and
   no usable config when validation fails or the gate is unavailable.
4. **Unavailable gate is blocked**: When Verilator is unavailable (version
   set to "unavailable"), revalidation raises `RevalidationBlocked` rather
   than silently passing.
5. **Source integrity enforced**: Tampered source is detected and blocks
   revalidation before the gate runs.

## Files

- `tests/test_phase6f_weak_gate_checkpoint.py` — 9 focused tests (all pass)
- Reuses existing `processor_discover.core.phase6_revalidation` and
  `processor_discover.core.phase6_publication_policy` helpers.
- No production modules, CLI/MCP, schemas, or checklist are modified.
