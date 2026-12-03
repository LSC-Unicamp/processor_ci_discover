# Opt-in assembled parameter sweeps

Use the existing independent variant runner with an authored sweep request:

```sh
python -m processor_discover.cli -u https://example.invalid/cpu \
  -l /path/to/cpu -p /path/to/config --output-mode json \
  --variant-request sweep.json --max-variants 2
```

The request has one complete selection per array entry. It does not expand
parameter axes or insert catalog defaults:

```json
{
  "schema_version": "1.0",
  "sweep": {
    "family": "cpu",
    "top_module": "Cpu",
    "catalog": {
      "parameters": [{
        "name": "WIDTH", "type": "int", "default": 8,
        "application": {"kind": "verilog_top_param", "target": "WIDTH"}
      }]
    },
    "selections": [
      {"preset_id": "narrow", "selected_values": {"WIDTH": 8}},
      {"choices": [{"name": "WIDTH", "value": 16}]},
      {"selected_values": {"WIDTH": 32}}
    ]
  }
}
```

`top_file` and `dependency_target` may be added to `sweep` to select the same
file or target for every attempt. The planner validates every selection before
repository preparation, deduplicates equal typed value maps in declared order,
then schedules at most the positive cap. JSON output lists the attempted
`variants`, explicit `untried` identities and zero-based `duplicate_indices`.
Each attempt has its own report and publishes neutral v1 only after independent
validation. Ordinary variant requests and single-core CLI output retain their
existing behavior.

The selected binding must be supported by the neutral contract available on
`PYTHONPATH`. Private generator recipe choices are projected and recorded as
blocked because this route has no reviewed adapter to apply them; they do not
publish a config. The catalog's `default` fields remain proposals only.
