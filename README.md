# ProcessorCI Discover

ProcessorCI Discover generates ProcessorCI configuration files from processor
repositories. It analyzes HDL source trees, selects candidate top modules, and
emits JSON configuration data that can be used by the rest of the ProcessorCI
suite.

The canonical config written after a successful run uses neutral
`core-config/v1` (`schema_version: "1.0.0"`). Discovery reports and candidate
snapshots retain the flat 2.0 evidence format. The neutral output has not yet
been adopted by all downstream consumers. See the
[field mapping](docs/neutral-v1-default-output.md).

This repository is the standalone home for the config-discovery tool that was
originally part of `processor_ci/config_generator.py`.

## Selected build bindings

Discovery accepts an opt-in `--selected-bindings path.json` alongside an explicit
`--top-module`. The JSON object has `family`, `catalog`, and `selected_values`:

```json
{
  "family": "my_family",
  "catalog": {"parameters": [{"name": "WIDTH", "type": "int", "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]},
  "selected_values": {"WIDTH": 32}
}
```

The caller supplies the existing family catalog unchanged. Only chosen values
are projected; declaration defaults are never inferred. Verilog top parameters
are passed as ordered `-G` arguments and VHDL generics to GHDL's zero-time
elaboration run. Selected values and catalog digest enter candidate identity.
Invalid selections fail before repository preparation. This opt-in path requires
`processor_ci_configuration_contracts` to be importable (for a sibling source
checkout, add its `src` directory to `PYTHONPATH`). Private recipe selections
fail until a generator adapter is available.

## Repository Layout

```text
processor_discover/          Canonical Python package
processor_discover/core/     Config generation pipeline and shared helpers
processor_discover/lang/     Chisel and Bluespec support helpers
processor_discover/runners/  Verilator/GHDL runner integrations
processor_discover/utils/    Logging, runtime, and locking helpers
tests/                       Smoke and behavior tests
discover_config_generator.py Compatibility wrapper around the package CLI
schemas/                     JSON Schema definitions for discovery reports
docs/                        Maintenance notes
requirements.txt             Python dependencies
requirements-dev.txt         Test-only dependencies (jsonschema)
```

## Installation

```bash
git clone https://github.com/LSC-Unicamp/processor_ci_discover.git
cd processor_ci_discover
python3 -m venv env
. env/bin/activate
pip install -r requirements.txt
```

Some discovery paths use external HDL tools such as Verilator or GHDL.

For development and schema validation:

```bash
pip install -r requirements-dev.txt
```

## Quick Start

Generate a config from a remote repository:

```bash
python -m processor_discover.cli \
  -u https://github.com/<org>/<repo> \
  -p config/
```

Use the compatibility wrapper:

```bash
python discover_config_generator.py \
  -u https://github.com/<org>/<repo> \
  -p config/
```

Use a local checkout to skip cloning:

```bash
python -m processor_discover.cli \
  -u https://github.com/<org>/<repo> \
  -l /path/to/local/repo \
  -p generated-configs/
```

## Common Options

- `-u`, `--processor-url`: processor repository URL. Required.
- `-p`, `--config-path`: output config directory. Defaults to `config/`.
- `-l`, `--local-repo`: local checkout to analyze instead of cloning.
- `-t`, `--top-module`: preferred top module to try before heuristics.
- `--top-file`: source file to use when multiple files declare the requested top module.
- `--dependency-target`: dependency-manager target (e.g. a Bender target).
- `--max-candidates`: maximum number of distinct candidates to try (default: 3).
- `-g`, `--plot-graph`: generate a dependency graph plot.
- `-a`, `--add-to-config`: update a central config file as well.

## Programmatic Use

```python
from processor_discover.core.config_generator import generate_processor_config

config = generate_processor_config(
    url="https://github.com/<org>/<repo>",
    config_path="config/",
    local_repo="/path/to/local/repo",
    top_module_override="<top_module_name>",
    max_candidates=3,
)
```

## Development

Run tests with:

```bash
pytest
```

### Schema validation

The discovery report is validated against a JSON Schema draft-07 definition
stored in ``schemas/report-schema-v1.json``.  The ``jsonschema`` library is a
test-only dependency — install it separately:

```bash
pip install -r requirements-dev.txt
```

Then run the full test suite to exercise schema validation:

```bash
pytest tests/test_phase2a.py -v
```

Three test classes are relevant:

* ``TestJsonSchemaValidation`` — hand-crafted minimal payloads against the schema.
* ``TestGeneratedReportValidation`` — an actual ``DiscoveryReport`` serialised to disk.
* ``TestComputeCandidateIdPathNormalization`` — cross-root determinism and build-context stability.

Run CLI help checks with:

```bash
python -m processor_discover.cli --help
python discover_config_generator.py --help
```

Keep `processor_discover/` as the canonical implementation. Root-level scripts
should remain compatibility wrappers unless a migration plan says otherwise.
See [docs/README.md](docs/README.md) for layout notes.

## Contributing

Issues and pull requests are welcome. Include a small repository fixture or test
case when changing top-module selection, HDL parsing, or config output shape.

## License

This project is licensed under the [MIT License](LICENSE).
