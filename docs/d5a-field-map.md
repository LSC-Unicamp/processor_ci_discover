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

## 5A-2 semantic projection checkpoint (2026-11-30)

The adapter now snapshots config-derived ordered jobs for Wrapper, Inspector,
NTV source selection, Perf ASIC/FPGA branches, and RV-Bench. These rows retain
source order, separate validation and simulation flags, top, includes, named
parameters, and raw omission/null/presence. They are pre-execution inputs;
generated Makefiles, elaborated HDL, tool-specific argv, and NTV bundles need
independent evidence. The consumer snapshots are built from the same raw input
and are **not** compared to an independent neutral or executed consumer job.
Per-case `equal` means only the original 23 native/neutral fields matched;
the runner's top-level status is `blocked` while these inputs remain unresolved.

The single all-202 checkpoint command was:

`python -m processor_discover.compatibility.compare_pinned --corpus /home/gabcro/Code/Processor_CI/RV-Bench/config/cores --neutral-src /home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src --baseline /home/gabcro/Code/Processor_CI/coordination/cfg02-legacy-baseline-v1.json > /tmp/d5a-all-202.json`

Result: 202 selected; 200 projection-equal; two blocked. `NOEL-V` and `ReonV`
both raise `unsupported_legacy_entry at $.files: Wrapper source selection
expects path strings` in the accepted neutral adapter because their `files`
contain library-tagged objects. No differences were marked intentional. Main's
later library-object decision reviewed these as Wrapper-specific blockers;
remaining effective differences still require review. Final Wrapper validation
argv, Inspector generated Makefile/argv, NTV bundle, Perf synthesis argv, and
RV-Bench frontend argv remain blockers for 5A acceptance. Schema 2.0 and
partner repos are unchanged.

## Independent current-consumer call boundaries (2026-11-30)

Main's `coordination/discover-phase5a-library-object-decision.md` has now
reviewed NOEL-V and ReonV as Wrapper-specific `unsupported_legacy_entry`
blockers. Their raw ordered `{file,library}` entries remain intact for
RV-Bench. The 200 equal cases cover bounded neutral/native fields only.

The following read-only partner tests exercise actual consumer code. `Equal`
applies only to named fixture inputs at the captured stage; it does not mean
that the corresponding pinned config has an equal final job. No effective
input difference was reviewed as an intentional migration change.

| Consumer and evidence | Captured effective input and disposition | Gap |
| --- | --- | --- |
| Wrapper `wrapper-foundation/tests/test_main_vhdl_call_capture.py`, `test_pinned_neorv32_library_gate.py`; `PYTHONPATH=. python -m pytest -q tests/test_main_vhdl_call_capture.py tests/test_pinned_neorv32_library_gate.py` (4 passed) | Pinned neorv32 `main._build_wrapper` passes 20 ordered resolved `files`, empty simulation flags, `second_memory=True`, `is_vhdl=True`, `vhdl_work_library=neorv32`, and no generic argument to `simulate_to_check`. Mocked final GHDL `-i --std=08 --work=neorv32` receives those 20 paths in order; harness `-i/-m/-r` uses `work`. **Equal** to pinned selected paths/work library at this stage. Executable gate rejects missing `HART_ID` and `NUM_HW_TRIGGERS` before final simulation and runs a disposable overlay with explicit choices. A separate generic fixture captures `-frelaxed-rules` and `WIDTH/ENABLE` in the generated entity. | Mocked argv covers one pinned config; NOEL-V/ReonV final Wrapper jobs are **consumer-specific blocked**. The CFG-02 five-case capture is pre-discovery only. |
| Inspector `processor_ci_inspector/tests/test_native_vhdl_makefile.py`, `test_named_parameters.py`; `python -m pytest -q tests/test_native_vhdl_makefile.py tests/test_named_parameters.py` (passed) | A fixture emits `SIM = nvc`, `EXTRA_ARGS = --std=2008`, and drops `-fsynopsys`. A library-object fixture emits `VHDL_LIB_ORDER = grlib gaisler` for `93c` and rejects incomplete order. Mocked GHDL elaborate/synthesize calls place `-gRV32E=true` before `core_top`. These are **equal** to their fixture inputs, with the flag translation an observed consumer behavior. | Pinned current-core Makefile and final simulator argv **unavailable**; fixture results do not establish full null/default precedence. |
| NTV `RV-Bench/tests/test_ntv_bundle.py`, `test_models.py`; `PYTHONPATH=src python -m pytest -q tests/test_models.py tests/test_ntv_bundle.py tests/test_synthesis_vhdl_converter.py` (19 passed) | Executable tests establish work/overlay Makefile and register-file precedence, curated native VHDL Makefile choice, and explicit missing/ambiguous bundle errors. `CoreConfig.all_files` selects truthy `sim_files` else `files` and converts library objects to ordered paths. **Equal** for those fixture selection rules. | Pinned NTV prepared bundle and frontend argv **unavailable**. The config-derived `ntv_source_job` is not a final-job capture. |
| Perf `processor_ci_perf/tests/test_rvbench_contract.py`; `python -m pytest -q tests/test_rvbench_contract.py` (30 passed) | Executable generated-file assertions cover ASIC filelist and `DEPTH=16` top parameter; FPGA Tcl retains `/src/a.sv`, `/src/b.sv` order, `top=core`, includes, defines, and named `chparam`/`-G` parameters. **Equal** to fixture inputs at generated-job stage. | Pinned ASIC/FPGA generated jobs and synthesis subprocess argv **unavailable**. |
| RV-Bench native GHDL `src/rv_bench/builtin_tools/synthesis/vhdl.py:107-145`; direct `PYTHONPATH=src python` mocked `convert_vhdl_to_verilog` call | **Executable fixture capture:** ordered `pkg.vhd` then `cpu.vhd` produced `ghdl -a --std=08 --work=grlib ... pkg.vhd`, then `ghdl -a --std=08 --work=cpu ... cpu.vhd`; synthesis used `ghdl --synth --out=verilog --std=08 --work=cpu ... top`. This is **equal** to the synthetic raw ordered path-library pairs. Existing `tests/test_named_core_parameters.py:test_synthesis_respects_declared_vhdl_libraries` statically asserts the reverse order fixture. | Named-parameter module **unavailable** locally: collection failed because `elftools` is missing. Pinned NOEL-V/ReonV actual GHDL argv **unavailable**. |

The two reviewed Wrapper object entries cannot produce its job. The fixture
results do not extend the 200 bounded equal projections to full consumer
effective inputs; main's later closure decision does not require final argv
for all 202 cases.

## 5A-2 corrected read-site rule audit (2026-11-30)

Commit `65d9a1f`'s 20,804 purported equal consumer rows were invalid: most
compared a projection of raw input with the same projection of
`LegacyCoreDocument.raw`, a JSON copy of that input. The corrected
machine-readable reviewed report is `/tmp/d5a-reviewed-202.json`,
produced by `compare_pinned` with the pinned all-202 command above. It records
1,808 equal rows supported by independent neutral methods, 3,442 unavailable
consumer-field rows, and two reviewed Wrapper source blockers. Case totals are
200 partial and two blocked (NOEL-V, ReonV); the 200 are **not**
full per-consumer effective-job equivalence. No intentional migration change
was asserted.

Every `consumer_fields` row now states its native read site, evidence kind,
neutral value if supported, and a reason. Native Wrapper default-mode
`selected_rtl`, `selected_top`, combined conditional `simulation_flags`,
`generic_map`, and `include_dirs` are checked against the accepted shadow
`wrapper_pre_discovery` API, anchored by the neorv32 actual call-boundary
capture above. Wrapper override mode and generated HDL are unavailable.
RV-Bench `CoreConfig.files`, `all_files`, `source_files`, and `two_memory` are
checked against neutral `rtl_paths`, `authored_source_paths`, and
`compatibility_value`; the accepted ordered GHDL library capture anchors the
object case. Native diagnostics `build_core_inputs` sources/flags/generic map
retain ordered objects and flags, but have no independent neutral diagnostics
projection; those rows are unavailable beyond their native rule.

Inspector `src/config.py:67-72` mutates `files` under truthy
`prefer_sim_files` or missing `files`, while explicit null and empty lists
remain distinct. The neutral API has no Inspector normalization or prepared
Makefile projection; native read-site rows are unavailable and the accepted
Inspector Makefile/generic captures above remain representative only. NTV
`bundle.py:35-36` uses `prefer_sim_files` for native VHDL wrapper detection;
`CoreConfig.all_files` separately uses truthy `sim_files`. Its bundle and
frontend stages are unavailable despite the fixture capture above. Perf
`main.py:208,223-239` starts top from CLI or `processorci_top`, optionally
uses the config override, and can force `fpga_top`; without a selected mode
and CLI input, its effective top and generated ASIC/FPGA jobs are unavailable.
No final compiler argv is claimed outside the representative captures above.
The `elftools`-dependent RV-Bench test collection remains unavailable. The
neutral API cannot independently establish these missing consumer semantics,
so this audit does not close Phase 5A or authorize migration/publication.

## 5A accepted neutral consumer API checkpoint (2026-11-30)

This comparator imports the accepted pure `inspector_inputs`, `ntv_inputs`,
`perf_inputs`, and `rvbench_diagnostic_inputs` APIs. Its native values follow
Inspector `config.py` normalization and the separate `simulate.py` reread;
NTV `bundle.py` VHDL detection and `CoreConfig.all_files`; Perf's explicit
`mode=asic/fpga, cli_top=None, use_config=True, running_from_rvbench=False,
use_pci_wrapper=False` config override branch; and RV-Bench diagnostics source
exclusion, ordered flags, work library and generic map. The Perf rows compare
that named branch only. They do not infer an actual CLI top, mode, wrapper
choice, CLI parameters or generated job from a pinned config. Representative
branch assertions in `tests/test_d5a_consumer_compare.py` cover Inspector's
different normalized/reread lists and NTV's ordered library objects.

Read-only pinned checkpoint:
`python -m processor_discover.compatibility.compare_pinned --corpus /home/gabcro/Code/Processor_CI/RV-Bench/config/cores --neutral-src /home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src --baseline /home/gabcro/Code/Processor_CI/coordination/cfg02-legacy-baseline-v1.json > /tmp/d5a-neutral-compare-202.json`.
All 202 digests matched in the worker checkpoint before High's omission
correction. That report has 7,464 equal consumer rows, 1,826
unavailable rows, and two reviewed Wrapper `selected_rtl` blockers (NOEL-V,
ReonV). Cases: 200 partial and two blocked. There are zero new compared
config-driven differences and zero intentional changes. The original bounded
comparison contributes 4,600 equal rows on the 200 non-object cases.

Inspector's `rvbench_verilog_top_params` field is omitted in all 202 pinned
configs. Its actual `cocotb_makefile_creator.py:168` `config.get()` read takes
the no-parameter branch, and the approved neutral legacy `field_state()`
independently retains the omission. High's narrow correction compares that
omission for this corpus; a present or null value remains unavailable until
an approved effective parameter projection exists. The reviewed
`/tmp/d5a-final-202.json` checkpoint has 7,666 supported equal rows, 1,624
runtime/caller-dependent unavailable rows, 200 partial cases and two reviewed
Wrapper blockers, with no config-driven unavailable row or new difference.
The remaining unavailable rows cover Wrapper override HDL
mode, Inspector prepared Makefile and argv, NTV wrapper directory and bundle,
Perf caller CLI top parameters and generated ASIC/FPGA jobs, and RV-Bench
filesystem filtered sources, normalized flags and frontend argv. Those stages
need caller context, preparation, filesystem inspection or runtime tools.
The NOEL-V/ReonV objects retain ordered `{file,library}` entries and remain
Wrapper-specific blockers; their RV-Bench diagnostic rows compare equal.
Under main's Phase 5A unavailable-field decision, the original read-only
comparison is closed with these explicit limits. This does not approve major
config migration, production publication or all-consumer compatibility.
