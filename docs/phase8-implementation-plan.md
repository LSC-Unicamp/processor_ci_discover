# Frozen Phase 8 implementation plan — automatic parameter value search

Prepared once after the accepted Phase 7 closure. Phase 8 is an opt-in
follow-on; Phase 7 remains closed, Phase 6 remains deferred, broad Wrapper
work remains suspended, and Inspector is outside this work. The fixed audit
denominator is the 179 named catalog parameter rows in the Phase 7 ledger.
Source-only declarations discovered in a repository are reported separately
and do not change that denominator.

## Contract and completion boundary

A domain is a typed, evidenced set or interval of *candidate* values. It is
not a claim that every value is legal. A compiled choice is valid only for
its complete selected-value vector, source revision, effective tool inputs,
and selected top. The validation gate is successful generation, where used,
and the existing HDL frontend job (Verilator lint or GHDL analyze and
elaborate). Behavioral simulation, ISA correctness, synthesis quality and
performance are not established by this phase.

Each domain record carries the parameter name/family, type, source location
and digest, source or reviewed-preset seed, candidate values or bounded range,
domain provenance (`declared`, `catalog_correlated`, or `trial_window`),
binding kind/target, and a status with reason. Each attempted vector records
its identity, exact selected values and stage options, tool/report references,
and one of `validated`, `rejected`, `blocked`, or `untried`. The 179-row ledger
uses a fixed per-row disposition: `searchable`, `unsupported`, or `unknown`,
with evidence. Unsupported is reserved for a demonstrated internal or
source-edit-only setting without a reviewed selectable tool input. Discovery
of a source default or catalog value alone never publishes a selection.

The existing neutral core-config/v1.1 output remains the default. A new
versioned `search` shape under `--variant-request FILE` takes `family`,
`catalog`, `top_module`, nonempty ordered `parameter_names`, and optional
`top_file`, `dependency_target`, and typed `seed` with its source or reviewed
preset evidence reference. An automatic search requires explicit positive
`--max-variants N`, positive `--run-timeout SECONDS`, and `--output-mode json`.
The attempt cap counts unique tool jobs. Preflight rejections and budgeted-out
choices are reported separately. The existing per-variant publication path
and result statuses are reused; successful choices get separate identities,
reports and neutral configs. Stage defines contribute to variant identity and
`tool_options.simulation.defines`, not to an invented HDL parameter binding.
Their Discover-internal domain binding is a non-null mapping with
`kind=stage_define`, `stage=simulation` and an exact macro target; this does
not add a kind to neutral `project_selected_values` or place a macro in
`design.selected_values`.
No arbitrary source patching is authorized.

## Functional subphases and fixed checks

### 8A — Domain and evidence interface

High owns the common record shape, report extension, 179-row disposition
format and safe boundaries. No worker changes shared report or CLI structures
until this interface is committed.

- **8A.1** Domain, binding and attempt records distinguish declared domain,
  trial candidates and tested-valid vectors with exact evidence references.
- **8A.2** The 179-row denominator and source-only declaration treatment are
  fixed; no unreviewed default becomes `design.selected_values`.
- **8A.3** Report schema accepts the optional evidence without changing
  existing report IDs or ordinary neutral output.

### 8B — Source-backed domain extraction

Independent Qwen assignments own SV/Verilog, VHDL, catalog/preset and
generator metadata adapters in separate files. They return pure proposals;
they do not invoke tools or publish configs. Shared data types come from 8A.

- **8B.1** Bool and authored finite enum candidates preserve type and order.
- **8B.2** Documented integer min/max/step are retained; a large range is
  sampled deterministically within the requested cap. Unknown ranges offer
  only a labeled window around a source-backed seed, starting with seed and
  adjacent values, never a claimed complete legal domain.
- **8B.3** Source/catalog conflicts, unsupported expressions and missing
  evidence remain unknown. Focused selected-source SV, VHDL and generator
  fixtures establish extraction behavior.

### 8C — Binding resolution for the 48 unbound rows

Qwen workers classify nonoverlapping core families; Sol Medium implements
reviewed complex bindings, especially generator recipes. HDL top parameters
and VHDL generics use existing neutral projections. Stage macros use the
accepted simulation define contract. An internal constant or source-edit-only
choice receives an evidenced unsupported disposition.

- **8C.1** Every previously unbound row has a reviewed binding or an explicit
  unsupported/unknown reason; the fixed total remains 179.
- **8C.2** Selectable bindings reach the actual compiler or generator input
  and appear in saved invocation evidence; unsupported bindings stop before
  a tool call.
- **8C.3** A focused real HDL selection and a reviewed generator selection
  pass without changing unrelated source files.

### 8D — Seed and constraint preflight

Sol Medium owns seed derivation and combination validation against the
accepted neutral type/binding rules. Source-declared defaults, reviewed
presets and explicit typed requests may seed a run; a catalog-only default
cannot. Only authored or directly evidenced combination restrictions are
enforced. A failed compilation is evidence about its exact vector, not a
universal constraint.

- **8D.1** Missing, ambiguous or conflicting seeds return a clear blocked
  result without invoking a tool.
- **8D.2** Wrong type, out-of-range, unsupported binding and documented
  incompatible combinations fail preflight.
- **8D.3** A valid source-backed seed is executed and retains its provenance.

### 8E — Bounded coordinate-neighborhood planner

Sol Medium owns a pure deterministic scheduler. It explores one coordinate
from a successful seed at a time, round-robins requested parameters,
deduplicates complete vectors, and may continue from another successful
vector. It collects passing choices; it does not claim to optimize runtime or
performance. No Cartesian expansion is implicit.

- **8E.1** The explicit cap bounds unique tool jobs and leaves remaining
  candidates visibly untried in deterministic order.
- **8E.2** The same full vector is never rerun unnecessarily; a changed
  source, selection, define, command or tool version cannot reuse old evidence.
- **8E.3** A rejected or stopped neighbor cannot replace a successful seed or
  publish a config.

### 8F — Runner, reports and opt-in publication

Sol Medium wires the reviewed planner through the existing variant executor.
High serially integrates the CLI, report/schema and publisher changes. The
existing digest-safe cache may be used only when its current gate accepts the
exact job; no cache hit is presented as a new tool invocation.

- **8F.1** Each passing vector has a unique identity, saved effective-job
  evidence and separate neutral config; rejected/blocked/untried vectors have
  honest statuses and no usable config.
- **8F.2** The old CLI and ordinary single-core output remain compatible.
- **8F.3** One assembled checkpoint uses a pinned real SV core, a VHDL core
  and a generator-backed core, with one conflict and one budget stop. No
  179-job campaign or full RV-Bench corpus is required.

## Dependencies, dispatch and closure

Commit 8A before dispatching dependent work. Then start four to six Qwen
OpenCode pure-module tasks where ownership does not overlap, plus one or two
Sol Medium tasks for binding and planner engineering. Verify exact
`ic-qwen/qwen3.6-35b-a3b-nvfp4`, 131072 context and highest supported
thinking at each Qwen dispatch; use explicit `gpt-6-sol` Medium for complex
implementation and Sol High for contract and review. Work in separate clean
ORCA worktrees. Integrate each completion on its event and release settled
worker resources. Give a straightforward Qwen failure one focused correction,
then move it to Sol Medium. Keep tests focused and run the assembled checkpoint
once against the final integrated state.

Close each fixed subphase after its checks, review and commit. Close Phase 8
when 8A–8F and the 179-row dispositions are accepted, even if demonstrated
internal/source-edit-only parameters remain unsupported. New nonblocking
findings go to the future backlog, not to this checklist.
