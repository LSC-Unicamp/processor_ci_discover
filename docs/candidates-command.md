# Inspect candidate declarations

The opt-in `candidates` path lists static HDL declarations and Phase 3A ranking evidence without running a compiler, generator, dependency manager or clone. It does not create a report, config or index.

```sh
python -m processor_discover.cli candidates --local-repo PATH --output-mode json
python -m processor_discover.cli candidates --local-repo PATH --output-mode text --top-module CpuCore
```

`--output-mode` defaults to `json`. This path takes an existing local repository; it does not require the discovery command's `--processor-url`. The existing discovery CLI and its legacy default remain unchanged.

JSON stdout contains one object conforming to [candidates-list-schema-v1.json](../schemas/candidates-list-schema-v1.json). Its `version` is `1.0`; `candidates` are in accepted ranking order. Each declaration, including two files with the same top name, has its own repository-relative `top_file`, stable `candidate_id`, score components, reasons, kind, evidence and roles. A requested unknown name appears as an unranked record. Inspection has not validated a build, so `files` and `include_dirs` are empty and `status` describes only selection provenance (`requested`, `heuristic` or `unknown`).

Text mode prints a stable summary. Input errors go to stderr with exit code 2; successful inspection exits 0. Missing HDL tools do not affect inspection.
