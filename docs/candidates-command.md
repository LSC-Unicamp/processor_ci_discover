# `candidates` Subcommand

## Overview

The `candidates` subcommand inspects an existing local RTL tree and produces
an ordered list of candidate top-module records.  It uses the accepted static
HDL scanner, dependency graph builder, and 3A ranking engine — no Verilator,
GHDL, generator, or manager subprocesses are invoked.

```sh
python -m processor_discover.cli candidates --local-repo PATH \
    --output-mode json|text [--top-module NAME] [--top-file PATH]
```

## Command-line options

| Option            | Required | Default  | Description                                                        |
|-------------------|----------|----------|--------------------------------------------------------------------|
| `--local-repo`    | yes      | –        | Path to the local repository to inspect.                           |
| `--top-module`    | no       | –        | Force a specific top module (added as a `requested` candidate).    |
| `--top-file`      | no       | –        | Select the source file when multiple files declare the requested top. |
| `--output-mode`   | no       | `json`   | `json` (machine-readable stdout) or `text` (human summary).        |

## Output

### JSON mode (default)

Stdout is exactly one JSON object with a version marker and ordered candidate
records:

```json
{
  "version": "1.0",
  "repo": "/absolute/path/to/repo",
  "requested_top": null,
  "candidates": [
    {
      "candidate_id": "<64-char hex SHA-256>",
      "top_module": "my_core",
      "top_file": "src/my_core.v",
      "roles": ["first_heuristic"],
      "heuristic_rank": 1,
      "status": "heuristic",
      "files": [],
      "include_dirs": ["src/include"],
      "score": 50000.0,
      "kind": "cpu_core",
      "evidence": ["declared_ports", "processor_instances:alu"],
      "confidence": "high"
    }
  ]
}
```

### Text mode

Stdout is a human-readable summary:

```
Candidates (version 1.0) from /absolute/path/to/repo
Requested top: (none)
Total candidates: 3

  #1 my_core                             heuristic    kind=cpu_core
        file: src/my_core.v
        evidence: declared_ports, processor_instances:alu
        roles: first_heuristic
        candidate_id: abcdef...

```

### Diagnostics

All diagnostic / error messages go to **stderr** only.  On success, stderr is
empty.

## Candidate record fields

| Field            | Type           | Description                                            |
|------------------|----------------|--------------------------------------------------------|
| `candidate_id`   | string (64 hex)| Deterministic SHA-256 of the normalized candidate identity. |
| `top_module`     | string         | Module name.                                           |
| `top_file`       | string or null | Source file where the module is declared (repo-relative). |
| `roles`          | string[]       | Role labels (`requested`, `first_heuristic`, `unknown`). |
| `heuristic_rank` | int            | 1-based rank (0 when unranked).                        |
| `status`         | string         | `unknown`, `requested`, or `heuristic`.                |
| `files`          | string[]       | Effective input file list (always empty for inspection). |
| `include_dirs`   | string[]       | Include dirs discovered from `include` directives.     |
| `score`          | number         | Raw ranking score (0 when unranked).                   |
| `kind`           | string         | Structural classification (`cpu_core`, `unknown`, etc.). |
| `evidence`       | string[]       | Evidence strings for the classification.               |
| `confidence`     | string         | `high`, `medium`, `low`, or `unknown`.                 |

## Behaviour

- **Duplicate declarations**: When the same module name is declared in multiple
  files, each declaration produces a separate record with a distinct
  `candidate_id` derived from the normalised top file path.
- **Requested unknown**: A top module requested via `--top-module` that does
  not exist in the repo is emitted as a visible candidate with role
  `requested` and status `requested`.
- **Empty effective inputs**: All records carry empty `files` lists, following
  the accepted 3A convention for unattempted candidates.
- **No output mutation**: No files, directories, or reports are created in the
  inspected repository.
- **No tool subprocesses**: Verilator, GHDL, Chisel, Bluespec, and all other
  tool subprocesses are never invoked, even when available.

## Exit codes

| Code | Meaning                                          |
|------|--------------------------------------------------|
| 0    | Success (candidates listed).                     |
| 2    | Input error (missing/invalid `--local-repo` path). |

## JSON schema

The output conforms to
[`schemas/candidates-list-schema-v1.json`](../schemas/candidates-list-schema-v1.json).

## Examples

```sh
# List all candidates from a local repo (JSON on stdout).
python -m processor_discover.cli candidates --local-repo ./rtl-repo

# Force a specific top module and use text output.
python -m processor_discover.cli candidates \
    --local-repo ./rtl-repo \
    --top-module my_cpu \
    --output-mode text

# Parse the JSON output for scripting.
python -m processor_discover.cli candidates --local-repo ./rtl-repo | jq '.candidates[] | .top_module'
```
