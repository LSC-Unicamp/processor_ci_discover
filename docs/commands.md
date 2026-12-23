# Commands and flags

Run `python -m processor_discover.cli --help` for the installed revision's
argument parser. `python discover_config_generator.py` is a compatibility
entry point for the ordinary discovery command.

## Discover a core

```bash
python -m processor_discover.cli -u REPOSITORY_URL \
  [-l LOCAL_CHECKOUT] [-p OUTPUT_DIR] [--output-mode json]
```

| Flag | Purpose |
| --- | --- |
| `-u`, `--processor-url URL` | Required repository identity and clone source. |
| `-l`, `--local-repo DIR` | Use an existing checkout instead of cloning. |
| `-p`, `--config-path DIR` | Output directory; default `config/`. |
| `--core-name NAME` | Override the config and clone folder name. |
| `-t`, `--top-module NAME` | Try a requested top before heuristic candidates. |
| `--top-file PATH` | Disambiguate files that declare the requested top. |
| `--dependency-target NAME` | Select a dependency-manager target, such as a Bender target. |
| `--max-candidates N` | Maximum distinct attempted configurations; default `3`. |
| `--run-timeout SECONDS` | Positive finite HDL validation wall-clock budget; no limit by default. |
| `-g`, `--plot-graph` | Write a module dependency graph plot. |
| `-a`, `--add-to-config` | Also update the legacy central config file. |
| `--output-mode legacy\|json\|text` | Default `legacy`; JSON emits one result object, text a summary. |
| `--result-version MAJOR.MINOR` | Request a v1 JSON or text result, for example `1.0`. |
| `--define-mode legacy\|strict` | Preprocessor define policy; default `legacy`. |
| `--define NAME[=VALUE]` | Repeatable ordered define; requires strict mode. |
| `--selected-bindings FILE` | JSON with `family`, `catalog`, `selected_values`; requires `--top-module`. |
| `--variant-request FILE` | Versioned variant, sweep or parameter-search request; requires JSON output. |
| `--max-variants N` | Attempt cap for a variant request; default `1`. |
| `--generator-tools FILE` | Digest-pinned offline Scala/Chisel tool description JSON. |
| `--generator-make-var NAME=VALUE` | Repeatable explicit source Makefile variable for generator selection. |
| `--bsc-selection FILE` | Explicit, source-backed Bluespec selection JSON. |
| `--core-config FILE` | Neutral config containing a validated patch for a pristine checkout. |
| `--scratch-root DIR` | Existing disposable workspace for the embedded patch; required with `--core-config`. |

The patch route also requires `--local-repo` and a matching repository URL. It
materializes the patch in scratch space before discovery and leaves the input
checkout untouched. `--add-to-config` cannot be combined with this route.

## Revalidate an admitted config on a later commit

```bash
python -m processor_discover.cli revalidate \
  --config EXISTING_CORE_CONFIG.json \
  --prior-report MATCHING_DISCOVERY_REPORT.json \
  --local-repo NEW_CLEAN_CHECKOUT \
  --output-dir NEW_RECEIPT_DIR
```

This separate command leaves the config and prior report byte-for-byte intact.
It checks the prior report's config digest, source pin, selected top, source
list, include paths, defines and frontend flags. It then checks the new Git
checkout and CAPI default source closure, runs the same bounded Verilator lint
argv, and checks the checkout and inputs again. JSON stdout has `status`,
`result_schema_version`, `config_sha256`, both source revisions, `receipt_path`
and `log_path`; the receipt follows
[core-revalidation-v1.json](../schemas/core-revalidation-v1.json). Exit `0`
means the exact frontend job validated, `11` means it ran but did not validate,
and `2` means preflight refused an unsupported or drifting input.

The initial replay scope is a direct Verilog/SystemVerilog CAPI default with
one selected source and one successful prior Verilator lint job. Prepared RTL,
selected parameters, VHDL, source stage deltas and wider manager targets need
separate replay paths. A successful receipt does not establish behavioral
correctness or the CFG-02 cross-consumer effective-job comparison.

An explicit parameter selection looks like this; the catalog must contain the
reviewed declaration and HDL binding for each name:

```json
{
  "family": "example_family",
  "catalog": {"parameters": [{"name": "WIDTH", "type": "int", "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]},
  "selected_values": {"WIDTH": 32}
}
```

For independent variants, pass a JSON file of this form with
`--variant-request variants.json --max-variants 2 --output-mode json`:

```json
{
  "schema_version": "1.0",
  "variants": [
    {"top_module": "CoreA"},
    {"top_module": "CoreB"}
  ]
}
```

Each variant can also specify `top_file`, `dependency_target`, `preset_id`,
`family`, `catalog` and `selected_values`. A nonempty selection needs its
family, catalog and top. The same option also accepts versioned authored sweep
and local parameter-search requests; their exact validated shapes are defined
by `processor_discover/search/variants.py` and
`processor_discover/search/search_request.py`. It cannot be combined with
single-core top selectors, `--selected-bindings`, `--bsc-selection`,
`--core-config` or `--add-to-config`.

For a bounded local parameter search, use the same flag with a `search`
request. For example, with `--max-variants 4`:

```json
{
  "schema_version": "1.0",
  "search": {
    "family": "example_family",
    "catalog": {"parameters": [{"name": "WIDTH", "type": "int", "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]},
    "top_module": "CpuCore",
    "parameter_names": ["WIDTH"],
    "seed": {"kind": "explicit", "selected_values": {"WIDTH": 8}}
  }
}
```

Search records every attempted value and any untried values when the cap or
time budget is reached. It does not infer that all untried values work.

The Bluespec selection accepts `schema_version: "1.0"`, an ordered `defines`
list, `search_paths` and `demote_errors`; source-owned presets can also provide
`source_parameters`. The [reviewed selection examples](evidence/bluespec-guided-variant-selections-20261209.json)
show concrete inputs. Generator tool JSON is verified against pinned executable
bytes and offline repository paths before use; supply it when the needed tools
are already provisioned. Its object requires `executables`, `java_home`,
`maven_repository` (a `file:` URI) and `sbt_repositories` (a path or `null`).
Each selected executable (`java`, `sbt`, `mill`, `make` or `firtool`) has an
absolute `path` and a lowercase `sha256`; Java must match
`<java_home>/bin/java`. An optional `sbt_version` pins the SBT version.

### Result and exit status

In JSON mode, stdout contains `status`, `validation_level`,
`selected_candidate_id`, `canonical_config_path`, `report_path`, `stop_reason`
and `diagnostic_count`. `--result-version 1.0` also adds
`result_schema_version`. The normal statuses are `validated`, `no_success`,
`blocked` and `tool_failure`. The schema is
[cli-result-schema-v1.json](../schemas/cli-result-schema-v1.json).

| Exit | Meaning in JSON/text mode |
| --- | --- |
| `0` | Validated config. |
| `10` | Candidate search finished without a validated config. |
| `11` | Blocked or inconclusive, such as timeout or unavailable dependency. |
| `12` | Tool or internal failure. |
| `13` | Unsupported requested result major. |
| `14` | Some, but not all, requested variants validated. |
| `2` | Invalid arguments or request. |

Legacy output keeps its `Result:` presentation and `0`/`1` exit convention.
Batch and search requests have their own JSON result shape; retain each
variant's report rather than treating a partial batch as one validated core.

## Inspect candidates

```bash
python -m processor_discover.cli candidates --local-repo DIR \
  [--top-module NAME] [--output-mode json|text]
```

This command inspects a local tree without cloning, running a generator or
frontend, or writing a config. JSON is the default. It returns ranked static
candidate declarations; an unvalidated candidate is not a working core.

## Migrate a reviewed flat config

```bash
python -m processor_discover.cli migrate \
  --report REPORT.json --config FLAT.json \
  --config-sha256 SHA256 --config-version VERSION --output CORE.json
```

Migration is opt-in and supports the reviewed compatible Ibex profile. It
checks the exact input digest and saved successful report before writing a
neutral document. It is not a general flat-config converter.

## Repair from a failed report

```bash
python -m processor_discover.cli repair OPERATION \
  --report REPORT.json --source-root CLEAN_CHECKOUT [OPTIONS]
```

`OPERATION` is `report`, `candidate`, `invocation`, `source`, `propose`,
`validate` or `result`. `candidate` needs `--candidate-id`; `invocation` also
needs `--invocation-id`; `source` needs a repository-relative `--path`. The
last three need `--proposal FILE --state-dir PRIVATE_DIR`; validation of a
patch or parameter selection also needs `--scratch-root
SEPARATE_DIR`. See the [MCP repair guide](mcp.md) for proposal and result
semantics. The repair CLI prints structured JSON and returns `2` for invalid
input.

## Serve the repair tools over MCP

```bash
python -m processor_discover.repair_mcp \
  --report REPORT.json --source-root CLEAN_CHECKOUT \
  --state-dir PRIVATE_DIR --scratch-root SEPARATE_DIR
```

This optional FastMCP stdio server exposes the same seven bounded repair
operations. The host supplies the fixed report, checkout and directories; the
client cannot change those launch capabilities.

## Check an embedded patch config

```bash
python -m processor_discover.repair.patch_config \
  --config CORE.json --source-root CLEAN_CHECKOUT \
  --scratch-root SEPARATE_DIR --output-dir RESULTS_DIR \
  [--timeout SECONDS]
```

This standalone checker materializes a reviewed patch from a pinned checkout,
validates the resulting frontend inputs, and writes its result to `RESULTS_DIR`.
The timeout defaults to 90 seconds. It exits `0` for a validated result and
`1` otherwise.
