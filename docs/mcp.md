# Optional MCP repair assistance

Ordinary discovery is deterministic and does not launch an agent. The optional
repair server starts from **one saved failed Discover report** and a clean,
pinned source checkout. It exposes selected report facts and bounded core file
contents so an MCP client can propose a repair. The Discover host verifies the
proposal and runs any supported validation. The client cannot replace the
report, checkout or host-owned execution directories through a tool call.

Install the neutral configuration contracts package for proposal validation
and `fastmcp` for the stdio server. Create an owner-only state directory and
a separate disposable scratch directory, then start:

```bash
python -m processor_discover.repair_mcp \
  --report /path/to/failed-report.json \
  --source-root /path/to/clean-core \
  --state-dir /path/to/private-state \
  --scratch-root /path/to/scratch
```

The state directory must be owned by the launcher with no group or other
access (for example, `mkdir -m 700 private-state`). The report must identify
the matching clean source revision and reusable source pin. The server uses
stdio and can be registered as a local OpenCode MCP server; the model is chosen
by the OpenCode client, not by Discover. The same operations are available
through `python -m processor_discover.cli repair`.

| MCP tool | Discover repair CLI operation | Purpose |
| --- | --- | --- |
| `read_failed_report` | `report` | Bounded status, source digest and candidate IDs. |
| `read_candidate` | `candidate` | Evidence for one candidate ID. |
| `read_invocation` | `invocation` | Evidence for one candidate and invocation ID. |
| `read_core_file` | `source` | At most 64 KiB of UTF-8 from a clean relative source path. |
| `propose_repair` | `propose` | Submit one pinned `repair-proposal/v1` document. |
| `validate_repair` | `validate` | Execute a supported, bounded host check once. |
| `repair_result` | `result` | Read saved status and artifacts without rerunning validation. |

Proposals include the parent report and candidate identifiers, source revision
and source-input digest. A proposal is accepted only when those pins still
match. The host stores accepted proposal and validation evidence under its
private state directory. A second result read does not silently launch a new
job.

## Supported action paths

| Proposal action | Current host behavior |
| --- | --- |
| `patch` | Apply in an isolated copy, replay the required frontend gate, and save the result. A validated patch can be embedded in a separate neutral config; `--core-config` makes that config usable by normal discovery from a pristine checkout. Publication policy still considers patch risk and validation strength. |
| `preparation_recipe` | A source-backed recipe can be proposed and recorded. There is no general trusted execution adapter yet, so validation reports `pending_runner_integration` and publishes no config. |
| `tool_requirement` | Compare source and failed-invocation requirements with bounded host tool observations. An unavailable or unprobed version remains `unknown` or blocked; the server does not install tools. |
| `parameter_selection` | Reconstruct a supported HDL binding from pinned source, make a bounded Discover attempt, and save its report and neutral config only on validated selection. This is demonstrated for a real biriscv top parameter. |

`pending`, `blocked`, `unknown`, `rejected` and `validated` have different
meanings. A proposal can be accepted while its validation is pending; a tool
requirement can be correctly identified while host compatibility remains
unknown. A frontend pass for a parameter or patch establishes only that
frontend gate, not architectural or behavioral correctness.

The server reads only selected report fields and repository files. It does not
consult RV-Bench reference configs or grant arbitrary filesystem, shell or
network access to an agent. The [saved Qwen4 action evidence](evidence/phase6-mcp-actions-qwen4-20261210.md),
[real parameter check](evidence/phase6-biriscv-qwen4-parameter-20261210.md)
and [Kronos patch replay](evidence/phase6-kronos-qwen4-patch-replay-20261209.md)
show the currently demonstrated paths and their limits.

Older [VeeR recipe evidence](evidence/phase6-qwen4-veer-recipe-run-20261209.md)
records a removed core-specific implementation. It is retained as historical
evidence and does not describe a currently supported recipe execution path.
