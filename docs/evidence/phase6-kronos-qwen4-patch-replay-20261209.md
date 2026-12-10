# Kronos Qwen4 MCP patch replay (2026-12-09)

## Scope and pins

Discover revision `cbbb2e5` contains the two focused changes tested here: `2e5a9ed` scopes Phase 6D replay digest maps to touched paths, matching Phase 6E preflight, and `cbbb2e5` exposes a bounded, redacted raw invocation diagnostic when the saved report has no stdout/stderr excerpts. The latter was prompted by the first Qwen4 attempt reading 14 files without ever seeing the two Verilator errors. Focused checks passed: 70 Phase 6D/6E tests and 78 repair CLI/preflight tests, including real Verilator replay with an unrelated tracked source file. No full regression suite was run.

The selected core is Kronos at clean upstream revision `13678d47ccae4f889690ec1e0ba648299c7027d8`; the correct repository URL is `https://github.com/SonalPinto/kronos`. A disposable, guided one-invocation failed parent report was rebuilt with that URL and a verified Discover-format identity, ID `094b4e6e95f681c30e4fa454b674f1e8b82f93d50fb386beafc3eda2ceaf6d72`. Its real Verilator 5.054 lint invocation fails on two streaming concatenations in `rtl/core/kronos_alu.sv`. The ordinary Discover failed report contains multiple invocations and remains outside Phase 6D's exact replay gate. The Qwen4 agent received only the selected core checkout and failed report through MCP, with no RV-Bench config, benchmark patch, or host-authored patch in its prompt.

The private local OpenCode 2.4.6 client used `ic-qwen4/qwen4-35b-a3b`, a 131072-token context, and thinking disabled. Its connected `discover_repair` FastMCP stdio server was bound to the pinned source, report, private state and scratch directories. A first 300-second run, before the diagnostic exposure fix, made 17 MCP reads but no proposal. The corrected 300-second run read the report, candidate, invocation and implicated ALU source. OpenCode's in-memory `execute` tool was used to construct the diff and JSON string; it did not supply another source or modify the checkout. The model produced the schema-valid [proposal](phase6-kronos-qwen4-patch-proposal.json), whose diff SHA-256 is `aa5d40de2aa774e7bb1dbef26f77d69339dd603da0ce564cbf4359d057f5c56a`.

The client timed out while the OpenCode server was finishing. The MCP state then held the exact model-authored proposal, digest `7110f70a5e628b3ab7e4ef4f7f52ff91f3ed8d6a6d7c53079f91155abcf521cc`; its saved JSON is identical to the model's generated document. A 95-second continuation attempted `propose_repair`, received `File exists` for that digest, then called `validate_repair` and `repair_result` with the same document. Both returned `validated`. The trusted replay report ID is `f0d248142f81e4bb0ca295dc597021a9eef3afd1e2fe738730a786212182ef74`, with Verilator exit code 0 and before/after digest maps keyed only by `rtl/core/kronos_alu.sv`. The pristine source checkout remained clean. The proposal, replay and raw client event streams are retained under `/home/gabcro/orca/evaluations/discover-mcp-kronos-qwen4-20261209-v2/`.

Phase 6E preflight now passes the digest checks and reaches its intended policy refusal: `behavior patch blocked: missing reviewer approval`. No production patch or config was published.

## Discover result

The model patch was applied to a disposable clone of the pinned checkout. The patched file's SHA-256 equals the trusted replay's `after_sha256`, and it is the only changed path. The ordinary Discover CLI was run **without MCP and without a supplied top** against both pristine and patched trees using the same revision, URL, candidate cap 6 and 90-second validation budget.

| Source state | Discover outcome | Selected top | Neutral config |
| --- | --- | --- | --- |
| Pristine pinned checkout | `no_success` | none; `kronos_core` candidate failed | none |
| Qwen4-patched disposable checkout | `validated`, compilation success | `kronos_core` | [disposable neutral v1.1](phase6-kronos-qwen4-disposable-neutral-config.json), SHA-256 `1ac9d418ec54f0a9864e856cfb746b6576ad4fbf480f263d1f0fa12746ba9dbe` |

The neutral contract's `load_core` and `resolve_core_sources(stage='validation')` accept the new config and resolve the ordered inputs `rtl/core/kronos_types.sv`, `rtl/core/kronos_core.sv`. Verilator finds the remaining instantiated modules through the include path. The RV-Bench reference uses the same top but explicitly lists 13 RTL files and carries a different authored patch. The selected Kronos top uses its HDL defaults; this test does not establish behavioral equivalence.

The neutral config has no patch bytes or patch reference, so it cannot reproduce the validated result from the pristine checkout by itself. The Discover validation command also contains two defines absent from the neutral config; neither macro name occurs in this pinned source tree. Additional include directories appear in the config. Same-job downstream consumer equivalence is therefore not claimed. The guided parent and behavior-patch review requirement still limit an automatic production repair claim.

## Automatic candidate config from the pristine checkout

The subsequent Discover repair flow now writes a neutral v1.1 **candidate config** automatically when trusted patch replay succeeds. The [Kronos config](phase6-kronos-qwen4-reproducible-config.json) contains the model-authored diff, its digest, the exact upstream revision, touched-file and complete-tree before/after digests, ordered RTL inputs, include directory, lint flags, and the replay identity. It records `review_status: pending` and `validation_scope: verilator_lint`; it is not a production approval or behavioral qualification. Failed replay writes no candidate config. The ordinary production patch publication policy still requires review for this behavior patch.

I repeated `propose`, `validate`, and `result` through the Discover repair CLI in a new private state at `/home/gabcro/orca/evaluations/discover-mcp-kronos-auto-config-20261209/`. `validate` returned the new `candidate_config_path` without a manual patching step. The generated config SHA-256 is `6264c11988b04c60ee9c4d269f7cabeebb23bcc230cb0ab0dad1435a9ca99a70`. Its full clean-source tree digest is `56e6cd79360aa7190336918fc76f03c40f8c77c138414a5736f0ef7a7b45da06`; the patched tree digest is `92427671724220a63fe9c389d833edfb08b398c5c3a097081df82fd51d59a4ca`.

From the unchanged clean checkout at revision `13678d47ccae4f889690ec1e0ba648299c7027d8`, the following command applied the config's embedded patch in disposable scratch, ran its exact Verilator lint inputs, then ran autonomous Discover on that patched copy:

```sh
PYTHONPATH=/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src:. \
python -m processor_discover.core.phase6_patch_config \
  --config docs/evidence/phase6-kronos-qwen4-reproducible-config.json \
  --source-root /home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/kronos-patch/source \
  --scratch-root /home/gabcro/orca/evaluations/discover-mcp-kronos-auto-config-20261209/scratch \
  --output-dir /home/gabcro/orca/evaluations/discover-mcp-kronos-auto-config-20261209/from-pristine-v2 \
  --timeout 90
```

The [machine result](phase6-kronos-qwen4-from-pristine-result.json) records Verilator exit 0, autonomous Discover top `kronos_core`, and the same ordered `kronos_types.sv` / `kronos_core.sv` inputs as the candidate config. The original checkout remained clean. The standalone runner removes the disposable patched tree after the run; its logs and generated Discover report remain under the stated output directory. This establishes reproducible lint and autonomous discovery for the candidate. It does not establish simulation behavior or equivalence to the authored RV-Bench patch.

## Ordinary Discover CLI consumption

The regular Discover CLI now accepts the embedded patch config with `--core-config` and an existing `--scratch-root`. From the pristine pinned checkout, it verifies the Git revision and complete source-tree digest, applies the patch in a disposable copy, runs its ordinary autonomous candidate search, and writes a canonical neutral config with the patch record retained. The report hashes that final config. No manual `git apply` or separate patch runner is needed.

```sh
PYTHONPATH=/home/gabcro/Code/Processor_CI/processor_ci_configuration_contracts/src:. \
python -m processor_discover.cli \
  --processor-url https://github.com/SonalPinto/kronos \
  --local-repo /home/gabcro/orca/evaluations/discover-mcp-qwen4-20261209/kronos-patch/source \
  --core-config docs/evidence/phase6-kronos-qwen4-reproducible-config.json \
  --scratch-root /home/gabcro/orca/evaluations/discover-mcp-kronos-auto-config-20261209/scratch \
  --config-path /home/gabcro/orca/evaluations/discover-mcp-kronos-auto-config-20261209/normal-discover-final \
  --output-mode json --max-candidates 6 --run-timeout 90
```

The [CLI result](phase6-kronos-qwen4-normal-discover-result.json) is `validated`. Its [canonical config](phase6-kronos-qwen4-normal-discover-config.json), SHA-256 `20fbaef8db1d803b7689f4cf574194b7c31836c6a0f03bc78c2a890a9aabc215`, retains the embedded diff SHA-256 `aa5d40de2aa774e7bb1dbef26f77d69339dd603da0ce564cbf4359d057f5c56a`, the pinned source revision, and ordered `kronos_types.sv` / `kronos_core.sv` inputs. The saved report's `canonical_config_artifact.sha256` equals the config's SHA-256, and its `core_input_digest` equals the original embedded-patch config's SHA-256. The default legacy CLI also completed successfully with this input, and feeding an earlier canonical output back into the regular JSON CLI validated again from the pristine checkout. The source checkout stayed clean and the scratch workspace was removed after each run.

The output config may differ byte for byte across runs because Discover can reorder extra include directories that it found independently. Both observed runs passed validation with the same top, source order, and embedded patch. The report's `source_revision` remains `unavailable` for the disposable patched copy; the config itself records the clean upstream revision and full before/after source-tree digests. Production approval and behavioral qualification remain separate from this lint-validated candidate.

After the test, the OpenCode server was stopped, the loopback port closed, and the private token and XDG configuration/data/cache/state directories removed. The evidence files, private MCP state, model patch and disposable Discover reports remain for review.
