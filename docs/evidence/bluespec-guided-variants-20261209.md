# Guided Bluespec variant check, 2026-12-09

Discover revision `e57ccf1eff` was evaluated against the five Bluespec source
configurations in RV-Bench revision `bc479527debe00bee704f16a86b2ae739114adad`.
The caller supplied the exact selections in
`bluespec-guided-variant-selections-20261209.json`. Discover did not infer the
RV-Bench names `minimal`, `intermediate`, or `maximum`. Each run exported a clean
source revision, disabled MCP and agent fallback, generated RTL with BSC 2026.01,
and linted the selected RTL with Verilator 5.054. The complete reports, commands,
configs, and logs are in
`/home/gabcro/orca/evaluations/discover-bluespec/guided-variants-e57ccf1-20261209`.

| Config | BSC defines | BSC package paths | Generated RTL files | Closure digest prefix | Result |
| --- | ---: | ---: | ---: | --- | --- |
| flute_minimal | 10 | 13 | 12 | `02658512d36cad09` | guided `mkCore` validated |
| flute_intermediate | 12 | 13 | 13 | `4b1d46f1b54acde2` | guided `mkCore` validated |
| flute_maximum | 19 | 13 | 27 | `5c6f30f12672c822` | guided `mkCore` validated |
| piccolo_minimal | 8 | 12 | 12 | `4c8b54586c25ac10` | guided `mkCore` validated |
| piccolo_intermediate | 11 | 12 | 13 | `191508dfced3f14d` | guided `mkCore` validated |

For each case, the report's successful BSC argv contains exactly the caller's
ordered defines and package paths; the report's source parameter values and the
neutral config's selected values match the explicit source values. Flute maximum
uses a SHA-pinned disposable source edit for `BTB_Num_Sets=1024`,
`RAS_Capacity=32`, and `TLB0_Size=32`, plus two sandboxed invocations of the
source-owned cache generator for `KB_per_Cache=16` and `Ways_per_CSet=4`.
Its report preserves these actions and the generated RTL digests. The four other
selections require no source edits.

All five generated closures differ by digest. A matching top and passing
Verilator lint establish compilation of the selected RTL; they do not establish
behavioral correctness or byte equality with RV-Bench's generated artifacts.
The Flute source-value recipe is pinned to the reviewed upstream source bytes and
rejects changed inputs. A neutral consumer that regenerates Flute maximum from a
fresh source tree must replay the report's source edits and cache generation as
well as its recorded BSC command; the neutral generator command alone does not
encode those earlier preparation actions.
