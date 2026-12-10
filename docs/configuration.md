# Configuration and saved reports

An ordinary successful run writes a neutral `core-config/v1` JSON document
with `schema_version: "1.1.0"` to `<config-path>/<core-name>.json`. Its contract
is [core-config-v1.1.json](../schemas/core-config-v1.1.json). The CLI's JSON
result names that path and the report saved by the same run.

The following excerpt is from the [validated Kronos configuration](evidence/phase6-kronos-qwen4-normal-discover-config.json).
That full artifact also contains an embedded reviewed patch and its source
digests; the excerpt shows the ordinary source and frontend fields:

```json
{
  "kind": "core-config",
  "schema_version": "1.1.0",
  "config_key": "kronos",
  "name": "kronos",
  "folder": "kronos",
  "repository": "https://github.com/SonalPinto/kronos",
  "source_sets": {
    "files": ["rtl/core/kronos_types.sv", "rtl/core/kronos_core.sv"],
    "include_dirs": ["rtl/core", "riscv-tests/median"]
  },
  "elaboration": {"top": "kronos_core"},
  "tool_options": {
    "simulation": {"flags": {"verilator": ["-Wno-lint", "-Wno-fatal"]}}
  }
}
```

The excerpt shortens the actual include and flag lists; use the linked artifact
for the complete effective inputs. Kronos's `preparation.reviewed_patches`
record allows the normal CLI to reconstruct the validated patch from a pinned
pristine checkout with `--core-config` and `--scratch-root`.

| Field | Meaning |
| --- | --- |
| `config_key`, `name`, `folder`, `repository` | Core identity and repository location. |
| `source_revision` | Source Git revision when it is pinned and known. |
| `source_sets.files` | Ordered effective RTL inputs of the selected candidate. VHDL entries may be `{ "file": "...", "library": "..." }`. |
| `source_sets.include_dirs` | Selected include directories. |
| `source_sets.source_files` | Authored generator input files when established; repeated authored occurrences may be meaningful. |
| `source_sets.vhdl.default_library` | Observed default VHDL work library when applicable. |
| `source_sets.stages` | Explicit stage adjustments when separately evidenced. |
| `tool_options.simulation.defines` | Selected compile-time macros for RTL validation or simulation. |
| `tool_options.simulation.flags.<tool>` | Captured frontend flags, such as Verilator warning controls. |
| `elaboration.top` | Selected validated top module/entity. |
| `design.family`, `design.preset_id`, `design.selected_values` | Reviewed variant identity and explicitly selected values. |
| `preparation.generator`, `preparation.environment`, `preparation.reviewed_patches` | Source preparation evidence when established. |

The schema also permits fields owned by other ProcessorCI tools, including ISA,
integration wiring and ASIC/FPGA stages. Discover does not fill them merely
because they are allowed. Description and notes are authored documentation.
The selected frontend input list lives in `source_sets.files`; there is no
separate `sim_files` key in the neutral document. A broader discovered file
inventory can remain in the report without being asserted as a validated
source set.

## Report versus config

The saved [discovery report schema](../schemas/report-schema-v1.json) records
candidate order, attempted tops, source plans, exact invocations, diagnostics,
provenance and final status. Its flat 2.0 snapshots preserve investigation
details and legacy compatibility fields. A successful report can contain
failed alternatives; a failed report can contain useful candidate and source
evidence. The config describes only the published selection.

`validation_level` and invocation outcomes describe the actual frontend gate.
They do not certify runtime behavior. The report may lack a usable source pin,
tool version or generated artifact if that input was unavailable. The CLI
result's `canonical_config_path` is non-null only when this run published a
validated config.

The [pinned Ibex artifact](../published/core-config/v1/ibex.json) is a separate
reviewed publication with its own scope. Its existence does not imply that all
downstream ProcessorCI consumers have switched to neutral v1.1.
