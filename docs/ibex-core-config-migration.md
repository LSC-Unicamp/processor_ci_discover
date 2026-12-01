# Reviewed Ibex core-config/v1 migration

The opt-in `migrate` command accepts the saved successful Ibex report, the original RV-Bench flat config bytes, their SHA-256 digest, and an output path:

```sh
python -m processor_discover.cli migrate \
  --report docs/evidence/cfg02-ibex/profile-report.json \
  --config /path/to/RV-Bench/config/cores/ibex.json \
  --config-sha256 4bd90ca5fcb2b824fa41ce89616d113f8dcf261daa4e0c873edca06c55b12216 \
  --config-version 1.0.0 --output /path/to/ibex-core-config.json
```

The matching API is `processor_discover.core.migrate_core_config(report_path, config_path, config_sha256, config_version, output_path)`. Both check the pinned report, original config bytes, neutral schema and source resolution, and the reviewed native/Discover effective job before atomically writing the document. The result identifies the accepted report. The output is a scoped migration artifact for the reviewed Ibex profile; it is not general CFG-02 or all-consumer publication. VexRiscv, NOEL-V and ReonV remain unsupported in this increment.
