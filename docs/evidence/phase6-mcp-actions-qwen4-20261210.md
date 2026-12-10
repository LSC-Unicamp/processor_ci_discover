# Qwen4 MCP tool and parameter runner check (2026-12-10)

Discover now routes submitted `tool_requirement` and `parameter_selection`
proposals through host-owned checks. The agent supplies the requested action;
the runner obtains source declarations, invocation evidence, catalog bindings,
and host observations from the pinned failed report and clean core checkout.
Each action has one attempt marker and a saved result that `repair_result` reads
without rerunning a probe or frontend. Neither action changes the original
checkout or publishes a production config.

## Tool requirement: riscv-boom

OpenCode 2.4.6 with `ic-qwen4/qwen4-35b-a3b` read only Discover MCP report,
candidate, invocation and repository-file tools. Its first bounded attempt
identified the Mill bootstrap failure but timed out during further repository
inspection. In a bounded continuation of the same session, Qwen4 submitted
one proposal for `mill` version `1.4.0`, citing the exact failed invocation
that reported that version.

| Evidence | Value |
| --- | --- |
| Source revision | `58ef2720eae13be26b3008c02b5a74ce29c61c44` |
| Failed report ID | `8e7e8e39777c8868ecac1499ce15d19a7c96f97e70d4b8caeea3673f20adbc61` |
| Qwen4 proposal digest | `85f1d3ff9b826566cb8d394309d9fb632082dbef07ef58c99625abc26ff42149` |
| Saved assessment result ID | `789f8087eda4799fe077b70dae588ab99b1bb4adce2fe0ca2b21b4ebe0b10beb` |

`propose_repair` returned `accepted`. `validate_repair` returned `unknown`:
the failed invocation proves the requested Mill version, while the fixed host
probe deliberately does not launch Mill because its version command may
bootstrap a download. Qwen4 initially called `repair_result` before validation
finished and received `pending`; a subsequent call returned the saved `unknown`
assessment. No Mill installation, generated RTL, or repaired config is claimed.

## Parameter selection: disposable SystemVerilog fixture

The clean pinned fixture declares `parameter int WIDTH = 0`. Its default
Verilator lint fails because the zero branch instantiates missing module
`missing_core`. Qwen4 read the failed report, candidate, invocation and
`rtl/top.sv`, then submitted `WIDTH=1` with a source-declaration reference.
The runner rebuilt the top binding from that pinned source, made one bounded
Phase 8 search attempt and checked the saved report against the exact selected
value and successful invocation. A real Verilator lint passed.

| Evidence | Value |
| --- | --- |
| Failed report ID | `0f239deca8b8aae9d192847d5a83a52d251f59f4c63688162d7c712ed5d3d9e6` |
| Qwen4 proposal digest | `1c79fbefe440d4aace32e476ba2f4efb89c93dad67290a6b04d70b8219b5f1a5` |
| Validated report ID | `202ec701ef6aa8f6f1e21dcb80e4ec12f01c7a5e4e46bf0058aff8a45c175f1d` |
| Saved config SHA-256 | `c121080e2fc7ad874851a19923428ca1c501984d6dcebe0a37bdab4aa6c9fa07` |

The Qwen4 tool calls returned `accepted`, `validated`, and `validated` for
proposal, validation, and result. The final implementation copies the report
and neutral config into owner-only MCP state, with exact SHA-256 checks on
subsequent reads. A fresh FastMCP stdio replay of Qwen4's exact proposal
returned those same three statuses, and `repair_result` remained `validated`
after execution scratch was removed.

The final stdio replay summary and Qwen4 tool events are retained under
`/home/gabcro/orca/evaluations/discover-mcp-actions-qwen4-20261210/`.
The focused repair CLI, tool assessment, parameter-advice and MCP boundary
suites passed 120 tests. The parameter case establishes lint and neutral-config validity for
one source-declared HDL top parameter; it does not establish behavioral
correctness or general generator-parameter support.
