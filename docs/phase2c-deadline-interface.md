# Phase 2C deadline and candidate stop interface

`--run-timeout SECONDS` is an optional positive, finite wall-clock budget for one discovery request. Its default is unlimited, preserving existing CLI behavior. The API accepts `run_timeout` on `generate_processor_config` or `RunContext`. A monotonic deadline starts when the generator begins the request; HDL invocations receive the smaller of their command timeout and the remaining run budget. The runners retain partial output and allow up to five seconds for cleanup after a timed-out child.

`--max-candidates` remains three by default and now rejects zero or negative values. It counts attempted distinct top configurations, including a requested top. The report v1 gains additive `stop_reason` and `untried_candidates` fields. Reasons in this slice are `none`, `candidate_limit`, `run_timeout`, `command_timeout`, `output_limit`, or `interrupted`; each untried candidate has a top name and the reason it was skipped. Completed candidates and the partial timed-out candidate remain in the report. The existing flat production config schema is unchanged.

This slice bounds HDL validation. Repository preparation commands, memory/CPU limits, and descendants that create a new session remain separate Phase 2C/2D gates.
