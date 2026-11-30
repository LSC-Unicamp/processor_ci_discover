# D5-A field disposition, 5A-1 checkpoint

The comparator in `processor_discover/compatibility` reads flat schema 2.0
configs and the accepted neutral **legacy shadow** package. It does not
construct or accept `core-config/v1` jobs. `equal` applies only to the named
projection; every detected difference is a `blocker` pending CFG-02 review.
No difference is automatically an intentional change. Missing config or
neutral module is explicitly `skipped` or `blocked`.

| Consumer and read site | Effective input / precedence | 5A-1 disposition |
| --- | --- | --- |
| RV-Bench `CoreConfig`, neutral pinned baseline | `files` normal; truthy `sim_files` else `files` simulation; authored `source_files` separate | Compared in order for bounded keys; full 202 remains open |
| Wrapper `main.py:201-204,341,374-375` | truthy `files`, then `sim_files`; `top_module` defaults to processor; VHDL dependent `extra_flags` plus simulation flags; `generic_map` | Pre-discovery projection compared; final validation argv open |
| Inspector `src/config.py:67-70`, `src/simulate.py:95-97`, `src/main.py:212-215` | `prefer_sim_files` can replace `files`; top defaults to CPU; flags and `rvbench_vhdl_generics` read separately | Field states captured; prepared job and argv unresolved blocker |
| NTV `RV-Bench/src/rv_bench/integrations/ntv/bundle.py:35-36` | preferred `sim_files`, fallback `files`; later bundle construction | Bundle and frontend parameters unresolved blocker |
| Perf `main.py:223-234` | `files`, includes and top for ASIC/FPGA branches; branch defaults differ | ASIC/FPGA effective jobs unresolved blocker |
| RV-Bench diagnostics `wrappers.py:200-239,363,384,421` | simulation sources, ordered flags, two-memory and generic map | Frontend argv and topology interpretation unresolved blocker |

The bounded adapter compares ordered `normal_rtl`, `simulation_rtl`,
`authored_sources`, Wrapper selected RTL, top, flags, includes and generic map;
it also compares effective `march` and `two_memory` compatibility defaults.
For `files`, `sim_files`, `source_files`, `top_module`, both flag lists,
`include_dirs`, `generic_map`, `march`, `two_memory`, `prefer_sim_files`, and
`rvbench_vhdl_generics`, it separately compares raw `omitted`, `null`, and
`present` states. Object key formatting and whitespace are immaterial; list
order is material. Null is never made equal to omission by the state check,
even if a consumer applies the same fallback to both. Explicit empty arrays
remain present and may affect precedence.

The accepted neutral package's three existing pinned scripts prove only its
own legacy shadow baseline (202), parameter catalog subset (28 configs), and
Wrapper pre-discovery capture (five configs). Their evidence cannot substitute
for the cross-consumer final job comparison. Remaining 5A-2 work is all 202
cases, consumer-specific effective jobs and argv, missing corpus/tool cases,
and reviewed CFG-02 dispositions for each resulting difference. Flat schema
2.0 remains unchanged and no migration is proposed here.

Checkpoint command: `python -m processor_discover.compatibility.compare_pinned
--corpus /home/gabcro/Code/Processor_CI/RV-Bench/config/cores
--neutral-src /home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src
--baseline /home/gabcro/Code/Processor_CI/coordination/cfg02-legacy-baseline-v1.json
ibex neorv32`. Both pinned digests matched; each case had 23 equal bounded
fields/states and zero differences. No 202-case run was made at this checkpoint.
