# Phase 7F fixed field disposition ledger

The machine-readable [ledger](phase7-field-ledger.json) freezes one disposition for every row of the two approved 2026-12-01 inventories. Its denominator is **179 parameter declarations + 68 other input rows = 247 rows**. Duplicate paths, nested members, schema-only members, and proposed target rows remain separate entries with stable `parameter:NNN` or `nonparameter:NNN` IDs. `data_row` is one-based after the CSV header; `csv_line` is the physical source line. Every entry retains the complete original CSV record in `input`, a disposition evidence reference, and a reason whenever it is not emitted.

| Status | Rows | Meaning in this static ledger |
| --- | ---: | --- |
| `emitted` | 13 | An existing neutral output route, sometimes conditional on validated or authored input. It is not a claim that every run contains a value. |
| `observed_report` | 17 | Run outcome or effective invocation evidence belongs in the discovery report. |
| `proposed` | 52 | Source-linked proposal or a later Phase 7B/7C/7D/7E/7F route without an approved emitted value for this row. |
| `explicit_required` | 103 | A selected value, consumer policy, or reviewed preparation input must be supplied explicitly. |
| `unsupported` | 51 | The catalog declaration has no approved binding, or the generic legacy mapping is unsupported. |
| `unknown` | 10 | The value or consumer mapping is unresolved, including four unknown VexRiscv catalog defaults. |
| `not_applicable` | 1 | The independent legacy field has no neutral counterpart because it is derived from a selected job. |
| **Total** | **247** | **Fixed original input-row denominator.** |

## Interpretation

The 179 parameter rows include 48 unbound catalog-only declarations, 40 private recipes, and four null unknown defaults. The ledger records declarations, not 179 executed selections. A catalog default stays in the original `input.catalog_default_json` field for provenance. It is never a value for `design.selected_values`; that path requires an explicit typed selection or reviewed authored preset, a supported binding, and validation. Private recipes remain proposals until the later generator and parameter routes establish a selected execution. The four unknown defaults remain unknown, without a substituted value.

The other 68 rows retain all normalized, nested, duplicate, schema-only, and proposed-target occurrences. Existing conditional routes are stated narrowly: `source_sets.files` is the successful candidate's ordered validated list, `source_sets.source_files` needs authored generator inputs, `source_sets.vhdl` needs an observed GHDL job, and `preparation.generator.command` is a declared recipe. A broader flat `files` list or independent normal/synthesis stage needs Phase 7B validation. Manifest defines and language switches need Phase 7E effective-job evidence. Metadata text from Phase 7F is a proposal until reviewed. Port clues in Phase 7G do not establish integration bindings or memory topology.

Discovery outcomes, exact frontend arguments, timeouts, and stop reasons belong to report evidence when actually observed. Configured timeout ceilings, patches, submodule exclusions, Inspector/Wrapper order, and other consumer choices require explicit policy; observed duration cannot establish a reusable budget. Legacy `build_tool`, `scala_version`, and `search_paths` remain unresolved. The static status is a contract boundary for a source row, not a claim that any particular run populated that row. Phase 7F.5 report linkage and provenance are conditional on the saved run; dirty or unavailable source state does not authorize cache reuse.

The ledger cites the frozen [Phase 7 plan](phase7-implementation-plan.md), [default-output map](neutral-v1-default-output.md), and accepted implementation symbols. Its source inventory paths and SHA-256 hashes are embedded in the JSON and checked by the focused test. The CSV files remain the immutable audit input; the JSON does not replace them.
