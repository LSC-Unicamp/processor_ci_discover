# ProcessorCI Discover

Discover inspects a processor source repository, proposes top modules and the RTL
sources needed to build them, runs an HDL frontend, and writes a configuration for
a validated candidate. It supports Verilog, SystemVerilog and VHDL sources, plus
source generation paths for Scala/Chisel and Bluespec projects. A successful
frontend check establishes the recorded lint, compilation or elaboration result;
it does not establish processor behavior.

The ordinary command runs deterministic discovery. Agent assistance is a
separate, optional repair workflow started from a saved failed report. Discover
does not contact an MCP server or an LLM during an ordinary run.

## Install

See the [requirements guide](docs/requirements.md) for Python, HDL frontend,
source generator, sandbox, and optional MCP prerequisites.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

Install the frontend needed for the selected HDL (`verilator` for Verilog and
SystemVerilog, `ghdl` for VHDL). Projects that generate RTL can also require
their repository's SBT, Mill, Make, BSC, Java or other tools. Discover records a
blocked or failed attempt when a required tool or preparation step is unavailable.
The neutral configuration contracts package is required for selected parameter
bindings and migration; `fastmcp` is needed only for the optional MCP server.

## Run discovery

```bash
python -m processor_discover.cli \
  --processor-url https://github.com/owner/core \
  --output-mode json --config-path generated/
```

For a local checkout, keep the repository URL as its identity and add
`--local-repo`:

```bash
python -m processor_discover.cli \
  -u https://github.com/owner/core -l /path/to/core \
  -p generated/ --output-mode json
```

On success, Discover writes `<config-path>/<core-name>.json` in neutral
`core-config/v1` format (`schema_version: "1.1.0"`). The JSON CLI result gives
the exact config and report paths. The report retains candidate rankings,
ordered inputs, frontend commands, diagnostics and provenance, including failed
candidates. The older flat 2.0 candidate snapshots remain report evidence.
The compatibility entry point `python discover_config_generator.py` invokes the
same discovery CLI.

To inspect possible tops without running a frontend:

```bash
python -m processor_discover.cli candidates --local-repo /path/to/core
```

`--top-module` supplies a guided choice when autonomous ranking misses the
intended design. `--selected-bindings`, `--variant-request`, `--define` and
generator selection options provide explicit variant inputs. Discover does not
infer an arbitrary benchmark variant from its label.

## Documentation

- [Requirements](docs/requirements.md)
- [How discovery works](docs/how-it-works.md)
- [Commands and flags](docs/commands.md)
- [Configuration and report formats](docs/configuration.md)
- [Optional MCP repair workflow](docs/mcp.md)
- [Documentation index](docs/README.md)

The [evaluation records](docs/evaluations/) and [saved evidence](docs/evidence/)
describe tested cores and known limits. They are dated observations, while the
guides above describe the current interfaces.

## License

This project is licensed under the [MIT License](LICENSE).
