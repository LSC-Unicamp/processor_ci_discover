# Phase 6A.1 / 6F.1 OpenCode registration and read-only client events

On 2026-12-04, OpenCode 2.4.3 listed `discover_repair` as connected after explicit initialization of the client location. Qwen and Nemotron each completed one real Discover MCP tool call in separate OpenCode sessions. This establishes server registration and read-only tool interoperability for the two tested clients. Proposal submission, validation, patch application, and publication were outside this checkpoint.

## Inputs and isolation

- ORCA task `task_8396c366a02f`, dispatch `ctx_ef1a7c8f5037`, and Discover base `4c6ccdda4d4ab924c208829034ab8dd1f6290b7a`.
- The configured stdio command ran `python -m processor_discover.repair_mcp` with FastMCP 4.2.6. Its sole checkout was the clean selected `chipsalliance/Cores-VeeR-EH1` repository at `d04b1c7ae675a63dc4307cacfd10547ec937b928`. The saved Discover report was 295,317 bytes with SHA-256 `a1d8cbe0ce34464429ac43ff0be7a5be390b4a6d7ec62219bfd8fb9d59a2f89f`. No RV-Bench material was supplied.
- The authenticated loopback OpenCode server used fresh owner-only XDG config, data, cache, and state directories. The client location was an otherwise empty Git checkout distinct from the server's launch directory. The private global config included only the two selected provider definitions, `mcp.servers.discover_repair` with `type: local` and `codemode: false`, and permission rules denying all actions with an explicit allow for `discover_repair_read_failed_report`. Discover state and scratch were separate owner-only directories and both were empty after the runs. [OpenCode MCP server documentation](https://opencode.ai/docs/mcp-servers/)

## Registration

One authenticated OpenCode server stayed alive through both list calls and the two model runs. An initial transport setup attempt on a separate disposable server returned HTTP 401 before location initialization. The successful run authenticated locally and used this sequence from the empty client checkout. `LOCATION_QUERY` is the URL-encoded `location[directory]` query for that checkout.

```sh
opencode mcp list --server "$LOOPBACK"
opencode api GET "/api/location?$LOCATION_QUERY" --server "$LOOPBACK"
opencode api GET "/api/config?$LOCATION_QUERY" --server "$LOOPBACK"
sleep 2
opencode mcp list --server "$LOOPBACK"
```

| Observation | Result |
| --- | --- |
| Cold list | Exit 0, `No MCP servers configured` |
| Explicit location initialization | Exit 0, response directory matched the empty client checkout |
| Config for the same location | Exit 0, global document contained the Discover server and both exact model definitions |
| Warm list | Exit 0, `discover_repair` was `connected` |
| Server log | `mcp connected` for `discover_repair`, `tools=7` |

The two list commands had 12-second limits. Each API command had an 8-second limit. There was one fixed two-second wait and no registry polling. The observed 2.4.3 cold-to-warm transition is consistent with the cold-location behavior reported upstream for 2.2.6. [OpenCode issue #63053](https://github.com/anomalyco/opencode/issues/63053)

## Model events

Each model was invoked once with `opencode run --server "$LOOPBACK" --format json --model MODEL`, with a 50-second limit. The prompt requested exactly one `discover_repair_read_failed_report` call with no arguments, followed by the report ID and failed status. The context limits and `body.chat_template_kwargs.enable_thinking` values below were verified in the client location's config.

| Exact OpenCode model | Context | Thinking | CLI result | Observed tool event |
| --- | ---: | --- | --- | --- |
| `ic-qwen/qwen3.6-35b-a3b-nvfp4` | 131072 | `true` | Exit 0 | One completed `tool_use` for `discover_repair_read_failed_report`, input `{}` |
| `ic-nemotron/nemotron-3.5-super-vl` | 65536 | `true` | Exit 0 | One completed `tool_use` for `discover_repair_read_failed_report`, input `{}` |

Each event's `part.state.output` was the same 457-byte JSON string with SHA-256 `ef07d8d1941d68baf0af83650442395981ec91105a4a860636c6ef0ab29b96b9`. The selected fields from both tool results were:

```json
{
  "repo_name": "Cores-VeeR-EH1",
  "report_id": "81dbcbf19f33feb43d84d462e7e4975599f9bf24e0185a80a95f4e5e94f12c4c",
  "source_revision": "d04b1c7ae675a63dc4307cacfd10547ec937b928",
  "final_status": "blocked",
  "stop_reason": "candidate_limit",
  "source_pin_reusable": true
}
```

Both final texts included the exact report ID and `blocked`. The event count and report data above come from the JSON tool events. The probe demonstrated no Discover MCP defect, and this evidence required no production or test edits.
