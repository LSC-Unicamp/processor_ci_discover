"""Pure static SV/Verilog module port clue extractor (Phase 7G).

Extracts observed port facts from SV/Verilog source text without executing
any tool or making assumptions beyond what is written in the declaration.

Rules
-----
* A suggestive signal name is only a clue; never infer a protocol,
  connection, integration binding, or memory topology.
* Missing or ambiguous width declarations remain unknown.
* Every extracted fact carries its source location and revision.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from processor_discover.core.provisional_clues import Observation


@dataclass(frozen=True)
class PortClue:
    """One observed port fact from a single file."""

    port_name: str
    direction: str  # "input", "output", "inout", or "" when absent
    width_text: str | None  # explicit width text when statically visible
    source_location: str  # "file:line"
    source_revision: str
    ambiguous: bool  # True when width is missing or ambiguous


@dataclass(frozen=True)
class PortClueResult:
    """Result of extracting port clues from one file."""

    file_path: str
    ports: tuple[PortClue, ...]
    diagnostics: tuple[str, ...]
    source_revision: str


# ---------------------------------------------------------------------------
# Regex helpers
# ---------------------------------------------------------------------------

# Match a module declaration line (captures module name).
_RE_MODULE = re.compile(
    r"\bmodule\s+(\w+)"
)

# ANSI C-style port direction:  input / output / inout  (with optional
# leading whitespace and optional width).
_RE_PORT_DIR = re.compile(
    r"\b(input|output|inout)\b"
)

# Width specification in square brackets.  Supports:
#   [MSB:LSB]  [MSB-LSB]  [WIDTH]  [WIDTH-1:0]  etc.
# MSB/LSB may be integers, identifiers, or expressions with +/-.
_RE_WIDTH = re.compile(
    r"\[\s*(\S+)\s*[:\-]\s*(\S+)\s*\]"
)

# Single-bracket width  [WIDTH]  (no colon/dash separator).
_RE_WIDTH_SINGLE = re.compile(
    r"\[\s*(\S+)\s*\]"
)

# Verilog-2001 style port line:  direction  [width]  port_name  [, ...]
_RE_PORT2001_DIR = re.compile(
    r"^\s*(input|output|inout)\b"
)
_RE_PORT2001_WIDTH = re.compile(
    r"\[\s*(\S+)\s*[:\-]\s*(\S+)\s*\]"
)

# Port mapping  .port_name ( signal )  (Verilog-2001 style).
_RE_PORTMAP = re.compile(
    r"\.(\w+)\s*\("
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_port_clues(
    file_path: str,
    content: str,
    source_revision: str,
) -> PortClueResult:
    """Return observed port facts from *content* of one file.

    Parses both ANSI C-style and Verilog-2001 style port declarations.
    Only explicitly written port information is extracted; missing or
    ambiguous widths are flagged.
    """
    if not isinstance(file_path, str) or not file_path:
        raise ValueError("file_path must be a non-empty string")
    if not isinstance(content, str):
        raise TypeError("content must be a string")
    if not isinstance(source_revision, str) or not source_revision:
        raise ValueError("source_revision must be a non-empty string")

    ports: list[PortClue] = []
    diagnostics: list[str] = []

    try:
        _extract_ansi_ports(content, ports, diagnostics)
    except Exception as exc:
        diagnostics.append(f"ansi port parsing error: {exc}")

    try:
        _extract_port2001_ports(content, ports, diagnostics)
    except Exception as exc:
        diagnostics.append(f"port2001 port parsing error: {exc}")

    # Deduplicate by port name (keep first occurrence).
    seen: set[str] = set()
    unique: list[PortClue] = []
    for p in ports:
        if p.port_name not in seen:
            seen.add(p.port_name)
            unique.append(p)

    # Fill in the source revision for all extracted clues.
    unique = [
        PortClue(
            port_name=p.port_name,
            direction=p.direction,
            width_text=p.width_text,
            source_location=p.source_location,
            source_revision=source_revision,
            ambiguous=p.ambiguous,
        )
        for p in unique
    ]

    return PortClueResult(
        file_path=file_path,
        ports=tuple(unique),
        diagnostics=tuple(diagnostics),
        source_revision=source_revision,
    )


def extract_port_observations(
    file_path: str,
    content: str,
    source_revision: str,
) -> tuple[Observation, ...]:
    """Return provisional *Observation* records derived from port clues.

    One observation per port; the clue_type is ``"port"``.  The value is
    ``"<direction>:<port_name>"`` when the direction is known, otherwise
    ``"<port_name>"``.  Ambiguous ports carry status ``"ambiguous"``.
    """
    result = extract_port_clues(file_path, content, source_revision)
    observations: list[Observation] = []
    for clue in result.ports:
        if clue.direction:
            value = f"{clue.direction}:{clue.port_name}"
        else:
            value = clue.port_name
        origin = "source_declaration"
        evidence_ref = f"{clue.source_location}"
        observations.append(
            Observation(
                clue_type="port",
                value=value,
                origin=origin,
                evidence_reference=evidence_ref,
                source_revision=clue.source_revision,
            )
        )
    return tuple(observations)


# ---------------------------------------------------------------------------
# Internal parsers
# ---------------------------------------------------------------------------

def _extract_ansi_ports(
    content: str,
    ports: list[PortClue],
    diagnostics: list[str],
) -> None:
    """Parse ANSI C-style port declarations."""
    lines = content.splitlines()

    # Find the module declaration line.
    mod_line_idx = _find_module_line(lines)
    if mod_line_idx is None:
        return

    # Collect the port list that follows the module declaration.
    port_lines = _collect_port_lines(lines, mod_line_idx)

    for idx, raw_line in enumerate(port_lines):
        line_num = mod_line_idx + 1 + idx + 1  # 1-based
        _parse_ansi_line(raw_line, line_num, ports)


def _extract_port2001_ports(
    content: str,
    ports: list[PortClue],
    diagnostics: list[str],
) -> None:
    """Parse Verilog-2001 style port declarations."""
    lines = content.splitlines()

    mod_line_idx = _find_module_line(lines)
    if mod_line_idx is None:
        return

    port_lines = _collect_port_lines(lines, mod_line_idx)

    # First pass: collect direction+width lines.
    dir_width: dict[int, tuple[str, str | None]] = {}
    for idx, raw_line in enumerate(port_lines):
        line_num = mod_line_idx + 1 + idx + 1
        match = _RE_PORT2001_DIR.match(raw_line)
        if match:
            direction = match.group(1)
            width_match = _RE_PORT2001_WIDTH.search(raw_line)
            width_text = (
                width_match.group(0) if width_match else None
            )
            dir_width[idx] = (direction, width_text)

    # Second pass: collect port mapping lines (`.port_name ( ... )`).
    for idx, raw_line in enumerate(port_lines):
        map_match = _RE_PORTMAP.search(raw_line)
        if map_match:
            port_name = map_match.group(1)
            direction = dir_width.get(idx, ("", None))[0]
            width_text = dir_width.get(idx, ("", None))[1]
            ambiguous = width_text is None
            ports.append(
                PortClue(
                    port_name=port_name,
                    direction=direction,
                    width_text=width_text,
                    source_location=f"file:{mod_line_idx + 1 + idx + 1}",
                    source_revision="",  # filled by caller
                    ambiguous=ambiguous,
                )
            )


def _find_module_line(lines: list[str]) -> int | None:
    """Return the index of the first ``module <name>`` line, or None."""
    for i, line in enumerate(lines):
        if _RE_MODULE.search(line):
            return i
    return None


def _collect_port_lines(
    lines: list[str], mod_line_idx: int
) -> list[str]:
    """Return lines between ``module (...)`` and ``);`` (or end of block)."""
    port_lines: list[str] = []
    started = False
    for i in range(mod_line_idx + 1, len(lines)):
        stripped = lines[i].strip()
        if not started:
            # First non-empty line after module declaration starts the port list.
            if stripped and not stripped.startswith("//"):
                started = True
        if started:
            # Stop at ``);`` or end of file (no begin keyword for simple modules).
            if stripped == ");":
                break
            # Skip comment-only lines.
            if stripped.startswith("//"):
                continue
            port_lines.append(lines[i])
    return port_lines


def _parse_ansi_line(
    raw_line: str, line_num: int, ports: list[PortClue]
) -> None:
    """Parse a single ANSI-style port line and append to *ports*."""
    stripped = raw_line.strip()
    if not stripped:
        return

    dir_match = _RE_PORT_DIR.search(stripped)
    direction = dir_match.group(1) if dir_match else ""

    width_match = _RE_WIDTH.search(stripped)
    width_text = width_match.group(0) if width_match else None

    # Extract port name: the last identifier on the line (before comma/semicolon).
    name_match = re.search(r"\b(\w+)\s*(?:,|;|$)", stripped)
    port_name = name_match.group(1) if name_match else ""

    if not port_name:
        return

    ports.append(
        PortClue(
            port_name=port_name,
            direction=direction,
            width_text=width_text,
            source_location=f"file:{line_num}",
            source_revision="",  # filled by caller
            ambiguous=width_text is None,
        )
    )
