# Discover documentation

| Guide | Use it for |
| --- | --- |
| [How Discover works](how-it-works.md) | Source inspection, candidate selection, validation and limits |
| [Commands and flags](commands.md) | CLI syntax, explicit selections and exit codes |
| [Configuration and reports](configuration.md) | Neutral v1.1 fields and saved run evidence |
| [Optional MCP repair](mcp.md) | Failed-report assistance, supported actions and safety boundary |

The [evaluation records](evaluations/) and [saved evidence](evidence/) document
specific tested revisions and cores. They are retained for reproducibility and
may describe older behavior. The guides above describe the current commands.

The [pinned Ibex publication](../published/core-config/v1/ibex.json) is one
reviewed core artifact; ordinary Discover output is written to the directory
selected by `--config-path`.

## Repository layout

- `processor_discover/` contains the Discover CLI and optional repair MCP
  entry points. `core/` holds orchestration and shared API types;
  `sources/` inspects HDL and manifests; `generation/` handles source
  generation and preparation; `search/` resolves variants and parameter
  choices; `reporting/` writes configs and evidence; and `repair/` validates
  optional assistance proposals. `lang/`, `runners/`, `compatibility/`, and
  `utils/` hold language adapters, frontend runners, consumer comparisons,
  and shared utilities.
- [`scripts/`](../scripts/) contains standalone evaluation and regression
  commands, including `representative_regression.py`.
- `tests/` contains pytest checks and their fixtures. It is not a command
  directory.
- `schemas/` holds the JSON contracts for configs and reports.
