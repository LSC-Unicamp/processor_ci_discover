# Validation budget for new Discover tickets

Apply `/home/gabcro/Code/Processor_CI/coordination/testing-policy-v3.md` before writing each implementation ticket. Historical DIS-P2A-001 through 024 tickets retain their original evidence but do not prescribe future full-suite reruns.

Include this block in each new ticket:

> **Risk and validation budget:** `[low|medium|high]` because `[specific behavior]`. Worker runs `[zero or exact one to three focused commands]` and `git diff --check`; no full suite. Supervisor inspects the diff and worker evidence at the resulting worktree state; reruns `[specific command]` only if code changes, evidence is incomplete, or this completes `[named feature checkpoint]`. Defer broader suite to `[named milestone or integration checkpoint]`.

Reuse existing tests before adding fixtures. A red regression is useful only for a meaningful uncovered behavior; avoid another per-language matrix where existing cases already establish the contract. Record exact command, exit status, tested state and elapsed test time when available. Classify failures as introduced, pre-existing, unrelated, environment-dependent or infrastructure-related. Do not mark deferred validation complete.
