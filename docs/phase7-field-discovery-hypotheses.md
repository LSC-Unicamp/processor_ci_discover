# Phase 7 input: missing Discover field hypotheses

This is an inventory for the one-time Phase 7 preparation pass, **not** a
frozen Phase 7 plan or an acceptance checklist. The authorized Phase 7 roadmap
currently covers multiple CPU configurations, bounded parameter/build-target
sweeps, optional Wrapper-facing interface evidence, and a safe build cache.
Each hypothesis below needs a scope decision during preparation. A field is
published only at the evidence level actually established; an absent or
ambiguous value must not become a guessed fact.

Sources: `docs/neutral-v1-default-output.md`,
`RV-Bench/docs/audits/configuration-consolidation/parameter-mapping.csv`,
`coordination/discover-owned-nonparameter-fields-2026-12-01.csv`, and
`coordination/discover-parameter-matrix-2026-12-01.csv` in the ProcessorCI
workspace. “Missing” means absent from ordinary canonical neutral v1 output,
or only conditionally available there. It does not mean the report lacks every
related observation.

## Discoverable or partially discoverable fields

| Legacy input / neutral v1 destination | Current boundary | Discovery hypothesis | Evidence needed before publication |
| --- | --- | --- | --- |
| `files`, `sim_files` / `source_sets.files`, `source_sets.stages` | Ordinary output contains only the successful candidate's ordered validated HDL files. The separate reviewed ibex publication has a wider base and a simulation selection. | Read build manifests and resolved tool file lists per target; distinguish authored normal, simulation, and generated source sets. Build a stage plan instead of treating all repository HDL as used. | Exact ordered effective files for each claimed stage, source existence/digests, and successful matching frontend calls. A validated simulation list alone cannot establish a normal or synthesis list. |
| `source_files` / `source_sets.source_files` | Emitted only when the flat producer supplies an authored generator list. | Read Bender/FuseSoC/Mill/SBT/BSC project declarations and generation inputs; retain authored repetitions and map generated RTL separately. | Declared source identity and generated-output lineage with input/output digests; avoid promoting a scanned file merely because it exists. |
| `include_dirs`, legacy `search_paths` / `source_sets.include_dirs` or report | Selected include directories are emitted; `search_paths` has no approved neutral target. | Resolve include roots from manifests and actual `-I`/`+incdir+` inputs, then derive only directories used by a selected target. | Ordered include resolution and an executed frontend invocation; keep unresolved legacy search paths in adapter evidence until their consumer semantics are decided. |
| `work_library`, `library_mapping`, `files[*].library` / `source_sets.vhdl` | Observed GHDL libraries can be emitted; generic legacy map conversion is unsupported. | Read VHDL project manifests and analyze calls; record the library applied to each selected source. | Exact ordered per-file library assignment and successful imports/elaboration. A library label alone does not establish binding or behavioral correctness. |
| Mixed language/build target / `source_sets.language_overrides`, stage variants | Phase 4 records target/language candidates, but ordinary neutral output does not publish a complete per-target source plan. | Treat each manifest target or generator recipe as a separate candidate with its own language, source closure, and top. | One reproducible job per claimed target; explicit unsupported disposition for mixed-language execution that no frontend can run. |
| `top_module` / `elaboration.top` and multiple configurations | One validated top is emitted; Phase 7 calls for multiple CPU configurations per repository. | Enumerate manifest tops and structurally plausible CPU tops, then validate each bounded candidate rather than collapsing to one global top. | Candidate identity, ordered source set, and successful elaboration or lint for each published top; ambiguous candidates stay separate. |
| `param_family`, `parameters` / `design.family`, `design.preset_id`, `design.selected_values` | Only explicit caller/reviewed selections are emitted. The 179 catalog declarations are not automatically detected; 175 catalog defaults are non-null, four VexRiscv cache defaults are unknown. The audit labels 48 declarations unbound and 40 as private recipes. | Match source declarations and manifest/generator preset definitions to the catalog; evaluate a bounded set of supported combinations, including typed Verilog parameters, VHDL generics and reviewed private recipes. | For each selection: declaration/type, provenance of the chosen value, binding into actual argv or generator input, and outcome. Keep catalog defaults distinct from selected overrides; do not invent the four unknown values. |
| `march` / `isa` | Flat `rv32i` is a labeled compatibility default and is not promoted to an ISA claim. | Collect explicit upstream ISA declarations, selected HDL/generator settings and, if needed, executable instruction evidence. | Preserve `declared`, `observed`, `validated`, `unknown` or `conflicting` status with a source reference. Lint alone cannot validate ISA behavior. |
| `source_revision` / `source_revision` | Report may record a revision; ordinary core output omits it. | Capture the exact clean checkout revision after preparation and before frontend execution; link source and generated-artifact digests. | Same immutable revision and source bytes for the successful job. Dirty or unavailable revisions remain report evidence, not an immutable core pin. |
| `pre_script` / `preparation.generator` | Declared command is conditional; executed argv remains in report. | Parse Bender/FuseSoC and generator manifests into bounded, target-specific preparation recipes instead of guessing from repository layout. | Successful sandboxed preparation, exact argv/tool version, and source-to-generated-output lineage. |
| `java_version`, `scala_version`, `build_tool` / `preparation.environment` or legacy adapter | Java is not emitted; Scala/build-tool legacy fields are unresolved. | Read pinned `build.sbt`, Mill files, JDK settings and actual tool versions for the selected generator target. | Reproducible generator invocation. Keep `scala_version`/`build_tool` adapter-only until a real consumer and neutral destination are approved. |
| `defines`, `extra_flags`, `language_version` / validation job evidence | Actual argv is in the report, but neutral v1 `execution` currently holds reviewed exceptions, not arbitrary frontend arguments. | Extract target-specific switches from manifests and launched calls; separate authored defines from tool defaults and Discover-added controls. | Exact final argv and equivalent result at the same consumer boundary. Publishing these as reusable core settings requires an explicit neutral contract decision. |
| Optional bus/interface clues / report evidence for Wrapper | Full `integration` bindings are Wrapper-owned; Discover does not automatically generate a wrapper. | Extract candidate port names, directions, widths and clock/reset polarity from parsed tops or compiler metadata; rank possible bus interfaces without assigning connections. | Source-linked, confidence-labeled clues and independent Wrapper review before any binding is promoted to `integration`. |
| `description`, `license`, `notes` / same neutral fields | Absent from ordinary output. | Read repository metadata and SPDX/license files for proposed text and citations; keep free-form notes as authored input. | Explicit reviewed attribution and correct scope. A file-level SPDX tag alone cannot establish the whole repository's license. |

## Fields that should not become automatic core facts

| Field group | Disposition for Phase 7 preparation |
| --- | --- |
| `discovery.*`, `is_simulable`, validation commands/outcomes | Run evidence belongs in the discovery report. A passing lint/elaboration is not a simulation or CPU-behavior claim. The canonical v1 output still lacks a dedicated digest/reference in the report; linking these artifacts is a separate provenance question. |
| `pre_script_timeout`, `validate_timeout`, `wrapper_validation_timeout` | Execution policy or caller-selected budgets. Record effective limits and stop outcomes for reproducibility; do not infer a timeless core property from an observed duration. |
| `patch`, `patch_subdir`, `submodule_excludes` | Benchmark or preparation policy requiring reviewed input. A repository scan may identify candidates, but Discover must not silently apply them. |
| `inspector_vhdl_lib_order`, full `integration` connections, memory topology and `two_memory` | Consumer/Wrapper-specific choices. Phase 7 may provide optional source-linked port clues; it should not claim working bindings or topology without Wrapper validation. |
| `hdl_type`, `schema_version`, `name`, `folder`, `repository`, `config_key` | Already derived/emitted, or determined by the output contract. They do not need a new discovery algorithm. |

The most direct Phase 7 candidates are target-specific source plans, multiple
validated tops/presets, bounded selected-value sweeps, and optional port clues.
The safe build cache in the existing roadmap should key reusable results on
the reviewed source revision, effective inputs, selected values, tools and
generation artifacts; it does not supply missing field values by itself.
