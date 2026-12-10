# Requirements for using Discover

Discover needs Python, its Python dependencies, a source repository, and an HDL
frontend for validated output. Other tools depend on the source language and
the command you run. A missing generator or frontend produces a blocked or
failed attempt; static candidate inspection can still be useful.

## Base installation

| Requirement | When needed | Notes |
| --- | --- | --- |
| Python 3.10 or newer | All commands | The code and neutral contracts use Python 3.10 syntax. The current checks were run with Python 3.13.2. |
| [`requirements.txt`](../requirements.txt) | All commands | Install the pinned Python dependencies in a virtual environment. This file also contains development packages; it is not a minimal runtime list. |
| Git executable | Cloning and source revision checks | Use a Git checkout for `--local-repo`; keep its repository URL as the core identity. |
| Writable output directory | Discovery and validation | `--config-path` defaults to `config/`. Keep temporary and repair workspaces separate from the source checkout. |

From this repository root:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m processor_discover.cli --help
```

## HDL frontends and generated RTL

| Source or operation | Required executable | Additional requirements |
| --- | --- | --- |
| Verilog or SystemVerilog validation | `verilator` | Version and supported options must suit the selected core. |
| VHDL validation | `ghdl` | Libraries and ordered sources must be available. |
| Scala/Chisel source generation | The core's `sbt`, `mill`, or `make` recipe | Usually a compatible Java/JDK, Scala dependencies, and offline artifacts when sandboxed. `--generator-tools` can supply digest-pinned installed tools. |
| Bluespec source generation | `bsc` | The selected source preset, dependencies, and any required preparation must be available. |
| Bender or FuseSoC source manifests | The tools required by the selected repository target | The Python requirements include FuseSoC; an external Bender executable may still be needed for preparation. |
| Isolated preparation or patch execution | Linux Bubblewrap executable (`bwrap`) | The host must permit Bubblewrap namespaces and provide the required runtime files and tools. |

Check the frontends relevant to your core with `verilator --version` or
`ghdl --version`. Discover records the actual frontend invocation and version
in its report. It does not install project tools, download dependencies during
an isolated run, or infer a compatible version from an unrelated project.

Static top inspection (`python -m processor_discover.cli candidates
--local-repo DIR`) does not run a frontend or source generator. Producing a
validated config does require the applicable frontend and, for generated RTL,
the source preparation that creates that RTL.

## Optional configuration and repair features

| Feature | Additional installation |
| --- | --- |
| Selected parameter bindings, neutral migration, and repair validation | Install the sibling `processor-ci-configuration-contracts` package. |
| MCP repair server | Install `fastmcp` and the neutral contracts package; an MCP client such as OpenCode is separate from Discover. |
| Repair proposal execution | Provide a clean pinned source checkout, saved failed report, owner-only state directory, and the tools required by the proposed validation gate. Patch and parameter validation also need a separate scratch directory. Bubblewrap is needed for isolated commands. Preparation recipes remain proposal-only. |

For a local checkout of the contracts package:

```bash
python -m pip install -e /path/to/processor_ci_configuration_contracts
python -m pip install fastmcp  # Only when serving MCP tools
```

The normal discovery CLI does not start an MCP client or model. See
[commands and flags](commands.md) for invocation syntax and the [MCP guide](mcp.md)
for the repair boundary. A successful frontend check establishes lint,
compilation, or elaboration at the recorded boundary; it does not establish
behavioral correctness.
