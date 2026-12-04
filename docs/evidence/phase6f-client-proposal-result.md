# Phase 6A.1 / 6F.1 OpenCode proposal, validation, and result

On 2026-12-04, both pinned OpenCode clients transported the host-prepared proposal through Discover MCP and retrieved a validated result. The fixture and patch came from the host, so the evidence covers protocol interoperability. [Prior registration and read-only evidence](phase6f-opencode-registration-v2.md)

- ORCA task `task_03ffa8b2caf5`, dispatch `ctx_0503c757501a`, Discover base `cff49dbcb4d9598f296fb5b2309b8c60abaeed90`. Codex `gpt-6.2-sol` (Medium) investigated and collected evidence. OpenCode issued the model tool calls.
- The host ran `_make_verilator_case` separately for each client, with fixed Git timestamps. Each disposable checkout contained only `rtl/top.sv`, pinned at `0b4eca6761d1f0dd3354a9020229ffa2d03771eb`. The 59-byte file had SHA-256 `c918ca42799ce9d96c321592169a9cb1d8b84f3c2a5b021904bd7dab4cc34f9e`. The digest of the canonical source-digest map was `e3ce4fea57f03ad183d6417dd6c85022a1a5a2504a6ed056df98e7348844fbf6`. [Verilator test fixture](../../tests/test_repair_cli_mcp.py)
- Each parent report covered just one failed lint invocation. Both reported `no_success`, parent report ID `293a84f5ad1546a4f5f5c4442663bbbec8ff18b92366f1b9258d04ee7ff72821`, and parent invocation ID `e884b778ebac7c29383f14d9ebadd823ab5a0a1f214f024f27446eeda1ea54bb`. Verilator 5.054 (`2026-11-01 rev v5.054`) exited 1 on the missing `defs.svh`. The revalidator used the recorded argv below.

  ```sh
  verilator --lint-only --no-timing -Wno-fatal --top-module top -Irtl rtl/top.sv
  ```

- The 653-byte canonical `repair-proposal/v1` document added only the allowed file `rtl/defs.svh` with the single line `` `define VALUE 1'b1 ``. It pinned the report, candidate, source revision, source input digest, and `verilator_lint` gate. Its SHA-256 and contract proposal digest were both `d6b85105c718d80d61eb200a71fbdde7da67782afca5a210d7bc5ef8e970718f`.

## Client setup and limits

One authenticated OpenCode 2.4.3 loopback server handled the recorded sessions. For each client, the host explicitly initialized its empty Git client location with `GET /api/location?location[directory]=…` and checked the configuration for that same location. There was no MCP list polling. Each location had its own FastMCP 4.2.6 stdio server, pinned checkout, parent report, owner-only Discover state, and owner-only scratch root. OpenCode used fresh owner-only HOME and XDG directories. Its configuration contained only the two selected provider definitions, with keys injected by environment reference. The stdio command used an allowlisted environment with the Python paths required by Discover and FastMCP. Provider credentials stayed out of the tool subprocesses and the evidence. The OpenCode permission rule denied all tools except the four Discover MCP tools exercised here.

Two setup attempts ended while the harness was adapting to OpenCode's array-shaped configuration response. A subsequent attempt reached the Qwen provider, but its stdio server exited during import because the private HOME hid the installed `dotenv` package. Explicitly setting the necessary Python dependency path resolved the startup failure for the recorded sessions.

In the first connected run, Qwen completed all four steps. Nemotron submitted and validated the exact proposal, then inserted a space into the diff header when asked to recall the proposal from the previous turn. Discover completed the `discover_repair_repair_result` call with `input_error` and `diff at $.action.diff: expected unified diff`. The 654-byte argument had SHA-256 `0515c71eac565f430a5b5f63dec1b0b7b07d03969dd367c3cc7f4eb59ebc7abd`. The 80-byte tool output had SHA-256 `a0d269b5a0b6d41b9e44d11c897435641c294e9e116508aa5bcc6ce5c575ade7`. The host repeated the protocol with fresh private state and supplied the same canonical JSON verbatim in each proposal-bearing prompt.

Each location or config request had an 8-second limit. Each OpenCode turn had a 60-second wall-clock limit and a 512 KiB cap on each captured output file. Both model configurations declared an 8192-token output limit. Discover MCP capped proposal input at 512 KiB and CLI output at 128 KiB, with CLI deadlines of 20 seconds for read, submit and result, and 45 seconds for validation. The exact Verilator lint replay had a 30-second deadline and a 1 MiB runner output cap. Revalidation allowed one attempt per proposal in each state directory, with a 256 KiB diff limit, a 64 MiB source copy limit, at most 10,000 source files, and at most 32 changed files. The supplied diff targeted one file.

## Recorded MCP events

Each model used one separate session with four ordered `opencode run --server LOOPBACK --format json --model MODEL` turns. The last three turns resumed that model’s session with `--session`. The session metadata confirmed the exact model IDs below, and the location config confirmed `body.chat_template_kwargs.enable_thinking`.

| Exact OpenCode model | Context limit | Thinking |
| --- | ---: | --- |
| `ic-qwen/qwen3.6-35b-a3b-nvfp4` | 131072 | `true` |
| `ic-nemotron/nemotron-3.5-super-vl` | 65536 | `true` |

Each turn exited 0 and emitted one OpenCode `tool_use` event with `part.state.status == completed`. Both read calls supplied `{}`. Each proposal-bearing call supplied the exact 653-byte canonical string recorded above. The table hashes the UTF-8 bytes of `part.state.output` directly, including its trailing newline. Validation and result replies carry a path to that client’s private state.

| Exact tool event | Discover status | Qwen output bytes / SHA-256 | Nemotron output bytes / SHA-256 |
| --- | --- | --- | --- |
| `discover_repair_read_failed_report` | `no_success` | 375 / `1c9033542dd91887fe9be4561f70860d27035be6646fbbbc0a12faa11198e6f2` | 375 / `1c9033542dd91887fe9be4561f70860d27035be6646fbbbc0a12faa11198e6f2` |
| `discover_repair_propose_repair` | `accepted` | 107 / `511d34c84558e4132c78eda42aed4186bedbca0ea648772757e3b1923b77f121` | 107 / `511d34c84558e4132c78eda42aed4186bedbca0ea648772757e3b1923b77f121` |
| `discover_repair_validate_repair` | `validated` | 436 / `caddfae2808568746c4ca70fd114c0972f00e85fa2657d3704c652917cdfac16` | 440 / `686446a46d27b80455124e341fa8ff6f9c1f75b11114caeeb9b1be56c8ca1146` |
| `discover_repair_repair_result` | `validated` | 436 / `caddfae2808568746c4ca70fd114c0972f00e85fa2657d3704c652917cdfac16` | 440 / `686446a46d27b80455124e341fa8ff6f9c1f75b11114caeeb9b1be56c8ca1146` |

## Independent inputs and saved results

| Artifact | Qwen bytes / SHA-256 | Nemotron bytes / SHA-256 |
| --- | --- | --- |
| Parent report | 1900 / `13fa339cc2f192c75943ee8c1633765b94b3f581714e44362e54ac6d00c3fb09` | 1904 / `8bb0190bae7e4a887b559e17260d2b021e86c52aa9871ce440082f78f741a6f5` |
| Stored proposal | 653 / `d6b85105c718d80d61eb200a71fbdde7da67782afca5a210d7bc5ef8e970718f` | 653 / `d6b85105c718d80d61eb200a71fbdde7da67782afca5a210d7bc5ef8e970718f` |
| Saved revalidation report | 3660 / `d495f43b2c9349a61b76b192d2f3d185d6a7ae92d8e862a16b96f674db8193b1` | 3660 / `ad51f5cdaa339b545d63a9e75b9241ea47928710148ffcbb437207e59a751271` |

Each saved report records one Verilator replay with exit 0 and outcome `success`. The reports share stable report ID `e534be9bd00a51577a483373b38e2a7697be80bfa925095ac54ddd9f5fa6b04f` and stable invocation ID `f1e1d425c989ea92a2b97c317a88a8a0f902c47b205f6f61848aae390a281eb9`. The before- and after-patch tree digests were `14a9708e00577866f00be3a304328116194d514ef31776414f4318ba1893909e` and `3c726dc366891d86e59dcd8a5c9065d4e02b5b56ffb56bac59b13cec473f30aa`. Raw reports include disposable paths and run-specific diagnostics, so their file hashes differ.

Each private state contained one canonical proposal, one attempt marker, and one saved report. In both cases, the result tool returned the saved validation reply byte for byte. Both scratch roots were empty after replay, both pinned core checkouts were clean at their original HEAD, and the original source hashes matched. The revalidation reports recorded `usable_config: null`. All source and report inputs came from the local fixture.
