# Phase 7E assembled compilation evidence

`effective_compilation_inputs` is an optional report v1 field for the selected
candidate. `authored` points to the selected manifest or caller VHDL source
plan. Each `jobs` entry preserves the exact captured argv and links to a
candidate invocation by `invocation_id`. Ordered source, include, define,
language and library observations stay in the report; neutral
`core-config/v1` is unchanged. `tool_defaults` stays empty until a separate
source establishes a specific tool default.

`supported` requires successful selected HDL jobs, an authored source plan,
matching ordered inputs and explained switch origins. `unsupported` means an
explicit input contradicts the selected plan. `unknown` covers unexplained
captured switches or implicit tool behavior. `unavailable` covers missing or
failed selected jobs. A failed job's argv remains visible but does not attest
to equality.

The focused Verilator Bender fixture executes `rtl/z.sv`, then `rtl/a.sv`, with
manifest includes `inc_z`, `inc_a` and defines `FIRST=1`, `SECOND=2`. The
captured job also adds `-Irtl`; that include has unknown origin, so the report
remains `unknown`. The GHDL fixture analyzes `pkg.vhd` in explicit `special`
and `top.vhd` with no `--work` flag. Its source order and explicit special
binding agree with the caller contract. The effective work library remains
unknown because it relies on an implicit default; the captured argv also
repeats `--std=08`. Neither fixture causes search paths, arbitrary flags or
consumer-specific VHDL order to be inserted into neutral v1.
