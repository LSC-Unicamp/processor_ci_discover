# Phase 6A Repository-Only Checkpoint

## Scope

This checkpoint exercises the **repository-backed proposal/read path** through the
Discover repair assistance boundary.  It covers:

- **Phase 6A.2** — Invalid, stale, oversized, and out-of-scope input rejection.
- **Phase 6A.3, partial** — Ordinary Discover CLI use without FastMCP and direct
  repository read through FastMCP. A client-authored repository-backed recipe
  proposal remains for the Phase 6C.1 checkpoint.

It **does not** prove Qwen/Nemotron OpenCode model tool events (6A.1 / 6F.1 remain
separate).

## What is tested

### 6A.2 — Input rejection and ordinary Discover CLI

| Area | Test |
|------|------|
| Read operations | `report`, `candidate`, `invocation`, `source` via CLI |
| Source integrity | Source bytes read match on-disk bytes exactly; unchanged after reads |
| Config integrity | Report file and config files unchanged after operations |
| Invalid proposals | Bad digest, bad candidate ID, bad report status, short report ID |
| Stale references | Changed HEAD revision, changed source digest |
| Oversized input | Proposal > 512 KiB, report > 4 MiB |
| Out-of-scope paths | `..` traversal, hidden `.git` paths, `rv-bench` paths, symlinks outside repo |
| State isolation | State dir inside source rejected, scratch inside source rejected |
| Action types | `no_proposal` accepted; unknown action rejected |
| Lifecycle | propose → validate → result cycle leaves source/config bytes unchanged |
| VeeR pinned report | Saved report is source-only, no RV-Bench data |

### 6A.3 — FastMCP stdio client and repository reads

| Area | Test |
|------|------|
| Tool listing | Client can enumerate all 7 repair tools |
| Read failed report | Client calls `read_failed_report` and gets correct report_id/status |
| Read core file | Client calls `read_core_file` and gets correct content + digest |
| Symlink rejection | `create_server` rejects symlinked source root |
| Nested state rejection | `create_server` rejects state inside source root |
| Source byte stability | Multiple reads do not modify source bytes or mtime |
| CLI without FastMCP | Repair operations succeed when `fastmcp` module is not importable |
| Server creation boundaries | State not owner-only, scratch inside state/source rejected |

## Constraints

- **No RV-Bench data**: No RV-Bench file, tool, or data is consulted.  Any RV-Bench
  text in a selected field is redacted.
- **No patch execution**: No patch, recipe, tool installation or candidate publication
  is performed.  Phase 6D runner integration owns those results.
- **Read-only operations**: Source files, report files, and config files are never
  modified by the operations tested here.
- **Bounded input**: Report input 4 MiB, proposal input 512 KiB, source read 64 KiB,
  CLI response 128 KiB, tool subprocess 20 seconds.
- **State directory privacy**: State directory must be owner-only (0o700).
- **Atomic markers**: Proposals use atomic O_EXCL markers to prevent race conditions.

## Reused artifacts

- `processor_discover/repair_cli.py` — repair CLI operations (not modified).
- `processor_discover/repair_mcp.py` — optional stdio MCP facade (not modified).
- `docs/evidence/phase6c-veer-eh1-source-only.json` — saved pinned VeeR failed report
  (read-only reference).
- `processor_ci_configuration_contracts` — shared proposal schema and digest helpers.

## Known limits

- Verilator-based patch revalidation tests require a system `verilator` binary.
  When unavailable, those tests are skipped (not failed).
- FastMCP stdio client tests require `fastmcp` installed.  When unavailable, those
  tests are skipped (not failed).
- This checkpoint does not test a repository-backed preparation recipe proposal
  from an MCP client. It covers bounded repository reads and proposal submission,
  without claiming the complete recipe-to-publication path.

## Test file

All tests are in `tests/test_phase6a_boundary_checkpoint.py`.  Run with:

```sh
pytest tests/test_phase6a_boundary_checkpoint.py -v
```
