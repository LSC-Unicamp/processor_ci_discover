# Frozen Phase 7 functional implementation plan

Prepared once from the accepted Phase 7 field inventory at `36b997c` and the
user's 2026-12-03 decisions. This replaces the optional four-item Phase 7
description with eight independently closable functional subphases without
changing neutral `core-config/v1`. The original D7-A–D map to 7A, 7D, 7G and
7H respectively; 7B, 7C, 7E and 7F cover the newly authorized missing
Discover-owned fields. Phase 6 stays deferred, broad Wrapper work stays
suspended, and Inspector is untouched.

## Fixed scope and public boundaries

The fixed audit denominator is 247 Discover-owned mapping rows: 179 named
parameter declarations and 68 other rows. The 34 normalized top-level legacy
fields have a per-run disposition. Nested and duplicate rows map to their
normalized field; the static Phase 7 ledger must account for all 247 rows.
Coverage means an evidenced disposition, not a fabricated neutral value. Use
`emitted`, `observed_report`, `proposed`, `explicit_required`, `unsupported`,
`unknown`, or `not_applicable`. Preserve omission, explicit null and empty
values. Catalog defaults never become `design.selected_values` without an
authored preset or explicit typed request. Ordinary runs collect evidence
automatically and retain one canonical `<core>.json`; multi-variant publication
and sweeps are opt-in and bounded.

Add optional `field_evidence` records to report schema v1. Each record has
`legacy_path`, `status`, optional `neutral_path` or value pointer,
`evidence_refs`, and a reason for non-emission. Add an optional
`canonical_config_artifact` path and SHA-256 to successful reports after the
canonical file is saved; failure reports use null. Keep the existing report-ID
algorithm. Exact frontend argv, unresolved legacy fields and policy choices
remain report evidence. Neutral v1 is unchanged; `source_sets.files` remains
the exact validated ordered list unless a separate stage has its own reviewed
effective-job evidence. Proposed bus clues never become neutral `integration`
bindings from Discover.

Add an opt-in `--variant-request FILE --max-variants N --output-mode json` path.
The versioned JSON request has an ordered `variants` array; each entry may
specify dependency target, top module, top file, family, catalog, preset ID and
typed selected values. A nonempty selected-value map requires family and
catalog. Default maximum is one; a larger positive cap must be explicit.
Invalid choices fail before tool execution, and truncated entries remain
untried in the batch report. Validated files go to
`<config-path>/variants/<repository-key>/<variant-id>.json`; ordinary output
stays `<config-path>/<core>.json`. Repository key includes normalized source
identity. Variant ID hashes target, top, top file, preset and typed selections;
revision is provenance rather than logical identity. Distinct selections may
not overwrite one another. Variant JSON results list each status, config path,
report path and candidate ID. Overall exit: 0 when all validate, 14 for mixed
validated/failed, and existing no-success, blocked and tool-failure codes
when none validate. Keep existing CLI modes unchanged outside variant mode.

## Functional subphases and finite checks

### 7A — Multiple CPU identities and publication (D7-A)

**Assignments.** Sol Medium owns stable variant identity, independent
candidate groups, request/result validation and atomic per-variant publisher.
No concurrent worker edits shared identity, CLI or publisher code.

- **7A.1** Two CPUs in one pinned repository yield distinct candidate IDs,
  config keys and files.
- **7A.2** Duplicate top names are disambiguated by target, file or typed
  selection; unresolved ambiguity publishes no default.
- **7A.3** One failed variant leaves another valid variant unchanged.
- **7A.4** Old single-core CLI/output remains compatible. A focused two-core
  fixture and old CLI smoke close 7A.

### 7B — Target and stage source discovery

**Assignments.** Separate Qwen workers own pure Bender and FuseSoC target
extraction and stage/source proposal helpers. Sol Medium integrates reviewed
helpers with the existing source planner and neutral writer after the common
interface is settled. Keep their production files nonoverlapping.

- **7B.1** Selected `source_sets.files` exactly matches the ordered validated
  closure; normal/synthesis stages require their own job evidence.
- **7B.2** Authored sources, generated RTL and stage include/exclude or reviewed
  ordered overrides retain distinct order and provenance.
- **7B.3** Include directories, language selection and VHDL per-file libraries
  match the selected effective job.
- **7B.4** Dynamic unsupported targets or missing paths produce an explicit
  disposition, no usable config. Use ibex and one VHDL or manifest fixture.

### 7C — Generator recipes and environments

**Assignments.** Separate Qwen workers extract SBT/Mill and BSC/core-script
recipe metadata into proposals. Sol Medium wires reviewed choices through the
accepted bounded preparation and generated-lineage adapters. Scanning never
executes an unreviewed script.

- **7C.1** Report distinguishes selected tool, target, preset, authored
  inputs, declared recipe, actual argv and tool/JDK environment.
- **7C.2** Generated outputs have source-to-output digests; failed, absent or
  escaping generation does not publish a usable config.
- **7C.3** One pinned generator run plus one blocked/unavailable recipe proves
  the assembled path.
- **7C.4** Unresolved legacy `build_tool` and `scala_version` remain adapter or
  report dispositions without invented neutral fields.

### 7D — Parameter declarations, presets and bounded sweeps (D7-B)

**Assignments.** Qwen workers own separate Verilog/SystemVerilog, VHDL and
catalog/generator declaration extractors. Sol Medium owns typed combination
generation, deduplication and bounded execution scheduling.

- **7D.1** Static ledger accounts for all 179 declarations, including 48
  unbound and four unknown VexRiscv defaults, without claiming all executed.
- **7D.2** Source/catalog defaults are proposals; only authored preset or
  explicit typed choices enter `design.selected_values`.
- **7D.3** A sweep attempts at most the requested positive cap in declared
  order and reports untried combinations; no implicit Cartesian expansion.
- **7D.4** Invalid type, unsupported binding or conflict fails before a tool
  call. Focused real Verilog, VHDL and generator selections close the row.

### 7E — Effective compilation inputs

**Assignments.** Qwen workers extract manifest defines, include paths,
language standards and VHDL library declarations in separate modules. Sol
Medium integrates exact selected-job comparisons after 7B/7C interfaces.

- **7E.1** Report separates authored switches, tool defaults and Discover
  controls and links each to actual invocation argv.
- **7E.2** Ordered includes, defines, source order and VHDL libraries match
  representative executed jobs.
- **7E.3** Contradictory or unavailable inputs remain unknown/unsupported.
- **7E.4** Arbitrary flags, `search_paths` and consumer-specific VHDL order
  are not silently inserted into neutral v1.

### 7F — Metadata, provenance and remaining-field disposition

**Assignments.** Qwen extracts source-linked description, license, notes and
provisional ISA declarations. Sol Medium integrates clean source revision,
canonical digest linkage and the fixed field ledger. Metadata is a proposal
until reviewed or explicitly supplied.

- **7F.1** All 247 audit rows have exactly one documented disposition.
- **7F.2** Metadata proposals retain exact text and location; automatic
  publication of unreviewed text is forbidden.
- **7F.3** ISA may be declared, unknown or conflicting; lint never establishes
  validated ISA or memory topology.
- **7F.4** Clean successful runs link source revision, report and canonical
  bytes; dirty/unavailable provenance cannot authorize cache reuse.
- **7F.5** Discovery outcomes, timeouts, patches, submodule exclusions and
  unresolved legacy fields are report evidence or explicit policy input.

### 7G — Optional interface clues (D7-C)

**Assignments.** Independent Qwen workers extract SV/Verilog and VHDL port
facts; a later small integration attaches reviewed clues to the existing
report handoff. Wrapper remains read-only.

- **7G.1** Observed port name, direction, width, source location, revision and
  ambiguity are available in report evidence.
- **7G.2** A suggestive signal name is not promoted to a proven bus protocol,
  connection or memory topology.
- **7G.3** Missing or conflicting declarations remain unknown.
- **7G.4** A read-only Wrapper-facing fixture consumes the clue reference;
  Discover writes no operational `integration` binding.

### 7H — Digest-safe cache and phase checkpoint (D7-D)

**Assignments.** Sol Medium owns cache identity, atomic storage and runner
integration after effective source/command/selection inputs stabilize.

- **7H.1** Cache identity includes source/input digests, ordered files/argv,
  selections, tool/container versions and environment policy.
- **7H.2** Changed order, define, selection or tool misses; dirty or unknown
  inputs bypass reuse.
- **7H.3** Corrupt artifacts are rejected and rebuilt; hits record cache
  evidence without a fabricated tool invocation.
- **7H.4** A hit cannot skip a newly required validation gate or publish stale
  output.
- **7H.5** One assembled representative checkpoint covers report/schema
  linkage, two variants, a bounded sweep, a generator, interface clues and
  cache behavior. No full-corpus execution is required.

**7H partial implementation note (2026-12-03).** The opt-in
`generate_processor_config(..., phase7_cache=policy)` path caches the successful
generated Verilog lint gate for a single selected job. The policy supplies a
cache directory, clean Git source root/revision, ordered generated file and
authored input digest pairs, typed selections, exact Verilator version,
Discover/frontend version, container identity, environment policy, and
supported effective-input/lineage statuses. The runner verifies current Git
state and Verilator version, checks file bytes, and allows only explicit
`-D` flags without include directories or source `` `include`` directives.
Malformed or incomplete evidence bypasses reuse. The gate version is
`generated-verilator-lint-v1` and participates in the key. A verified hit
adds report `cache_evidence` and no Verilator invocation; corrupt entries are
rebuilt. Selected bytes are checked again before generated configuration
publication. This path does not cache ordinary Verilog or GHDL discovery,
and 7H.5 remains open because the current selected generator contract does
not provide a single assembled run spanning two variants, a bounded sweep,
interface clues, and cache behavior.

## Dispatch, dependency and completion policy

Freeze the report evidence shape and variant identity rules before dependent
wiring. Pure extractors for 7B/7C/7D/7F/7G may start in separate worktrees
alongside Sol Medium 7A identity. Integrate each completion on its ORCA event;
serialize edits to `config_generator.py`, CLI, publisher and report schema.
7B/7C/7D wiring follows reviewed pure interfaces. 7E follows selected-job
interfaces. 7H follows stable effective input/lineage identities. Each row
closes independently after its checks, proportionate validation, review and
commits; later improvements do not reopen it without a demonstrated defect.

Use four to six independent Qwen workers initially when scopes permit, with
exact `ic-qwen/qwen3.6-35b-a3b-nvfp4`, 131072 context and highest supported
thinking verified at launch. Use explicit `gpt-6-sol` Medium for foundational
algorithms, integration and cache lifecycle; retained Sol High supervises and
owns cross-tool contracts. Escalate after one focused Qwen correction fails.
Workers run focused tests; each subphase gets one assembled feature checkpoint.
The full 247-row audit is static, not a 247-case execution campaign. No broad
suite or RV-Bench corpus run is required at ordinary increments.
