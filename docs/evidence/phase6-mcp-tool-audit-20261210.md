# Discover MCP tool audit (2026-12-10)

This check used the current Discover revision `8fe4965`, an actual FastMCP 4.2.6
stdio client, pinned failed reports, and disposable state under
`/home/gabcro/orca/evaluations/discover-mcp-tool-check-20261209/`. It did not
change the core checkouts or publish a production configuration. The MCP client
was given only the selected core checkout and failed Discover report; no
RV-Bench reference data was supplied.

## Exposed operations

The server exposes seven operations. All seven were exercised through the
stdio protocol against the pinned Kronos report and returned structured
responses:

| Operation | Observed result |
| --- | --- |
| `read_failed_report` | Returned the pinned failed report. |
| `read_candidate` | Returned its selected candidate by ID. |
| `read_invocation` | Returned the selected failed invocation by ID. |
| `read_core_file` | Returned a bounded repository file with its digest. |
| `propose_repair` | Accepted the saved Qwen4-authored Kronos patch proposal. |
| `validate_repair` | Replayed that patch and returned `validated`. |
| `repair_result` | Returned the saved `validated` result without a new replay. |

The Kronos proposal digest was
`7110f70a5e628b3ab7e4ef4f7f52ff91f3ed8d6a6d7c53079f91155abcf521cc`.
The resulting candidate config exists, has SHA-256
`6264c11988b04c60ee9c4d269f7cabeebb23bcc230cb0ab0dad1435a9ca99a70`,
selects `kronos_core`, and carries the patch diff with SHA-256
`aa5d40de2aa774e7bb1dbef26f77d69339dd603da0ce564cbf4359d057f5c56a`.
The patch's separate ordinary Discover consumption from a pristine checkout is
recorded in [the Kronos replay](phase6-kronos-qwen4-patch-replay-20261209.md).

## Action coverage

The same stdio client accepted a `tool_requirement` proposal against the real
failed riscv-boom Mill report. `validate_repair` returned `valid` with
`execution=pending_runner_integration`, and `repair_result` returned
`pending_runner_integration`. A host-only assessment of that pinned report
found Mill 1.4.0 in the failed invocation and Scala 2.13.14 in `build.sc`;
the fixed host probe could not establish an installed Mill or Scala runtime.
No tool was installed and no repaired config was claimed.

On a disposable SystemVerilog failed-report fixture, the stdio client also
accepted `parameter_selection`, `no_proposal`, and unreviewed
`preparation_recipe` proposals. Each returned
`execution=pending_runner_integration` from validation and the same pending
status from result. None produced a scratch artifact or usable config. These
checks establish protocol acceptance, not semantic validation of a parameter
or execution of an arbitrary recipe. The narrow reviewed VeeR recipe path has
already completed actual MCP validation and Verilator lint, as recorded in
[the VeeR recipe evidence](phase6-qwen4-veer-recipe-run-20261209.md).

The direct protocol summaries are `mcp-tool-check.json` and
`mcp-pending-actions.json` in the evaluation directory. A focused check of
tool assessment, parameter advice, and repository-only MCP boundaries passed
48 tests.

## Qwen4 check and limits

OpenCode 2.4.6 with `ic-qwen4/qwen4-35b-a3b` completed an MCP
`read_failed_report` call on the pinned riscv-boom report. In a 120-second
follow-up it completed MCP reads of the candidate, two invocations, and two
repository files. It did not submit a tool-requirement proposal before the
deadline. The client also exposed local `shell` and `read` operations despite
the task prompt asking it to use only MCP. Its run therefore does not prove
MCP-only model behavior. The host-authored tool-requirement proposal above
tests the MCP protocol and runner boundary separately.

The remaining end-to-end action tests are tool-version acquisition or
selection, parameter-selection revalidation, and general repository recipe
execution. Each currently stops at `pending_runner_integration`; the seven
MCP operation endpoints themselves are exercised. Lint validation in the
Kronos and VeeR paths does not establish behavioral correctness.
