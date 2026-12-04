# Phase 6F OpenCode 2.4.3 MCP registration probe

Date: 2026-12-03. Scope: disposable OpenCode client and the standalone Discover repair MCP server. The client workspace was an otherwise empty Git repository. The only configured MCP server was `discover_repair`, pinned to the saved failed Cores-VeeR-EH1 report (`report_id` `81dbcbf19f33feb43d84d462e7e4975599f9bf24e0185a80a95f4e5e94f12c4c`) and its selected core checkout. No RV-Bench material was supplied. All XDG config, data, cache and state directories, the Discover state directory, and the scratch directory were newly created owner-only temporary directories.

OpenCode's [V2 MCP documentation](https://opencode.ai/docs/mcp-servers/) specifies `mcp.servers.<name>`, automatic local stdio connection, and `opencode mcp add ... -- <command>`. Its [model documentation](https://opencode.ai/docs/models/) specifies exact `provider/model` IDs for `run --model`. The prior disposable project config already used `mcp.servers`; this probe also used the CLI to add the server to both project and global config in turn.

## Reproduction

The following placeholders refer to private disposable paths; no provider credentials are included here. The private global config contained only the two selected provider definitions and this one MCP server. The client project config contained no MCP entry during the final global-config probe.

```sh
export XDG_CONFIG_HOME="$PRIVATE/xdg-config"
export XDG_DATA_HOME="$PRIVATE/xdg-data"
export XDG_CACHE_HOME="$PRIVATE/xdg-cache"
export XDG_STATE_HOME="$PRIVATE/xdg-state"
cd "$PRIVATE/client"
opencode mcp add discover_repair --global --env PYTHONPATH="$DISCOVER_CHECKOUT" -- \
  "$FAST_MCP_PYTHON" -m processor_discover.repair_mcp \
  --report "$SAVED_FAILED_REPORT" --source-root "$PINNED_CORE" \
  --state-dir "$PRIVATE/server-state" --scratch-root "$PRIVATE/scratch"
opencode debug config --standalone  # inspect source paths and MCP keys only; redact values
opencode models --standalone
opencode mcp list --standalone
```

`opencode mcp add` returned `MCP server "discover_repair" added to .../xdg-config/opencode/opencode.json`. A filtered parse of `opencode debug config --standalone` showed the global document with `mcp.servers.discover_repair` and the client project document with no MCP entry. The server entry had `type: local`, the Discover stdio command, `environment.PYTHONPATH`, and `codemode: false`; it had no `disabled` flag. The same `No MCP servers configured` result had occurred when the CLI wrote the entry to the project config, before the global-config probe. Removing the project's broad deny permission rule did not change that result.

The exact available model IDs in the private config were `ic-qwen/qwen3.6-35b-a3b-nvfp4` and `ic-nemotron/nemotron-3.5-super-vl`. The Qwen model definition has `limit.context: 131072` and `body.chat_template_kwargs.enable_thinking: true`. The Nemotron definition has `limit.context: 65536` and `body.chat_template_kwargs.enable_thinking: true`. Only these two provider definitions were copied into the private config; no credential values or endpoint URLs are recorded here.

The final `opencode mcp list --standalone` output was exactly `No MCP servers configured`. `--print-logs --log-level debug` showed no MCP connection or configuration error. This is a registration failure before a model can receive a Discover tool. Neither model was run against this probe: there are **zero observed OpenCode MCP tool events/results** for Qwen and **zero** for Nemotron. The earlier Qwen text that mentioned a tool was not an MCP event. No proposal, validation, or repair result was attempted, and no patch or publishable config was produced.

The already-established direct FastMCP 4.2.6 stdio client/server probe is separate evidence that the Discover facade lists seven tools and can read this report. This probe did not identify a Discover-side facade defect. The frozen two-client interoperability checkpoint remains open until OpenCode exposes the server in its effective MCP list and both exact models produce real tool events.
