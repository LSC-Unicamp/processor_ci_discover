# Kronos MCP patch checkpoint (2026-12-09)

Follow-up: the replay digest mismatch was fixed and Qwen4 subsequently produced a valid patch proposal that passed trusted replay. See [the Qwen4 replay](phase6-kronos-qwen4-patch-replay-20261209.md). The observations below describe the earlier host-authored protocol control.

## Boundary

Discover revision `af3089b3f5ad0aa5161b1d6a47a195a103daeb30`; Kronos upstream revision `13678d47ccae4f889690ec1e0ba648299c7027d8`; Verilator 5.054. Source is the clean, pinned Kronos checkout under `/home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/kronos-patch/source`. The RV-Bench reference is `config/cores/kronos.json`, with `kronos_core` as top and its own independently authored patch. RV-Bench data was consulted only after the MCP run and did not supply the agent's clues or the diagnostic diff.

The MCP parent is a **guided, disposable** one-invocation failed Discover-format report at `/home/gabcro/orca/evaluations/discover-mcp-patch-qwen4-20261209/failed-parent.json`. It was constructed from a real failed Verilator invocation because the ordinary Discover report contains three attempts and cannot satisfy Phase 6D's exact one-invocation replay gate. Its report ID is `84bd540e08e865e2fe59afc83ee358a9e6199b5f99818b1ea4b84a79b4491ca1`. The parent mistakenly names `https://github.com/coelacanthus/kronos` instead of the actual `https://github.com/SonalPinto/kronos`; source revision, digests and lint inputs refer to the real pinned checkout. The post-patch Discover runs use the correct URL. The parent must not be treated as an ordinary Discover output or a production publication receipt.

The pinned gate was `verilator --lint-only --no-timing -Wno-fatal --top-module kronos_core -Irtl/core rtl/core/kronos_types.sv rtl/core/kronos_core.sv`. It failed at two implicit streaming-concatenation casts in `rtl/core/kronos_alu.sv` (lines 115 and 129). The pristine Discover CLI, even with `--top-module kronos_core`, returned `no_success` and wrote no neutral config.

## Agent attempt and protocol control

Local OpenCode 2.4.6 used `ic-qwen4/qwen4-35b-a3b` with only the Discover MCP server and selected repository/report evidence. In a 240-second bounded run it completed six MCP reads (report, candidate, invocation and three core files), but submitted no repair proposal. A 150-second forked follow-up with the compiler's cast hint also submitted no proposal. Event files are `qwen4-patch-events.jsonl` and `qwen4-patch-followup-events.jsonl` in the private evaluation directory. **This does not demonstrate an autonomous Qwen4 patch.**

A separate **host-authored diagnostic diff** applied explicit 32-bit casts to the two failing expressions. It is saved as `diagnostic-patch.diff`, with a checked-in JSON evidence copy at `phase6-kronos-protocol-control.json` (raw diff SHA-256 `c5a85eaef907d351ba5e0dba68640812739d46357cf9261dc2f66d2d772539c1`). The diff was derived from the repository source and the Verilator diagnostic, not from the RV-Bench patch; the two patches differ. It is a protocol control, not an agent proposal or a reviewed RTL correction.

A FastMCP stdio client submitted that diff to `propose_repair`, `validate_repair` and `repair_result` against the pinned report. The server accepted proposal digest `4ba0e602e606d3612d728f589666a267ad61357788054ccf44f3898459696a56`. The trusted runner produced validated revalidation report `0606582e7aecce88f2a252c9b7a4573ee0102ad8503e6dd44a48366d7697e1f9`, with one replayed Verilator invocation, exit code 0 and outcome success. Its saved report is under `host-patch-state/` in the private evaluation directory; `usable_config` remains null by design.

## Discover config check

On the disposable patched tree, the ordinary Discover CLI returned `validated` with `compilation_success` both with and without an explicit top. The autonomous run selected `kronos_core` and wrote `autonomous-config/kronos.json`, with a checked-in evidence copy at `phase6-kronos-disposable-neutral-config.json` (SHA-256 `5fc5267352cdd02ff672d72fd87296470a764fa52b3ee3b26c6ab00a0db62960`), plus a saved discovery report. Neutral `load_core` and `resolve_core_sources(stage='validation')` accepted the config and resolved the ordered inputs `rtl/core/kronos_types.sv`, `rtl/core/kronos_core.sv`. The latter uses `rtl/core` for Verilator's module lookup; the RV-Bench reference explicitly lists 13 RTL files. The selected top and default parameter behavior match the reference, but this checkpoint establishes lint/compilation only, not behavioral equivalence. Discover's report records the patched checkout as dirty.

The neutral config contains no patch reference or patch bytes. It is therefore usable only with the exact patched source state. Its source set also contains nine additional include directories that the successful gate did not require, and the successful Discover command had `-DEN_EXCEPT` and `-DEN_RVZICSR` although the neutral config omits them; neither macro name occurs in the pinned source tree. These are configuration projection differences to review before claiming a same-job consumer result.

Phase 6E production publication was not attempted. Its preflight currently refuses this ordinary Phase 6D replay because the replay carries whole-tree `before_sha256`/`after_sha256` maps while preflight expects maps keyed only by touched paths (`touched_paths key mismatch with SHA-256 maps`). Independently, an RTL logic patch requires reviewer approval under the patch risk policy. The MCP server was stopped and its private authentication/configuration directories removed after the test.

## Outcome

The MCP protocol and trusted replay can validate a source patch that turns this real Kronos lint failure into a Discover config with the correct top. The tested Qwen4 agent did not originate that patch within the bounded attempts. Automatic agent repair and a reproducible, reviewed production config remain unproven for Kronos.
