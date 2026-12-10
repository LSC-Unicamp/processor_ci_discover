# Saved Qwen4 VeeR recipe: trusted MCP validation

This follow-up replays the exact Qwen4-authored proposal accepted in the
[initial MCP check](phase6-qwen4-mcp-evaluation-20261209.md). Qwen4 was not
asked to generate a new proposal in this run. The parent is the ordinary
failed Discover report for the clean VeeR EH1 checkout at
`d04b1c7ae675a63dc4307cacfd10547ec937b928`.

| Evidence | Value |
| --- | --- |
| Failed parent report ID | `42b687d21c9e56e9622f9a9afad134129b350222f8cc1b6ef053da23f04db6c9` |
| Qwen4 proposal digest | `3b5add7550cd49a9b6477c15dc00e61cbd4885ad73913959d5e10b3a077ff169` |
| MCP replay result ID | `e6774f3bca3524e639f464995ebbd6ccd1f549af4862479884c27ed70388288a` |
| Neutral config SHA-256 | `8cc6dc07f0c6e26a819108d796604f388ba224f7e8bfcf0a2e87d2b4c4a24f27` |
| Saved result SHA-256 | `e0ed1ba6e38649e3442abc22f1aa056d2bd7495354ca898b6194c436f6abdf58` |
| Frontend | Verilator 5.054, RTL lint exit 0 |

The proposal names repository script `configs/veer.config`, the default
target, and the Makefile's `-set iccm_enable` selection. The trusted producer
accepts only that exact source-evidenced form or its existing canonical
default form. It maps the repository paths and environment to fixed sandbox
paths without passing agent text to a shell. Host-owned Perl dependencies are
mounted read-only; Bubblewrap denies network access and source writes.

The source-backed script produced eight verified artifacts. The runner read
the repository's ordered `veer.core` lint target, assembled a separate 47-file
prepared input closure, and generated a neutral core-config/v1.1 document.
`load_core` and `resolve_core_sources(stage="validation")` resolved its 44
ordered RTL operands and `generated`, `design/include` include directories.
The config records top `veer_wrapper` and the selected value
`iccm_enable=true`. A real Verilator lint of those exact prepared inputs
exited 0. The original checkout stayed clean.

A fresh FastMCP stdio server then processed the saved proposal through
`propose_repair`, `validate_repair`, and `repair_result`; each returned
`accepted`, `validated`, and `validated`, respectively. The output is under
`/home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/mcp-replay-state/`.
The [neutral config](/home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/mcp-replay-state/3b5add7550cd49a9b6477c15dc00e61cbd4885ad73913959d5e10b3a077ff169-recipe/config.json),
[result report](/home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/mcp-replay-state/3b5add7550cd49a9b6477c15dc00e61cbd4885ad73913959d5e10b3a077ff169-recipe/result.json),
and adjacent `prepared/` tree are retained there. A repeated `repair_result`
reads saved evidence without rerunning the generator.

This is a **validated new RTL candidate**, not equality with the failed
parent's selected `veer` candidate. The source-owned lint target is
`veer_wrapper` and its prepared closure is larger. The result does not prove
simulation behavior, interface compatibility, or ASIC synthesis, and it does
not publish or switch a production core configuration. The repository-only
profile is deliberately narrow; other MCP preparation recipes and tool
requirements still need their own trusted runner integration.

Focused checks: `python -m pytest -q tests/test_phase6_veer_mcp_runner.py
tests/test_phase6_recipe_producer.py tests/test_repair_cli_mcp.py
tests/test_phase6_recipe_candidate.py` passed 73 tests, including a real
Verilator neutral-config fixture, idempotent result reading, rejected
unreviewed recipe text, and prepared-input tamper detection.
