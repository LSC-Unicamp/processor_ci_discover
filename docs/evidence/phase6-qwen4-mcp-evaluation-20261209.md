# Qwen4 MCP repair check, 2026-12-09

Follow-up: the previously pending VeeR recipe was subsequently connected to
the trusted producer and validated through MCP. See the
[VeeR recipe replay](phase6-qwen4-veer-recipe-run-20261209.md). The observations
below describe the interface before that integration.

This is a bounded test of the existing Discover MCP repair interface on real
failed no-MCP reports. It is not a new deterministic corpus run or evidence of
behavioral correctness. The associated [language inventory](../evaluations/no-mcp-gap-inventory-20261209.md)
records the baseline and its denominators.

## Setup and boundary

- Local client: OpenCode 2.4.6, model `ic-qwen4/qwen4-35b-a3b` with a 131072-token
  context. The final directed VeeR attempt disabled thinking and capped output
  at 1024 tokens; earlier attempts used the normal configured mode.
- Server: Discover's `repair_mcp` FastMCP stdio facade, bound to a failed report,
  a clean revision-pinned core checkout, and a private state directory. The
  agent could read only the selected report and source checkout through MCP.
  No RV-Bench reference configuration or answer patch was supplied.
- OpenCode's cold standalone MCP listing was empty. A persistent local server,
  explicit client location initialization, and a warm listing established a
  connected `discover_repair` server. A disconnected first attempt used generic
  execution tools and is excluded from MCP success claims.
- Disposable source and reports are under
  `/home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/`. Raw client event
  streams and the accepted proposal are retained there. Private OpenCode
  credentials and server token were removed after the server stopped.

| Case | Pinned failed report and source | MCP observations | End state |
| --- | --- | --- | --- |
| VeeR EH1 preparation | Verilog/SV no-MCP report ID `42b687d21c9e56e9622f9a9afad134129b350222f8cc1b6ef053da23f04db6c9`, source `d04b1c7ae675a63dc4307cacfd10547ec937b928` | Qwen4 read the report, candidate, invocation and repository files. After the client timeout, server history recorded one accepted `preparation_recipe` proposal, digest `3b5add7550cd49a9b6477c15dc00e61cbd4885ad73913959d5e10b3a077ff169`, following six rejected schema/pin attempts and two incomplete tool calls. Its source-owned action invokes `configs/veer.config` with `BUILD_PATH=snapshots/default`, `RV_ROOT=.`, `-target=default`, and `-set iccm_enable`. The separate short-output attempt made four completed reads but its proposal call was incomplete. | `discover repair validate` rechecked the accepted proposal and returned `status=valid`, `execution=pending_runner_integration`. No generated RTL, repaired report, or published config resulted from this Qwen4 loop. |
| Kronos patch | Verilog/SV failed report from the frozen 150-key run, source `13678d47` | Qwen4 read the failed report, two candidates, the failed invocation and implicated source. Server history after the bounded client timeout shows thirteen `input_error` proposal responses, two incomplete calls and one streaming call when the test server stopped. | No accepted patch, revalidation, or repaired configuration. The known benchmark patch was not provided to the agent. |
| riscv-boom tool requirement | Pristine Scala/Chisel failed report, source `58ef2720` | Qwen4 read the failed report, candidate, two invocations and repository build files. The failed invocation attempted Mill 1.4.0 acquisition; repository evidence includes Scala and Chisel declarations. | No accepted `tool_requirement` proposal or repaired configuration within the bounded run. A tool-version proposal alone cannot install a missing offline dependency. |

The VeeR proposal is evidence that Qwen4 can use the connected MCP read and
submit operations. It is **not** proof that MCP fixes VeeR discovery: the
current non-patch `validate` path stops at `pending_runner_integration`. A
proposal's schema and checkout pins do not establish that its recipe ran, its
generated files match the expected source tree, or its final validation passed.
The Qwen4 patch case also did not reach an accepted patch. Prior
[Qwen3.6 VeeR source-only evidence](phase6c-veer-mcp-client-checkpoint.md)
and [host-prepared patch protocol evidence](phase6f-client-proposal-result.md)
exercise narrower boundaries and must not be counted as this Qwen4 end-to-end
result.

The persistent OpenCode server continued model sessions after the bounded
`opencode run` clients timed out. Server history and private state, rather than
the truncated client streams alone, were checked before assigning outcomes.
The test server was then stopped explicitly so those sessions could not keep
running in the background.

The practical remaining MCP checkpoints are (1) run an accepted preparation
recipe through the existing trusted bounded producer and rerun Discover on its
prepared tree, (2) obtain a model-authored accepted patch and pass exact parent
gate revalidation, and (3) bind source-backed tool requirements to the host
tool assessment and an available pinned tool. Each needs a saved successful
post-repair Discover report before claiming a recovered core.

Focused current patch-path tests passed: `python -m pytest -q
tests/test_repair_cli_mcp.py tests/test_phase6_revalidation.py
tests/test_phase6_patch_candidate.py` (51 passed). This verifies the code path,
not a Qwen4-authored patch repair.
