# Phase 2C HDL resource interface

On POSIX, GHDL and Verilator child sessions inherit a 120 second CPU soft
limit (121 second hard limit) and a 4096 MiB virtual address-space limit.
Set `PROCESSOR_DISCOVER_HDL_CPU_SECONDS` or
`PROCESSOR_DISCOVER_HDL_MEMORY_MIB` to a positive integer to override either
per invocation. Invalid and nonpositive values use the default. These bounds
are independent of the existing wall deadline and 1 MiB output cap; changing
them does not change production config schema 2.0. If the child cannot install
the limits, the invocation is `unavailable` and no HDL validation is claimed.

An observed `SIGXCPU` or explicit allocator failure under the address-space
limit is `resource_limit`, an inconclusive stop. Other nonzero exits remain
ordinary failures because the cause is not established. On timeout or
interruption, the report records that process-group cleanup cannot verify the
termination of a descendant that creates a new session. The runner targets
only the child group and returns within the wall timeout plus up to five
seconds for leader reaping and immediate pipe draining. The final drain reads
no more than the remaining 1 MiB output budget before closing the pipe.
