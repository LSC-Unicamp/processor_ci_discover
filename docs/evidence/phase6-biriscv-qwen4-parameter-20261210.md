# Real biriscv MCP parameter selection (2026-12-10)

This check used Discover `dd2ce77`, OpenCode 2.4.6 with
`ic-qwen4/qwen4-35b-a3b`, Verilator 5.054, and a clean local clone of the
upstream [biriscv repository](https://github.com/ultraembedded/biriscv) at
`6af9c4be5a0807d368eaad5e49af52322e31d073`. Qwen4 received only the
selected core checkout and a failed Discover report through the seven Discover
MCP tools. No RV-Bench reference configuration or benchmark patch was given to
the model.

## Actual failed parent

The source declares top `riscv_core` in `src/core/riscv_core.v` with
`NUM_BTB_ENTRIES_W=5` as its default. A bounded ordinary Discover parameter
search explicitly selected `NUM_BTB_ENTRIES_W=0`. Its real Verilator lint
failed twice with `ZEROREPL` at `src/core/biriscv_npc.v:246` and `:290`.
Discover saved `no_success` report
`7f0faf4df9e1644d186e2b21665b46bcb38cc58d600e5bd5a3175f8f5353ca97`,
with the failed `riscv_core` candidate, both failed invocations, the clean
source revision, and a reusable source pin. The zero selection was deliberate
test input; this is a real parameter-sensitive frontend failure, not an
autonomous Discover mistake.

## Qwen4 proposal and trusted replay

Qwen4 read the report, candidate, one failed invocation, and the pinned top
source using MCP. It submitted exactly one `parameter_selection` proposal for
`NUM_BTB_ENTRIES_W=5`, citing the top source declaration. Discover accepted
proposal `8849fe8497d10886390d92fdac59f4619b91e2b2a948e18044662fc40def6f0c`.
The trusted runner reconstructed the HDL binding from the pinned source, ran
one bounded Discover search attempt, and checked the saved report against the
selected value and successful invocation. `validate_repair` and the final
`repair_result` returned `validated`. Qwen4's first result call arrived while
validation was still running and returned `blocked`; its second result call
read the completed saved result.

| Saved evidence | Value |
| --- | --- |
| Validated report ID | `14b6d398e02ce523612c423ed9bacc3f9f7fbd00bde30bda44a2adf350c3f37b` |
| Successful invocation ID | `206a7421c8a31a385a73bea1675c08c9b0234eb944abfe90bc5c25f6c4ab8e1c` |
| Neutral config SHA-256 | `8d707584077512a68ed10c2332d45f1de77758f3d779777e2c704bfb9f230109` |
| Source status after replay | Clean |

## Independent config consumption

The exact saved neutral core-config/v1.1 document passed `load_core` and
`resolve_core_sources(stage="validation")`. It selected `riscv_core`, ordered
RTL file `src/core/riscv_core.v`, include directories `src/core`, `tb/tb_top`,
`tb/tb_tcm`, and `NUM_BTB_ENTRIES_W=5`. Combining those resolved inputs with
the config's simulation Verilator flags reproduced the saved successful
invocation argv exactly. An independent real Verilator 5.054 lint of those
inputs exited 0. After the disposable execution scratch was removed,
`repair_result` still returned `validated` and the saved config remained
loadable from private MCP state.

The failed request, both reports, exact Qwen4 tool events, saved proposal and
config, and `independent-check.json` are retained under
`/home/gabcro/orca/evaluations/discover-mcp-real-parameter-20261210/biriscv/`.
This establishes a working lint configuration for one real source-declared
parameter. It does not establish behavioral equivalence, arbitrary valid
parameter-domain inference, or production consumer publication.
