# Phase 2 implementation plan

Phase 2 makes failed configurations reproducible and useful for repair. The validation gate remains the RV-Bench config check: existing source/include paths followed by Verilator lint or GHDL analyze and elaborate. Simulation smoke is a separate evaluation metric.

**Reconciled 2026-11-26:** `7cbc713` merged the Phase 2 branch and corrected the inherited-stdout timeout defect in both HDL runners. Independent suite: **205 passed**. Packages 2A/2B/2C have implemented HDL slices, but their complete acceptance gates remain open. The older "decisions needed" table below is historical background; the normative contracts and pending work are specified after it. The shared cross-tool boundary is `/home/gabcro/Code/Processor_CI/coordination/shared-contract-v0.md`.

## Decisions needed before implementation

| Topic | Proposed contract | Check |
| --- | --- | --- |
| Report version | Keep the existing config schema at `2.0`; version `report.json` independently and document migration rules. | Old config consumers still load the canonical config. |
| Candidate identity | Derive a stable ID from normalized top, ordered sources, sorted includes, flags, parameters, and build context. | Same inputs give the same ID; changed build context gives a different ID. |
| Attempt identity | Give each tool invocation an ordered ID within its candidate. Keep immutable command arguments, cwd policy, input snapshot, exit or signal, duration, and log path. | Incremental retries and analyze/elaborate stages are individually visible. |
| Path policy | Store repository-relative input paths and a source revision; avoid temporary absolute work directories as replay inputs. | Reports can be compared across checkouts. |
| Unavailable tools | Treat a missing compiler, timeout, interruption, and resource exhaustion as distinct inconclusive outcomes. | None publish a usable config. |
| Pinned fixtures | Select a small RV-Bench subset with revision hashes and expected top/build outcomes. | Repeated runs are deterministic within the documented toolchain. |

## Bounded work packages

### 2A. Report contract and command evidence

Add stable candidate and invocation IDs, a versioned report schema, generator/tool/source provenance, and per-command records for Verilator and GHDL. Retain raw logs and existing canonical config fields. Start with the HDL paths; generator paths can follow as an explicit extension. Verify analyze and elaborate are separate GHDL invocations, retries remain ordered, no-command failures explain why, and reports serialize identically for pinned inputs except documented runtime fields.

**Invocation record contract** — each `CandidateInvocationRecord` carries two argv fields:
* `argv` — exact argument vector passed to the subprocess (evidence of what was actually run, including transient workdir paths).
* `replay_argv` — normalised argv with transient workdir paths replaced by ``--workdir=__WORKDIR__``. Substitute a writable work directory before replay and execute from the repository root.

Within a candidate, `invocation_index` is one-based and `invocation_id` derives from the stable candidate ID plus that index. Identical retries therefore have distinct IDs. `replay_fingerprint` hashes the normalized command and result; it may differ when logs differ. The ``report_schema_version`` field is independent of the canonical config ``schema_version`` (report ``1.0`` ↔ config ``2.0``).

### 2B. Structured diagnostics

Normalize missing module/entity, include/package, macro, file order, parameter mismatch, unsupported construct, vendor IP, and tool failure. Each diagnostic should carry category, raw message, candidate/invocation ID, source location when available, nearby source context, and a recovery class. Preserve the original log verbatim. Add table-driven Verilator and GHDL fixtures, including unknown-error fallback.

### 2C. Bounds and outcomes

Define candidate count, per-command timeout, and total run budget. Record the limit that stopped work and distinguish timeout, interruption, unavailable tool, resource limit, and ordinary validation failure. A stopped search must retain earlier candidate evidence and must not publish an unvalidated config. Verify process cleanup and budget behavior with controlled subprocess fixtures.

### 2D. Repository execution isolation

Inventory Bender, FuseSoC, and generator preparation commands. Run untrusted repository scripts in a bounded child workspace with explicit network, filesystem, time, and output policy. Record commands and outputs in the report. Verify that scripts cannot modify the source checkout or central config index outside the intended output path.

### 2E. CLI and migration

Add stable text and JSON modes with documented exit codes for validated, no-success, blocked, and tool failure. Include report paths and selected candidate IDs. Keep current CLI usage compatible, add migration fixtures for existing consumers, and test stdout independently of diagnostics on stderr.

## Dependency order and review gates

Implement 2A before 2B and 2C so later work has stable IDs and invocation records. Implement 2D before running untrusted project scripts in the pinned regression set. Complete 2E after the report and outcome vocabulary settle. Review each package's diff, tests, and fixture output independently before merge; do not mark a Phase 2 roadmap checkbox complete from a partial package.

## Normative Phase 2 contract and remaining implementation

The following specifications supersede the provisional wording above. Each task can be divided into smaller, nonoverlapping OpenCode assignments. The supervisor must pin exact file ownership and tests in each worker spec. An implementation is done only when the named behavior and negative cases are independently reviewed and tested, with a commit and evidence recorded in the Discover coordination state.

### Shared input, output and precedence

Input is a pinned checkout, the current CLI/API request, and optional explicit top, top file and dependency target. Output is the existing schema `2.0` canonical config only after the source/include plus Verilator lint or GHDL analyze/elaborate gate, up to three role-bearing candidate JSONs in `discovery/<name>/candidates/`, and a separate report JSON covering every attempted candidate. Candidate and report schemas are independent from the future `core-config/v1` audit target. No task may publish `is_simulable=true` as evidence of executed simulation; its legacy spelling must be accompanied by the actual validation level. Exact explicit CLI values override tool defaults, but a missing requested top creates a partial requested candidate rather than disappearing. The highest-ranked heuristic candidate is computed independently; duplicate identities merge roles. Failure must leave no stale canonical config or index entry from a prior run.

Repository-relative ordered paths and argv are replay inputs; absolute transient workdir paths may appear only in exact execution evidence, with a normalized `replay_argv`. Preserve `files` order; do not sort or set-union RTL sources. Missing, explicit null and empty values remain distinct. `march=rv32i` and `two_memory=false` are compatibility/bootstrap defaults with provenance, never validated ISA or topology facts. The audit's future source-set and parameter sections require CFG-01/02 before production migration.

### 2A — Complete report and replay evidence

**Objective/state.** Existing `CandidateResult`, `CandidateInvocationRecord`, `DiagnosticRecord`, `DiscoveryReport`, report schema v1 and HDL command evidence live in `core/api.py`, `core/output.py`, both runners, and `schemas/report-schema-v1.json`; tests in `test_phase2a.py` and `test_invocations.py` pass. Finish missing generator/preparation evidence, exact report identity/digests and a real replay fixture so a failed candidate can be reproduced.

**Input/output and rules.** For every invocation, record one-based ordered index, stable candidate ID, exact argv/cwd/source/include/flag snapshot, normalized replay argv, exit or signal, outcome, elapsed duration and raw log or explicit `not_run_reason`. Report-level fields include report kind/version/ID, producer/version, source revision and dirty state, core-input digest when present, tool versions or `unavailable`, artifact references and final status. Hash canonical JSON retaining array order and excluding timestamp and transient absolute paths from stable IDs. A missing executable records `unavailable`, never `failure` or success; empty stderr cannot erase the reason. Generator commands must use the same invocation record, including a failed command that produced no RTL. Do not embed a second authored core config in the report.

**Example/edge cases.** Two identical GHDL analyze retries have distinct invocation IDs through their index, while a temporary `--workdir=/tmp/a` versus `/tmp/b` yields the same normalized replay input. A generator that exits nonzero after writing partial RTL records that output as an artifact but publishes no usable config. A clean checkout and a dirty checkout have distinct source provenance. Missing `git` or tool version probes produce explicit `unavailable` values.

**Files/dependencies/tests/done.** Extend `core/api.py`, `core/output.py`, `core/config_generator.py`, runner adapters, schema and focused tests; depend on Phase 1 identity. Add a pinned tiny RTL fixture and replay its normalized command in a fresh checkout/workdir; compare candidate IDs, ordered argv and digest after masking only timestamp/duration. Validate success, failed, no-command, unavailable and generator-failure JSON against the schema. Finish only when generated reports pass schema validation and replay produces equivalent effective inputs on two paths. Keep backwards parsing of existing config schema `2.0`.

### 2B — Complete structured diagnostics

**Objective/state.** HDL adapters in `runners/verilator_runner.py` and `runners/ghdl_runner.py` classify missing modules/entities, includes/packages, macros, ordering, parameter/port mismatches, unsupported constructs, vendor dependencies, tool failures and unknowns; `test_diagnostics_adapters.py` provides fixture tests. Remaining requirement is end-to-end binding to every candidate/invocation, bounded source context, and actionable recovery without false certainty.

**Input/output and rules.** Parse each invocation's raw output into `DiagnosticRecord` with category, severity, raw message, normalized file/line/column when present, candidate and invocation IDs, context excerpt capped by `SOURCE_CONTEXT_MAX`, and recovery class. Preserve raw logs unchanged. Prefer explicit tool error codes and file/line evidence; use pattern fallback only when codes are absent. Unknown messages remain `unknown`; do not infer a missing module from a vendor module name alone. One diagnostic may be linked to one invocation; a cross-invocation conclusion names all supporting IDs in report metadata rather than inventing one. Never include source text from outside the pinned checkout.

**Example/edge cases.** `%Error-PINNOTFOUND` maps to `parameter_port_mismatch` with its port name; missing include maps to `missing_include`; a vendor-specific cell name without an explicit dependency error remains `unknown`. A malformed compiler line is still retained with raw text and no fake source position.

**Files/dependencies/tests/done.** Extend the two adapters and `core/api.py` only where required; 2A IDs are prerequisite. Test one real failed Verilator lint and one GHDL analyze/elaborate run, plus table fixtures for every category, malformed output and source-context boundary. Compare each result to its exact invocation and raw log. Done when all recognized failures have an actionable recovery class and no unmatched error line disappears; unknown is acceptable and explicit.

### 2C — Search limits, lifecycle and outcome semantics

**Objective/state.** Both HDL runners now enforce per-command timeout and process-group cleanup, including the exited-leader/inherited-pipe case (`test_subprocess_runner.py`); candidate count is partly bounded by `--max-candidates`. Total run deadline, output byte cap, memory/resource policy and detached-descendant handling are unresolved.

**Input/output and rules.** Add a single run deadline using monotonic time and pass each invocation `min(per_command_timeout, remaining_run_time)`. Keep `--max-candidates` as the maximum *attempted distinct configurations*, not merely exported files; reject zero/negative values at the CLI. Default remains three attempted candidates until an explicit profile changes it. Record `stop_reason` as `candidate_limit`, `run_timeout`, `command_timeout`, `output_limit`, `interrupted` or `none`; keep all completed attempts and the partial timed-out attempt. A timeout, unavailable tool, interruption or resource limit is inconclusive and cannot be promoted. A direct child and same-group descendants must be reaped/killed; a descendant that creates a new session is outside POSIX process-group control and must either be isolated in a stronger bounded execution facility or reported as a cleanup limitation. Never signal the coordinator's process group. Cap stdout/stderr bytes with an explicit truncation flag and retained prefix/tail policy, not an unbounded in-memory string.

**Example/edge cases.** A requested top consumes one attempt but must not suppress the independent first heuristic result; if only one attempt remains, report that the heuristic was not tried and why. A process exits while its child retains stdout: the runner times out at the configured deadline with partial output. A SIGINT is `interrupted`, not a normal compile failure.

**Files/dependencies/tests/done.** Modify `core/config_generator.py`, `core/api.py`, both runners and CLI argument validation; require 2A status fields. Add controlled subprocess fixtures for silent/partial output, exited leader, same-group child, detached child, output flood and budget exhausted between candidates. Run the full suite and a bounded real-tool case. Done when every invocation returns within its declared budget plus a documented cleanup allowance, the report explains the exact stopping limit, and no stopped run publishes a usable config.

### 2D — Repository execution isolation

**Objective/state.** Bender/FuseSoC/generator preparation paths in `core/config_generator.py` can execute repository-provided commands without a uniformly bounded, nonmutating workspace. This task owns isolation policy, not the HDL parsers or shared config resolver.

**Input/output and rules.** Stage a pinned source snapshot in a disposable worktree or copied directory; make the original checkout and canonical config index read-only to the command. Pass an explicit allowed output directory, environment allowlist, wall-time/output limits and network policy. Default is no network for repository scripts; a reviewed recipe may opt in with reason and pinned external inputs. Record command/argv, tool version, input revision/digest, emitted file digests, exit and isolation mode in the report. If isolation cannot be established, return `blocked` with no execution and no canonical config change. Reject symlink/path traversal from the output directory and never auto-apply unreviewed patches.

**Example/edge cases.** A malicious script writing `../config/core.json` cannot alter the authored config. A generator that writes a valid RTL file inside its output root can proceed to lint, while one that writes outside is blocked. Tool absence yields `unavailable`, not a network fallback.

**Files/dependencies/tests/done.** Add a bounded execution adapter used by Bender/FuseSoC/Chisel/Bluespec paths in `core/config_generator.py`; 2A and 2C are prerequisites. Use temporary fixture repositories with deliberate escape/write attempts, timeout and valid generation. Compare source and config hashes before/after. Done when all repository-owned executable paths pass through the adapter and a failed preparation leaves both checkout and published config unchanged.

### 2E — CLI result modes and compatibility

**Objective/state.** `cli.py` currently prints a `Result:` prefix and JSON, returns 0 on legacy `is_simulable`, and 1 for every other outcome. It has no stable machine-readable mode or distinct blocked/tool-failure exit. This task preserves old invocation behavior while adding a strict interface.

**Input/output and rules.** Add `--output-mode legacy|json|text` (default `legacy`). In `json`, stdout is exactly one UTF-8 JSON object with `status`, `validation_level`, `selected_candidate_id`, `canonical_config_path`, `report_path`, `stop_reason` and `diagnostic_count`; human progress and diagnostics go to stderr. `text` prints one stable summary line and paths, with diagnostics on stderr. JSON/text codes: 0 validated, 10 no validated candidate after completed search, 11 blocked/inconclusive (timeout, unavailable dependency, resource limit), 12 internal/tool launch failure; argparse retains code 2. Legacy retains prior 0/1 behavior and spelling. A user-supplied top failure with a successful heuristic fallback returns 0 and names the selected fallback. A failed run must not leave stale canonical output or index entry.

**Example/edge cases.** Missing Verilator produces `status=blocked`, exit 11, and report path; no top found after bounded scan produces `no_success`, exit 10; an unexpected Python exception produces `tool_failure`, exit 12 with bounded diagnostic, never a traceback on JSON stdout. Existing `-u/-p/-t` scripts still receive the old output mode.

**Files/dependencies/tests/done.** Change `cli.py`, the API result object and documentation; depend on 2A–2C stable outcomes. Use subprocess CLI tests to compare stdout/stderr/exit for all four statuses and legacy mode, plus a consumer fixture that reads the unchanged canonical config. Done when output validates against a small CLI-result schema, all statuses are distinct and compatibility tests pass.
