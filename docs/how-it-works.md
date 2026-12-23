# How Discover works

Discover starts with a repository URL or an existing local checkout. A local
checkout skips cloning; the URL remains the configuration's repository identity.
The ordinary path uses source files, manifests and installed tools without an
agent or MCP server.

1. **Inspect sources.** Discover finds HDL declarations and repository source
   manifests, including supported Bender and FuseSoC selections. Scala/Chisel
   and Bluespec paths first need generated RTL. Tool and preparation failures
   are recorded rather than treated as validated sources.
2. **Rank top candidates.** Source roles and module relationships inform the
   ordering. `candidates` shows static proposals without compilation. The
   default run tries a bounded number of candidates; `--top-module` tries a
   requested top first while retaining fallback candidates.
3. **Plan the build inputs.** Discover selects an ordered source closure,
   include directories, observed VHDL libraries and supported frontend
   options. Explicit dependency targets, defines and parameter selections can
   change the effective inputs. A source file being present in the repository
   does not by itself mean it belongs in the validated core.
4. **Validate candidates.** Verilog and SystemVerilog use Verilator; VHDL uses
   GHDL. The saved report records the actual invocations, outcomes and
   diagnostics. A frontend pass is a lint, compile or elaboration result at
   the recorded boundary, not a behavioral simulation result.
5. **Publish the successful selection.** The canonical JSON contains the
   validated top, ordered effective RTL inputs and supported options. The
   report retains all attempted candidates and flat 2.0 snapshots, including
   unsuccessful paths. Only evidenced values are promoted into the neutral
   document.

`--selected-bindings` supplies typed parameter values from a caller's catalog.
The opt-in `--variant-request` route runs ordered selections independently and
retains their separate reports. Search proposals can explore nearby values,
but a value is only validated when its actual frontend attempt succeeds. A
declared parameter or catalog default is not proof of an arbitrary requested
processor variant.

If source generation, repository preparation or a patch is needed, the report
shows the blocked or failed gate. The [repair workflow](mcp.md) can submit one
pinned proposal for trusted revalidation. Its optional MCP server exposes only
bounded report and repository evidence to an agent; Discover itself applies
and checks any accepted action.

When FuseSoC is absent, one plain CAPI 2 `default` target may still publish:
its manifest must statically select one existing Verilog source, no target
tool, generator, dependency, include or define may be required, and the
executed frontend must validate that exact file. The report retains the
unavailable FuseSoC attempt, the selected manifest closure and frontend argv.
The neutral simulation options retain any defines present in that successful
frontend argv, including Discover's documented legacy defaults; the report
keeps their origin distinct from authored manifest defines.
The candidate's `source_sets.status` remains `proposed`: its CFG-02
effective-job comparison across consumers is a separate review, and this
frontend result does not claim that comparison or runtime behavior.

## Scope of the result

- Discover owns selected top, effective source closure, includes, stage defines
  and frontend flags, selected HDL bindings, and the validation report.
- VHDL source order and per-file libraries are preserved when known.
- The neutral core may omit license, ISA, integration wiring, target-specific
  ASIC/FPGA settings or preparation policy. Absence means Discover did not
  establish those values.
- Successful lint or elaboration does not prove functional equivalence to a
  reference core or successful simulation of a workload.

The [configuration guide](configuration.md) describes the output fields and
the [evaluation records](evaluations/) show observed coverage by language.

The implementation follows the same flow: `sources/` inspects and orders
inputs, `generation/` prepares generated RTL, `search/` handles explicit
variants and parameter search, `runners/` invokes frontends, and `reporting/`
writes configs and reports. `core/config_generator.py` coordinates those
steps. Optional assistance lives in `repair/`; ordinary discovery does not
load an MCP client.
