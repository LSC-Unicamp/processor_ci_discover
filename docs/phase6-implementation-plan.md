# Frozen Phase 6 implementation plan — standalone MCP assistance

Prepared once from the existing D6-A–E requirements and the approved Phase 6
decisions. Discover remains deterministic without an agent. The MCP client sees
only the selected core repository and Discover's own bounded reports and
artifacts. RV-Bench data is never a clue or runtime input. The optional stdio
server and CLI adapter live in Discover; a separate versioned repair-proposal
contract lives in `processor_ci_configuration_contracts`. Other ProcessorCI
tools may later implement their own thin adapters to that contract.

An agent proposal binds a pinned failed candidate and source/config digests to
one of patch, preparation recipe, tool requirement, parameter selection, or
no proposal. A proposal is not a successful validation. A new source patch
classified as interface, behavior, or unknown requires reviewer approval for
promotion. A validated build-only patch may publish a new candidate. By the
user-approved recipe exception, a source-backed preparation command may
publish a separate candidate after isolated generation and successful matching
HDL validation even if interface or behavior may differ; the report states the
limited validation level. Existing released configs are never overwritten.

## 6A — Shared protocol and Discover MCP interface (D6-A)

**Deliverable:** provider-neutral proposal/result schema in the shared
contracts package, structured Discover CLI operations, and a thin optional
FastMCP stdio adapter. MCP invokes the Discover CLI across a process boundary.
Bounded evidence references, stable IDs, input pins, and distinct read,
propose, validate, and result operations are fixed here before dependent work.

- [ ] **6A.1** Qwen and Nemotron OpenCode clients can use one proposal shape
  with no provider-specific Discover core code.
- [ ] **6A.2** Invalid, stale, oversized, or out-of-scope proposals fail before
  execution or publication.
- [ ] **6A.3** Removing all RV-Bench data from the client view does not prevent
  repository-backed proposals; ordinary Discover runs without MCP installed.

## 6B — Isolated patch workspace (D6-B)

**Deliverable:** apply an allowed unified diff to a disposable pinned source
copy, recording exact touched paths and before/after digests. Agent execution
mounts only the needed source and toolchain paths, not a readable whole host.

- [x] **6B.1** An allowed HDL patch changes only the disposable copy and leaves
  original source and canonical config bytes unchanged.
- [x] **6B.2** Binary, oversized, escaping, and out-of-scope patches fail closed.
- [x] **6B.3** A changed source revision or digest invalidates the proposal;
  failed application retains evidence but no usable patched candidate.

## 6C — Repository-backed preparation and advice (D6-A/B/C)

**Deliverable:** bounded inspection of scripts/manifests in the selected core
repository, structured argv/workdir/allowlisted-env recipe proposals, no-network
staged execution, verified generated artifacts, tool requirement proposals,
and reuse of Phase 8 typed parameter preflight.

- [ ] **6C.1** From a pinned VeeR repository alone, a client finds
  `configs/veer.config` and its README/Makefile usage, selects one core-specific
  recipe, and links generated RTL digests to a real HDL validation attempt.
- [x] **6C.2** A missing or mismatched tool version yields an evidenced
  requirement or blocked result without automatic installation or false success.
- [x] **6C.3** Unsupported parameter bindings stop before tools; supported
  choices reuse actual Phase 8 invocation and outcome evidence.

## 6D — Repeatable revalidation (D6-C)

**Deliverable:** link the repaired attempt to its immutable failed parent and
rerun the same applicable deterministic gate, with an explicit default budget
of one proposal and one validation. Preserve exact commands, invocation IDs,
bounded logs, artifacts, and validation level in a new report.

- [x] **6D.1** An include fix passes the parent gate with a changed source digest.
- [x] **6D.2** A wrong fix remains failed with raw diagnostic evidence.
- [x] **6D.3** Repeating identical pinned inputs yields matching stable IDs
  after documented volatile fields are removed.

## 6E — Risk and publication (D6-D)

**Deliverable:** classify build-only, interface, behavior, and unknown changes;
apply the approved candidate-publication boundary atomically. Candidate
publication never claims behavioral qualification or downstream approval.

- [x] **6E.1** A validated build-only patch may publish a separate candidate.
- [ ] **6E.2** A repository-backed generator recipe may publish an RTL-validated
  candidate under the explicit recipe exception, with uncertainty visible.
- [x] **6E.3** A reset or tie-off source patch cannot be promoted on lint alone;
  failed publication leaves no usable config.

## 6F — Interoperability and repair quality (D6-E)

**Deliverable:** one small pinned checkpoint through real OpenCode Qwen and
Nemotron MCP clients plus deterministic fake-agent fixtures. Record attempts,
no proposals, timeouts, accepted and false-positive repairs, regressions,
elapsed time, and model identity using existing run records.

- [ ] **6F.1** Both clients inspect, propose, and retrieve results through the
  same protocol and disposable client configurations.
- [x] **6F.2** A passing weak gate cannot hide failure of the required gate.
- [ ] **6F.3** Another client can repeat the pinned outcomes; unavailable tools
  remain explicitly blocked, not passed.

## Dependencies and validation policy

6A fixes the interface first. 6B and the pure 6C repository evidence adapter
may proceed independently once the schema is fixed. 6D depends on 6B/6C;
6E depends on 6D; 6F depends on the integrated path. Use separate worker
worktrees, nonoverlapping files, focused changed-path checks, and event-driven
review/integration. No broad corpus or unrelated tool refactoring is a Phase 6
acceptance gate. Wrapper broad work and Inspector stay outside this phase.
