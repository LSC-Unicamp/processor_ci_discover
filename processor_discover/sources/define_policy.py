"""Explicit and verified preprocessor define inputs for discovery."""

from __future__ import annotations

import re

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_VALUE = re.compile(r"[^\s\x00-\x1f\x7f]+\Z")
# Historical repository-wide feature switches. They are compatibility inputs,
# not standardized Verilator defaults, so strict mode omits them.
LEGACY_GLOBAL_DEFINES = ("-DEN_EXCEPT", "-DEN_RVZICSR")


def parse_define(raw: str) -> str:
    """Return a Verilator -D flag, rejecting malformed caller/manifest input."""
    if not isinstance(raw, str):
        raise ValueError("define must be a string")
    name, separator, value = raw.partition("=")
    if not _NAME.fullmatch(name) or (separator and not _VALUE.fullmatch(value)):
        raise ValueError(f"invalid define: {raw!r}")
    return "-D" + raw


def define_record(flag: str, origin: str) -> dict[str, str]:
    """Keep exact flag and provenance together in candidate build evidence."""
    return {"flag": flag, "origin": origin}
