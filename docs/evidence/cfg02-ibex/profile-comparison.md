# CFG-02 Ibex final command comparison

The opt-in `legacy_input.profile = "rv_bench_rtl_validation"` uses the pinned config byte digest and clean source revision recorded in [the capture](profile-comparison.json). Discover saved a schema-valid [candidate report](profile-report.json) from its bounded Verilator runner. RV-Bench's `_validate_with_verilator` ran through an instrumented `_run_command` boundary that captured the command and then called the original function. Both used the same disposable checkout and Verilator 5.054.

`CoreConfig.all_files` and Discover's reviewed simulation source stage selected the same eight ordered files. The captured commands and cwd are exactly equal, with no normalization. Both commands succeeded. The profile applies the native function's fixed warning suppressions only on this explicit path, uses absolute source paths, and omits `simulation_extra_flags` because the native RTL validation boundary does so. The ordinary `legacy_input` candidate remains separate.

The comparison establishes equality for this pinned Ibex config, revision, tool version, and local checkout. It does not establish equality for other cores or tool versions.
