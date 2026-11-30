# CLI Result Modes (Phase 2E)

The `processor_discover.cli` entrypoint supports three output modes via the
`--output-mode` flag (default: `legacy`).

## Modes

| Mode     | Stdout content                             | Stderr content                     |
|----------|--------------------------------------------|------------------------------------|
| `legacy` | Existing progress, `Result:` prefix and pretty JSON config | Existing diagnostics |
| `json`   | Exactly one UTF-8 JSON object (machine)    | Progress, diagnostics, errors      |
| `text`   | One stable summary line + key/value paths  | Progress, diagnostics, errors      |

## Exit codes

| Code | Status        | Meaning                                                  |
|------|---------------|----------------------------------------------------------|
| 0    | `validated`   | A usable config was produced                             |
| 10   | `no_success`  | No validated candidate after the bounded search completed |
| 11   | `blocked`     | Unavailable dependency, timeout, or resource limit        |
| 12   | `tool_failure`| Internal error or unexpected exception (no traceback)     |
| 13   | `unsupported_version` | Explicit `--result-version` requests an unsupported major |
| 2    | *(argparse)*  | Invalid or missing CLI arguments                         |

Legacy mode retains the original `0` / `1` exits.

## JSON fields

When `--output-mode json` is used, stdout contains exactly one JSON object with
these required fields:

| Field                  | Type         | Description                                          |
|------------------------|--------------|------------------------------------------------------|
| `status`               | string       | One of `validated`, `no_success`, `blocked`, `tool_failure` |
| `validation_level`     | string       | From `config.discovery.validation_gate.level`, or `"none"` |
| `selected_candidate_id`| string/null  | Candidate ID of the successful candidate, or `null`  |
| `canonical_config_path`| string/null  | Path to the canonical config file (validated only)   |
| `report_path`          | string/null  | Path to the saved discovery report, or `null`        |
| `stop_reason`          | string       | Why the search stopped (e.g. `"none"`, `"run_timeout"`) |
| `diagnostic_count`     | integer      | Total diagnostics across all candidates              |

A JSON schema is available at `schemas/cli-result-schema-v1.json`. A tool failure
also emits this single JSON result on stdout; its bounded diagnostic goes to
stderr. The report path comes from the report saved during this invocation,
so an older report in the output directory is never used as its evidence.

## Opt-in result version

For JSON or text mode, `--result-version MAJOR.MINOR` requests a versioned
result. `1.0` and future `1.x` requests use the current seven required v1
fields. JSON responses to an explicit request also include
`result_schema_version: "1.0"`; the default response has exactly the original
seven fields. Consumers should tolerate additive fields in v1 minor releases.
The v1 schema permits those fields while still requiring the seven fields.

An unsupported major such as `2.0` is rejected before discovery with exit 13,
an `unsupported_version` JSON result (or the equivalent text summary), and
an explanation on stderr. No report or config is written. Malformed version
syntax remains an argparse error with exit 2. The option requires JSON or text
mode. API callers can call `negotiate_result_version` in
`processor_discover.core.api` before starting discovery; it returns the v1
wire version or raises `UnsupportedResultVersion` for an unknown major.

## Text mode

`--output-mode text` prints one summary line followed by available key/value
pairs:

```
Discovery completed: validated
config=/path/to/config.json
report=/path/to/report.json
candidate=<candidate_id>
```

## Legacy compatibility

The default `--output-mode legacy` preserves the original behaviour exactly:
the CLI prints `Result:` followed by the full JSON config and returns `0` when
the config has `is_simulable` set, `1` otherwise. Existing scripts that parse
the `Result:` prefix continue to work unchanged.

## Examples

```bash
# Legacy (default)
python -m processor_discover.cli -u https://github.com/example/repo.git

# JSON machine-readable output
python -m processor_discover.cli -u https://github.com/example/repo.git \
    --output-mode json

# Text summary
python -m processor_discover.cli -u https://github.com/example/repo.git \
    --output-mode text
```
