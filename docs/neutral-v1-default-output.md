# Discover canonical core output: neutral v1

Successful ordinary discovery now writes `core-config/v1` (`schema_version: "1.1.0"`)
to `<config-path>/<core-name>.json`. The CLI result still names that path. The
candidate snapshots and discovery report retain flat 2.0 evidence, including
the exact validation inputs and compatibility defaults; they are not the
canonical core document. No existing Wrapper, Inspector, NTV, Perf or RV-Bench
consumer is switched by this output change.

The canonical writer uses a pinned copy of the approved neutral schema at
`schemas/core-config-v1.1.json`. It validates before an atomic replacement.
The base RTL list contains only the successful candidate's effective
`sim_files`: the ordered list this run actually validated. A broader flat
`files` list remains in the report and is not promoted into a second source
stage without independent evidence. Separately reviewed multi-stage
publications, such as the pinned ibex artifact, may retain a wider authored
base and an explicit simulation selection. Source-list claims never silently
reorder or deduplicate paths.

The matrix below maps all 34 top-level legacy keys assigned to Discover in the
configuration audit. Nested array/member rows are represented by their parent;
the original row-level crosswalk remains in
`RV-Bench/docs/audits/configuration-consolidation/parameter-mapping.csv`.
"Conditional" means a successful run must actually provide the input;
"report only" means the neutral core intentionally omits an outcome or
unreviewed execution claim.

| Legacy field | Neutral v1 location | Current default-output status |
| --- | --- | --- |
| `build_tool` | None; legacy adapter only | Not emitted |
| `defines` | `tool_options.simulation.defines` | Emitted only when selected frontend argv confirms the macros; ASIC/FPGA ownership stays with Performance |
| `description` | `description` | Not inferred or emitted |
| `discovery.*` | Separate discovery report | Report only |
| `extra_flags` | `tool_options.<stage>.flags.<frontend>` | Selected validated flags emitted by stage/tool; exact argv remains in report |
| `files` | No separate default core field | Broader flat list stays in report; not promoted as validated |
| `folder` | `folder` | Emitted from request/repository identity |
| `hdl_type` | Inspector-owned classification | No separate Discover core field |
| `include_dirs` | `source_sets.include_dirs` | Emitted from selected closure |
| `inspector_vhdl_lib_order` | Retired legacy corner case | Not emitted; ordered per-file library entries carry the input |
| `is_simulable` | Separate validation report | Report only; no behavioral claim in core |
| `java_version` | Authored `preparation.environment` correction | Not inferred or emitted |
| `language_version` | Reviewed execution policy | Executed frontend evidence in report only |
| `library_mapping` | Per-file `{file, library}` source entry | Legacy map retired; observed GHDL library travels with each selected VHDL file |
| `license` | Inspector-owned optional `license` | Not emitted by Discover |
| `name` | `name` | Emitted |
| `notes` | `notes` | Requires reviewed metadata; not emitted |
| `param_family` | `design.family` | Emitted only for reviewed family identity and explicit selected bindings; core-name inference alone is insufficient |
| `parameters` | `design.selected_values` | Emitted only for explicit selected bindings; no catalog defaults promoted |
| `patch` | Authored `preparation.reviewed_patches` | Not emitted without reviewed patch input |
| `patch_subdir` | `preparation.patch_subdir` | Not emitted |
| `pre_script` | `preparation.generator.command` | Conditional declared recipe; actual executed argv stays in report |
| `pre_script_timeout` | Reviewed execution/preparation policy | Configured ceiling not emitted; invocation may record timeout outcome |
| `repository` | `repository` | Emitted from request |
| `scala_version` | Authored preparation environment correction | Not inferred or emitted |
| `schema_version` | `schema_version: "1.1.0"` | Emitted |
| `search_paths` | Concrete `source_sets.include_dirs` or preparation argv | Vague legacy key not emitted |
| `sim_files` | `source_sets.files` | Selected candidate's ordered validated HDL list |
| `source_files` | `source_sets.source_files` | Conditional authored generator sources; duplicates retained |
| `submodule_excludes` | Legacy repository provisioning only | Not emitted |
| `top_module` | `elaboration.top` | Emitted from validated candidate |
| `validate_timeout` | Reviewed execution policy | Configured ceiling not emitted; invocation may record timeout outcome |
| `work_library` | `source_sets.vhdl.default_library` | Conditional on observed GHDL analyze job |
| `wrapper_validation_timeout` | Consumer-specific execution policy | Not emitted |

Neutral v1 also has `kind: "core-config"` and `config_key`, derived from the
selected core name. `source_revision` is optional and currently remains in the
report unless a separate pinned publication supplies it. Flat `march: "rv32i"`
and `two_memory: false` remain labeled compatibility assumptions in the report;
they are not promoted into neutral `isa` or `integration` claims.

## Named family parameters

The audit's 179 Discover-owned named declarations map to
`design.selected_values.<name>` **only when the caller explicitly selects a
value**. The family catalog supplies declarations and 175 non-null catalog
defaults, but a catalog default is not automatically an authored core
selection. Four VexRiscv cache defaults remain unknown (`null`). The detailed
per-name crosswalk is
`coordination/discover-parameter-matrix-2026-12-01.csv` in the ProcessorCI
workspace.

| Catalog family | Declarations | Current neutral output |
| --- | ---: | --- |
| RS5 | 19 | Explicit selections only |
| biriscv | 20 | Explicit selections only |
| darkriscv | 18 | Explicit selections only |
| flute | 25 | Explicit selections only |
| grande-risco-5 | 9 | Explicit selections only |
| ibex | 22 | Explicit selections only; published ibex selects none |
| neorv32 | 47 | Explicit selections only |
| reonv | 1 | Explicit selections only |
| vexriscv | 18 | Explicit selections only; four catalog defaults unknown |

This changes the canonical output format. It does not claim that consumers can
already execute from neutral v1. Exact frontend flags, tool versions and run
outcomes remain available in the saved report, and consumers must use their
reviewed adapter or effective-job resolver before switching.

RTL validation and simulation share the `simulation` source and option stage.
The stage's options distinguish HDL preprocessor defines from remaining
frontend flags; a successful captured invocation is required before Discover
promotes either. The user-selected ASIC and FPGA source/option stages belong
to Performance. `description` and `notes` are authored documentation, and
`license` and ISA claims belong to Inspector. Discover leaves ISA absent
rather than promoting the flat compatibility `rv32i` fallback into a fact.

## Report coverage limits

“Report only” does not mean every report has a complete value for that field.
The report records **the run that occurred**. A successful candidate can have
ordered sources, top, exact launched argv/cwd, tool outcome, diagnostics and
available tool versions. The flat `output_json` snapshot is optional: the
accepted pinned ibex comparison report succeeds with `output_json: null`.

- `discovery.*` is represented by report status, candidate ranking, selected
  candidate, stop reason and invocations. Those facts establish only the
  performed lint or elaboration gate; they do not prove simulation, ISA,
  memory topology or the correct CPU top for an unseen workload.
- For `extra_flags`, `defines` and `language_version`, the report preserves
  what an actual frontend invocation passed when those switches appear in
  argv. It does not infer an omitted frontend default. `define_evidence` and
  `manifest_selection.defines` are conditional; a proposed define is not a
  verified choice and an unlaunched command has no effective argv.
- `pre_script` is a declared recipe. `preparation_invocations` records the
  command actually launched when preparation ran. The report does not certify
  that the declared string is portable or safe to execute elsewhere.
- Configured `pre_script_timeout`, `validate_timeout` and
  `wrapper_validation_timeout` are not general report fields. An invocation
  may record `elapsed_seconds`, `outcome`, `reason` and `stop_reason`; these
  do not reconstruct the original configured ceiling.
- `source_revision`, dirty state and tool versions can be `unavailable` or
  unknown. A report on a dirty checkout is not an immutable source pin.
  `catalog_proposals`, `provisional_clues`, `generated_lineage` and
  `provenance_records` are optional or conditional, not complete per-core
  metadata inventories.
- The report currently has no dedicated digest or immutable reference for the
  newly written canonical neutral v1 JSON. The CLI result gives its path, but
  the report's `report_id` and wrapper-handoff digest identify report evidence,
  not the neutral core bytes. Cross-tool consumers must not treat those IDs
  as a canonical-core integrity check.
- Metadata and policy fields that are absent from the core—license,
  description, patches, submodule policy, build-tool/runtime choices, search
  paths and Inspector/Wrapper-specific settings—are not supplied by the
  discovery report merely because the neutral schema could hold them. Their
  absence means no supported value was established by this producer.
