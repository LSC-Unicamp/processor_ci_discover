# Discover project progress checklist

Snapshot: 2026-11-27, accepted implementation through `a869a8c`. Source of scope: [Roadmap](../Roadmap.md), [Phase 2 plan](phase2-implementation-plan.md), [later-phase plan](remaining-implementation-plan.md), and [coordination evidence](coordination-state.md). The latest broad Phase 2C checkpoint is 372 passing tests and 1 skipped; later focused checks are listed in coordination.

**How to read and maintain this:** `[x]` means the stated, narrow result was accepted at the cited commit. `[ ]` means its acceptance gate remains open, even if some code or tests exist. A checked sub-item never checks its parent phase automatically. After each accepted implementation/feature commit, the Discover supervisor updates the affected item, commit evidence, remaining gate and snapshot HEAD. Use focused feature validation under [testing policy v3](/home/gabcro/Code/Processor_CI/coordination/testing-policy-v3.md); update milestone status only after its full acceptance criteria pass. Do not check an item from worker self-report alone. Keep Inspector outside this work.

## Phase 1 — candidate preservation and compatible output (complete)

- [x] Retain requested, first heuristic and first validation-successful fallback as independently identified candidates, merging duplicate roles and exporting no more than three distinct candidate configs. `7cbc713` consolidation; Phase 1 roadmap gate.
- [x] Preserve failed and partial source sets, logs, attempt status and candidate history; keep failed candidates out of the usable-config index. `7cbc713`.
- [x] Keep canonical config schema `2.0`, legacy `march=rv32i` and `two_memory=false` defaults with their provisional meaning. `7cbc713`.
- [x] Remove Ollama-specific integration from the current core discovery flow and retain focused requested/fallback/no-success regressions. Phase 1 roadmap gate.

## Phase 2A — report, provenance and replay (complete)

### Accepted pieces

- [x] Version report schema v1 separately from canonical config `2.0`; record candidate/invocation IDs, ordered HDL invocations, exact argv, normalized replay argv, raw logs and explicit outcomes. `7cbc713`; see [Phase 2 readiness](phase2-readiness.md).
- [x] Preserve ordered Verilator/GHDL source snapshots and a pinned failed Verilator lint replay across two checkout roots. `1ca461f` and pinned replay fixture.
- [x] Record tool-version `unavailable` explicitly and retain valid stderr version text when stdout is whitespace. `a9e2f30`.
- [x] Record BSC generation and executed Verilator lint as distinct ordered evidence on success, failure and timeout, including null final exit on timeout; surface report-save errors. `09153b5`.
- [x] Record an attempted Verilator lint with `unavailable` outcome when BSC succeeded but the executable is missing. `2b911d2`.
- [x] Capture Chisel SBT/Mill producer attempts and carry ordered retries into saved reports before Verilator lint; save all-generation-failed reports with actual per-command exits and no invented top. `adf2a74`, `32e92a3`, `3f8f05f`.
- [x] Save Bluespec no-command failure reports and Chisel/Bluespec lint report adapters without publishing a usable config from failed generation. `6bdeb8b`, `43241e2` and associated coordination reviews.
- [x] Invalidate only the same core's stale canonical config/index entry after failed Chisel, Bluespec or generic HDL validation, preserving sibling entries. `377a1ef`, `18efc8a`, `d133074`.
- [x] Record repository-relative source-byte digests and explicit missing/escaping source markers in discovery reports. `5585383`.
- [x] Capture Bender preparation commands and attach ordered preparation evidence to generic HDL, Bluespec and Chisel reports without changing candidate invocation identity. `23c3c4b`, `b8bf09c`, `a5291b4`, `6d0b146`, `5a2e35c`.
- [x] Capture FuseSoC setup evidence and attach failed setup, independent candidate lint identity, and manifest digest to a schema-valid saved report. `bb61f73`, `c52e87d`.
- [x] Normalize FuseSoC setup replay inputs across two roots and execute one pinned setup replay, comparing ordered repository-relative source path, type and SHA-256. `699a137`, `9a38dd9`.
- [x] Record nonnegative monotonic elapsed time for attempted FuseSoC setup commands and exact SHA-256 for written `.fusesoc_flist`. `35ae4c7`, `16837a4`.

### Completion evidence for Phase 2A

- [x] Complete report identity and digest rules across success, failed, blocked and no-command output branches; keep transient paths and timestamps out of stable IDs. Controlled BSC replay `e93086c` matched report, candidate, invocation, source and RTL digests across two checkout roots; the integrated checkpoint passed 83 cases with one FuseSoC skip, and its prior real replay passed in `9a38dd9`.
- [x] Record bounded generator/preparation emitted artifacts and ordered source-to-output mappings, including partial failed-command outputs, with stable digest references. `b91ee49` adds report/schema mapping and manifest handoff; `e72f981` retains earlier Chisel/Bluespec retry artifacts before later attempts clear scratch and records FuseSoC EDAM only after validated second read. Integrated 53 focused producer/report checks passed; failed generation did not publish a usable config.
- [x] Compare executable replay and effective inputs across supported HDL and generator/preparation paths, retaining exact versus normalized argv. Real GHDL (`9c63397`), Bender (`4025829`/`b66196b`), Chisel (`f40dfe6`) and controlled BSC (`e93086c`) two-root fixtures compare saved commands and source/output digests; prior real FuseSoC setup replay passed in `9a38dd9`, and pinned failed Verilator replay remains accepted. FuseSoC skipped on this host.
- [x] Demonstrate clean versus dirty source revision provenance, missing tool/version behavior and schema-valid success, failed, blocked/no-command, unavailable and generator-failure reports across supported language paths. The bounded checkpoint passed 83 tests with one FuseSoC skip, including real controlled BSC and established provenance/report fixtures; prior real FuseSoC evidence is `9a38dd9`.
- [x] Complete preparation isolation prerequisites below before treating repository-owned build scripts as safely executable. Frozen Phase 2D closed in `c4de8cb`.
- [x] Run the Phase 2A feature checkpoint after assembling real replay paths: 83 passed, 1 skipped (FuseSoC absent locally) in 31.35 s; prior accepted real FuseSoC replay passed in `9a38dd9`. `e93086c` supplies controlled BSC replay and deterministic RTL.

## Phase 2B — structured diagnostics (complete)

- [x] Classify common Verilator/GHDL missing module, include/package, macro, order, parameter/port, unsupported/vendor and tool errors while preserving raw diagnostics. Existing adapter fixtures; `dfe44d0` boundary review.
- [x] Restrict diagnostic source excerpts to paths inside the pinned checkout, including traversal, absolute outside path and symlink escape cases. `dfe44d0`.
- [x] Bind failed GHDL analyze, retry and elaborate diagnostics to each producing invocation, retaining the full raw line and category/recovery parsing. `1b152a1`; focused worker evidence includes one real failed GHDL run.
- [x] Bind Verilator retry diagnostics, including zero-exit logs with error markers and unrecognized error details, to their finalized producing invocation IDs in saved reports. `c8d85fb`, `7ea8e19`; 70 focused candidate, adapter and integration tests passed on the corrected tree.
- [x] Bind recognized diagnostics to finalized candidate and invocation IDs with bounded source context, evidence-based severity/location and recovery class; retain unknown error lines. `93c73e5`, `01c96d6` and prior binding/context commits.
- [x] Validate real failed Verilator and GHDL saved reports against report schema v1 and audit malformed, summary and vendor-name false positives. `93c73e5`, `01c96d6`; focused adapter, source-boundary and integration command passed 85 tests after correction. This closes frozen Phase 2B.

## Phase 2C — lifecycle and resource bounds (complete)

- [x] Enforce per-command HDL timeout and process-group cleanup, including descendants retaining stdout after the leader exits. `7cbc713`.
- [x] Bound GHDL and Verilator streamed stdout to 1 MiB with prefix/tail evidence and report-schema `output_limit` plus streamed byte counts. `bf4ff1a`, `76c1a46` and coordination review.
- [x] Bound HDL validation calls, including Verilator dependency probes, by one monotonic run deadline; count attempted distinct tops, retain earlier successful candidates, and save schema-valid stop evidence without inventing unlaunched invocations or publishing an unvalidated config. `d7017fa`, `8b864fc`; 120 focused tests passed on the corrected integration tree, followed by 52 and 10 passing checks after final refinements.
- [x] Bound Bender and FuseSoC preparation, Chisel and Bluespec generation, and generated RTL lint by the remaining run budget; record actual timeouts and skipped no-launch commands, and prevent a stopped preparation from promoting an unvalidated generated config. `df07d52`, `5ce16b8`, `c1d3bcc`; 34 focused producer, generator and handoff tests passed after correction.
- [x] Bound HDL children by CPU and address-space limits; classify supported exhaustion evidence as inconclusive `resource_limit`, record child setup failure as `unavailable`, and report the process-group cleanup limitation for detached sessions on timeout/interruption. `d1e390f`, `87a227c`; four focused subprocess cases plus narrow correction regressions passed.
- [x] Complete the frozen Phase 2C lifecycle checkpoint: bounded real GHDL invocation, schema-valid stopped report with no usable config, focused runner/report checks, and full suite of 372 passed and 1 skipped on the corrected tree. `d1e390f`, `87a227c`; exact commands and limits are in coordination state. Detached-session termination remains explicitly unverified, as allowed by the original contract.

## Phase 2D — repository execution isolation (complete)

- [x] Build a Bubblewrap command prerequisite that confines harmless scratch writes and rejects checkout/config writes. `6633c75`; **builder only**, not wired into producers.
- [x] Clear inherited preparation environment and supply fixed `PATH`, `HOME`, `TMPDIR` and `XDG_CACHE_HOME` in the Bubblewrap command builder. `8772c59`; 4 focused tests passed, including inherited-variable rejection. This remains a builder prerequisite; no producer uses it yet.
- [x] Prove the Bubblewrap command builder denies a reachable host loopback port in one bounded sandbox check. `98dcafd`; this is a builder check, with no producer routed through it.
- [x] Prove a symlink from writable scratch to a host-writable outside sibling cannot write through the read-only host mount. `e914fb3`; one focused sandbox check, with no producer routed through the builder.
- [x] Add a bounded SHA-256 artifact reader anchored to scratch, rejecting absolute/traversal paths, symlink components, nonregular files and files over the caller's byte cap. `e9d30a3`; 8 focused tests passed. No producer uses it yet.
- [x] Add a five-second, output-discarding Bubblewrap runtime preflight that raises `IsolationUnavailable` when an executable backend exits nonzero; the live backend succeeds. `c983be1`; 9 focused tests passed. This preflight runs only `/bin/true`.
- [x] Add a bounded Bubblewrap runner for an actual inner command, with sandbox-start evidence, wall timeout, inclusive output cap and distinct tool-failure/blocked results. `58a63de`; 12 focused tests passed. FuseSoC and Bender now use it; generator routes remain open.
- [x] Route FuseSoC `run --setup --no-export` through the bounded runner with 120-second wall and 1 MiB output limits, schema-valid blocked/timeout/output-limit/tool-failure evidence, and stable inner argv replay identity. `49cef72`; 8 focused tests and one pinned real replay passed. Later FuseSoC artifact and file-list guards are recorded below; Chisel and Bluespec remain open.
- [x] Validate the single FuseSoC EDAM in scratch after sandbox exit with the bounded digest helper, a no-symlink bounded second read and content match; reject missing, ambiguous, symlinked, changed or oversized EDAM before parsing or file-list publication. `47c8eba`; 7 focused tests and one pinned real replay passed. Source artifacts and host-side `.fusesoc_flist` publication remain open.
- [x] Validate each FuseSoC EDAM HDL source against the repository with a 16 MiB regular-file, no-symlink digest boundary before writing `.fusesoc_flist`; reject scratch-only generated and outside paths with failed preparation evidence. `613feed`; 8 focused tests and one pinned real replay passed. Publishing generated sources and isolating the host-side file-list write remain open.
- [x] Reject unsafe `.fusesoc_flist` targets, atomically publish the bounded file list, and consume it only with the successful current preparation digest. `2872f31`; worker reported 13 focused passes and one environment skip; supervisor's pinned FuseSoC 2.4.6 replay passed. Generated-source support and remaining producers remain open.
- [x] Route Bender checkout and script/file-list commands through the bounded no-network adapter from a disposable source copy; retain ordered inner argv, deadline and output-limit evidence, reject unsafe source references, and atomically publish a validated file list without writing through existing links. `5133cba`, `15d9fc6`; 15 focused Bender/adapter/handoff tests and a real Bender sandbox case passed. External dependency fetching remains unavailable under the no-network policy and fails without usable config publication.
- [x] Block cloned repository config hooks before host execution, and set finite CPU/address-space limits in the shared Bubblewrap preparation child. `5f46162`; 23 focused worker tests passed, and supervisor confirmed inherited limits inside a real sandbox plus an unchanged real Bender path. The blocked clone hook does not yet create report-level evidence or execute safely in scratch.
- [x] Stage Bluespec sources before BSC, execute ordered retries through the bounded Bubblewrap adapter, validate one generated RTL artifact after exit, and atomically publish it only after successful validation. `2e8276f`, `a439e1a`; 26 focused Bluespec/report/deadline tests passed, including preserved stale-core invalidation and a blocked-isolation report. A bounded real sandbox probe produced RTL that passed Verilator lint while its attempted outside source write was denied and the saved report validated against schema v1.
Report model/schema support for optional preparation `isolation_mode` and the `blocked` outcome was accepted in `13b3787`; conversion and clone-hook evidence are accepted below.
- [x] Validate Chisel generated RTL after producer exit with a bounded, no-symlink digest and second read before atomic publication; preserve prior configs on blocked or incomplete preparation. `855d83d`.
- [x] Stage Chisel source/build files and route SBT/Mill retries through the bounded no-network adapter with a validated nested working directory, ordered invocation and artifact evidence. `855d83d`.
- [x] Record Bender/FuseSoC/Bluespec/Chisel isolation modes and artifact digests where emitted; save a schema-valid `blocked` clone-hook report without running the hook or changing the published config. `855d83d`; producer tool versions are explicit `unavailable` when no safely captured version exists in `2ab1a29`.
- [x] Complete assembled safe RTL and malicious outside-write checks: a staged Chisel callback produced RTL that passed real Verilator lint while an outside write was denied; source and central-config bytes remained unchanged, including with a not-yet-created output directory. `855d83d`, `2ab1a29`; 70 focused Chisel/preparation/Bender/FuseSoC/Bluespec/provenance checks passed on the integrated tree. The controlled Chisel fixture used a shell producer through the real adapter, not a full SBT/Mill project.

## Phase 2E — stable CLI and migration (complete)

- [x] Hand the exact saved report path and JSON data to the CLI through runtime-only `RunContext` fields at all seven report-save sites; clear stale handoff on failure while preserving existing save-error handling. `c2785ae`, `0486ac9`; 64 focused context, producer/report and blocked-hook checks passed after correction.
- [x] Add documented `legacy|json|text` modes, exact result fields, selected candidate/report/config paths and exits 0/10/11/12 while keeping argparse 2 and legacy 0/1. `873e118`, `a869a8c`.
- [x] Emit exactly one schema-valid JSON object on stdout for every machine status, including tool failure; route progress and bounded diagnostics to stderr. The assembled subprocess checkpoint covered real validated fallback, no success, unavailable-tool blocked, and injected tool failure. `a869a8c`.
- [x] Preserve legacy `Result:` output and 0/1 exits, check a schema-2.0 canonical config consumer, and verify failed reruns remove stale canonical/index entries. The focused CLI/context checkpoint passed 12 tests in 6.32 s; the unchanged report and config schemas remain separate. `a869a8c`.

## Phase 3 — deterministic discovery (functional subphases frozen)

The [Phase 3 plan](phase3-implementation-plan.md) groups the unchanged eight D3-A–H requirements into five independently closable functional milestones. Each subphase has bounded implementation assignments, dependencies and concise acceptance; the D3 mapping preserves the original requirement denominator.

- [x] **3A — Ranked top evidence and classification** (`D3-A/B`): portable deterministic score, reason, identity and role records in `5b0307b`/`98a4465`; structural CPU/SoC/testbench/FPGA/peripheral/unknown evidence and confidence in `8f8a88b`. The pinned `Archer`/`cpu_tb`/SoC fixture moves the correct CPU from baseline top-2 to top-1 without removing the testbench fallback; 21 focused ranking, report and role tests pass, including VHDL entity evidence and schema-valid real reports.
- [x] **3B — Manifest proposals and ordered source closure** (`D3-E/D`): static Bender/CAPI 2 proposals `ebc0587`, pure planner `55764ab`, explicit-target handoff `e9fc318`, pre-extraction ordering/fatal evidence `ba494ce`, Verilator authored argv/retry `d9ba95d`/`dc431c1`, and GHDL first-analyze package closure/authored target order `506ac65`/`be1f690` are accepted. The original focused feature checkpoint passed 32 cases with one explicit real FuseSoC skip; its static CAPI 2 target list was compared to the declared filesets. Missing/cyclic dependencies stop before usable config, and exact SV/VHDL ordered invocations remain inspectable.
- [x] **3C — Candidate build-context identity and define policy** (`D3-C/F`): explicit ambiguous names and invalid files fail structurally (`df1befc`/`89bb1b2`); distinct SV and VHDL same-name declarations run against their own files with separate IDs (`039627c`/`e453a8c`). Opt-in neutral selected values reach the selected top's Verilator/GHDL command and identity (`a6027eb`/`0d89cd5`); unsupported private recipe values produce distinct schema-valid blocked candidates without execution or config publication (`21b970e`). Legacy Verilator argv matches the pinned pre-3C revision, with provisional global/core-name switches labeled; opt-in strict mode omits those switches and uses only explicit or verified manifest defines, preserving failed-lint evidence (`0c7ba5c`/`dd90d33`). The final focused 3C/CLI/benchmark checkpoint passed 33 cases. The neutral package remains an explicit opt-in dependency; its absence returns a clear unavailable result.
- [x] **3D — Inspection-only candidate listing** (`D3-G`): opt-in versioned `candidates` JSON/text CLI `15e71af` corrected in `245e6a5` emits accepted 3A ranked declaration records with distinct duplicate IDs, requested unknowns, empty unattempted inputs and parseable/schema-valid stdout. A focused checkpoint passed seven assembled and legacy CLI cases with HDL tools absent, no repo/output mutation and diagnostics on stderr; child resources were released.
- [x] **3E — Pinned top-selection benchmark** (`D3-H`): six source-digested scenarios, exact Verilator/GHDL pins, archived `67441a2` baseline and report-ID/order comparator are accepted in `92a4dc0`. Reviewed duplicate pair ID/outcome pins in `039627c` and independent missing-include fallback in `008a496` restore the original six-case behavior; the focused Phase 3E/3C/3B checkpoint passed 33 cases. Baseline top-1/top-2/correct-top rates remain 4/5/5 and current rates 5/6/6, with failed CpuCore retained before validated Archer.

All five frozen subphases and the original D3-A–H acceptance are complete. Phase 3 is closed; Phase 4 is prepared and frozen in `a540710`.

## Phase 4 — unified language and generator behavior (functional subphases frozen)

The [Phase 4 plan](phase4-implementation-plan.md) preserves the six original D4-A–F requirements in four independently closable milestones. The original denominator and Phase 4 exit criterion remain unchanged.

- [x] **4A — Comparable HDL attempt evidence** (`D4-A`): reviewed frontend report normalization `d12f6f3` and invocation-only validation-level correction `36dda63` preserve comparable schema-valid Verilator lint and GHDL analyze/elaborate candidates, distinct ordered commands, raw unknown diagnostics and inconclusive unavailable results. The focused two-frontend/negative-schema checkpoint passed five cases; neither lint nor elaboration is labeled simulation.
- [x] **4B — VHDL library and generic bindings** (`D4-B`): opt-in read-only neutral source resolution now applies ordered per-file VHDL libraries and selected typed generics with exact invocation and candidate identity evidence (`186c578`/`3001c47`). The default `work` argv is pinned to pre-4B `e219bff`; real package/top, exceptional library, changed binding ID, invalid override and generic mismatch behavior passed five focused checkpoint cases, with no usable config on failure (`5b9a2b9`). Missing neutral runtime is reported as unavailable without publication.
- [x] **4C — Generated candidates and artifact lineage** (`D4-C/D`): reviewed isolated Chisel/Bluespec preparation yields ordinary HDL-gated candidates and separate authored/generated source lists with stable digest/command edges; failed preparation publishes no usable config. Reviewed wiring `fe8c73f` and High correction `1c02578` verify two ordered Chisel RTL files, Bluespec success/failure, real downstream lint, partial artifact evidence and preserved stale-output behavior.
- [x] **4D — Target-scoped language selection** (`D4-E/F`): independent SV/VHDL target closures, explicit target choice and exact `unsupported_mixed_language` evidence without language dropping or config publication. Reviewed generator route `2e8f0a8` and inferred dependency correction `4c6a737` pass the focused target/frontend checkpoint; 4D is closed.

All four frozen Phase 4 subphases and original D4-A–F acceptance are complete. Phase 4 is closed; Phase 5 is prepared and frozen in `6681bf8`.

## Phase 5 — consumer compatibility and publication (functional subphases frozen)

The [Phase 5 plan](phase5-implementation-plan.md) maps the six original D5-A–F requirements one-to-one to six independently closable subphases. Flat config schema `2.0` remains the default; major migration is opt-in only after reviewed all-202 semantic effective-input comparison.

- [ ] **5A — Consumer effective-input comparison** (`D5-A`): read-only semantic ordered-source/top/flag/parameter/default/null comparison with Wrapper, Inspector, NTV, Perf and RV-Bench over the pinned 202 configs; every difference has a reviewed disposition before publication. Bounded neutral/legacy comparison `8deb680` and consumer snapshots `711fd88`/`778710b` accepted; one pinned all-202 probe found 200 equal bounded projections and two reviewed Wrapper-specific library-object blockers, while independent final consumer job/argv dispositions remain.
- [ ] **5B — Default and claim provenance** (`D5-B`): report-only value/origin/status/evidence for compatibility defaults and explicit claims, preserving omitted/null states and never declaring Discover ISA or topology validation. Pure adapter accepted in `3d5522d` with correction `a96dc76`; additive report wiring remains.
- [ ] **5C — Versioned API/CLI and migration** (`D5-C`): preserve legacy CLI/result/config behavior, reject unknown required major versions clearly and make any post-comparison migration opt-in.
- [x] **5D — Deterministic validated selection** (`D5-D`): requested-then-stable-ranked validated candidate policy, merged duplicate roles, honest timeout/unavailable ordering and stale-output cleanup. Accepted `6b358a9`; assembled reversal/fallback, timeout and stale-output focused checks passed.
- [ ] **5E — Pinned RV-Bench regression and scale** (`D5-E`): immutable representative cases, local-only per-core comparison, explicit missing-tool/repo skips and median/p95 timing at the established checkpoint.
- [ ] **5F — Immutable Wrapper handoff** (`D5-F`): selected candidate/source/top/parameter reference and explicit unknown/conflicting/null facts, with `two_memory=false` labeled a bootstrap assumption and no topology verdict.

## Cross-tool audit deliverables (open; DIS-01–04)

- [ ] `DIS-01`: publish ordered RTL source roles separately from authored `source_files`, exact stage deltas and VHDL-only library proposals after CFG-01/02 effective-job comparison.
- [ ] `DIS-02`: extract/review typed parameter declarations, catalog bindings, selected build values and preparation recipes without executing unreviewed commands.
- [ ] `DIS-03`: report provisional top/ISA/clock clues with evidence and uncertainty; never promote `rv32i` or topology defaults to validated facts.
- [ ] `DIS-04`: publish one reviewed operational core/preset JSON with identity, metadata, selected values and separate generated report references only after neutral contract and consumer comparison gates.

## Deferred scope

- [ ] Phase 6 `D6-A–E`: agent-neutral repair protocol, isolated patch workspace, repeatable revalidation, safeguards and measured repair quality.
- [ ] Phase 7 `D7-A–D`: multiple CPU implementations, bounded parameter/target sweeps, optional Wrapper-facing port clues and a digest-safe build cache. Optional P3 scope; no current completion claim.
