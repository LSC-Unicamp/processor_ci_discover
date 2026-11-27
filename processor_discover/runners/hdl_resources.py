"""Finite POSIX limits for HDL compiler children.

Overrides are read per invocation so callers can tune large designs without
changing the production config format. Invalid or nonpositive values use the
defaults. Limits are inherited by descendants, including new sessions.
"""

import os
import re
import signal

CPU_SECONDS = 120
MEMORY_MIB = 4096


def _positive_env(name, default):
    try:
        value = int(os.environ.get(name, default))
        return value if value > 0 else default
    except ValueError:
        return default


def child_limits():
    import resource

    cpu = _positive_env("PROCESSOR_DISCOVER_HDL_CPU_SECONDS", CPU_SECONDS)
    memory = _positive_env("PROCESSOR_DISCOVER_HDL_MEMORY_MIB", MEMORY_MIB)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    resource.setrlimit(resource.RLIMIT_AS, (memory * 1024 * 1024,) * 2)


def exhaustion(exit_code, output):
    """Return only limits supported by direct signal or allocator evidence."""
    if exit_code == -signal.SIGXCPU:
        return "CPU time limit (SIGXCPU)"
    if exit_code != 0 and re.search(
        r"(?:^|\n)(?:MemoryError\b|.*(?:std::bad_alloc|Cannot allocate memory|out of memory)\b)",
        output, re.IGNORECASE,
    ):
        return "memory allocation failed under address-space limit"
    return None


CLEANUP_LIMITATION = (
    "Process-group cleanup cannot reach descendants that created a new "
    "session; their termination is unverified."
)
