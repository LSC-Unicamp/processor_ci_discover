# Ibex Wrapper compilation source publication

The [CFG-02 closure decision](/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/docs/cfg02-discover-wrapper-closure-2026-12-14.md)
qualifies the exact reviewed Discover and Wrapper consumer profiles. Inspector,
NTV and Perf migration is deferred. This publication remains scoped to the
pinned Ibex `wrapper_validation` stage; it does not approve the separate
all-consumer publisher route.

Discover's `processor_discover.reporting.wrapper_source_publication` publishes
the selected Ibex `wrapper_validation` stage to
`published/core-config/wrapper/v1/ibex.json`. The earlier
`published/core-config/v1/ibex.json` is a pinned RV-Bench lint artifact and
remains unchanged.

Run the publisher on the pinned Ibex checkout:

```sh
python -m processor_discover.reporting.wrapper_source_publication \
  --source-root /path/to/ibex
```

The publisher checks the source revision and original config bytes, runs
Verilator preprocessing on the 58 base RTL files using the five configured
include paths and checkout root, and uses Discover's module dependency scan
to verify the 65 selected source paths. It publishes the reviewed compilation
order from `docs/evidence/cfg02-ibex/wrapper-prepared-source-order.json` only
when that order is a unique, exact match to the discovered set. The new
neutral document records the 65-file `wrapper_validation` stage, effective
root include path, `PIPELINED_WISHBONE` define, and selected Wrapper runtime
policy. Wrapper can consume that resolved stage directly during generation.

The selected publication on source revision
`19592a1fc7ba7e85427906cd4d86b8356b91a45d` produced 65 files from
the 58-file base. Its ordered path-list SHA-256 is
`c4582deee14c2e0cc5fb1c2edff15cced03136209fee954667c156aa8b88e917`;
the published JSON SHA-256 is
`abf1559d35ea892f6723ffc17fb4e58df56b5cc8f2e5e32674503d0281254a85`.
The previously published lint stage and its historical evidence are retained
in the separate original document.
