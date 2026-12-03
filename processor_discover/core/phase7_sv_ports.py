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
    source_location: str  # "file_path:line"
    source_revision: str
    ambiguous: bool  # True when width is missing or ambiguous
    module_name: str = ""  # internal: module this port belongs to (for dedup)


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
_RE_WIDTH = re.compile(
    r"\[\s*(\S+)\s*[:\-]\s*(\S+)\s*\]"
)

# Width specification in single brackets [WIDTH].
_RE_WIDTH_SINGLE = re.compile(
    r"\[\s*(\S+)\s*\]"
)

# Port mapping  .port_name ( signal )  (Verilog-2001 instance style).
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
    ambiguous widths are flagged.  Module identity is preserved so that
    ports with the same name in different modules are kept separate.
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
        _extract_ansi_ports(file_path, content, ports, diagnostics)
    except Exception as exc:
        diagnostics.append(f"ansi port parsing error: {exc}")

    try:
        _extract_port2001_ports(file_path, content, ports, diagnostics)
    except Exception as exc:
        diagnostics.append(f"port2001 port parsing error: {exc}")

    # Deduplicate by (module_name, port_name) to keep separate modules
    # with the same port name.
    seen: set[tuple[str, str]] = set()
    unique: list[PortClue] = []
    for p in ports:
        key = (p.module_name, p.port_name)
        if key not in seen:
            seen.add(key)
            unique.append(p)

    # Fill in the source revision for all extracted clues,
    # stripping internal module_name from the public API.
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

    One observation per port; the clue_type is ``"source"`` so that the
    consumer in ``build_provisional_clues`` accepts it.  The value is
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
        evidence_ref = clue.source_location
        observations.append(
            Observation(
                clue_type="source",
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
    file_path: str,
    content: str,
    ports: list[PortClue],
    diagnostics: list[str],
) -> None:
    """Parse ANSI C-style port declarations."""
    lines = content.splitlines()

    for mod_line_idx, mod_name in _find_all_modules(lines):
        # Try inline header first: module foo(input a, output b);
        inline_ports = _parse_inline_header(lines[mod_line_idx], file_path, mod_line_idx + 1)
        ports.extend(inline_ports)

        if inline_ports:
            # Inline header consumed the port list; skip body parsing.
            continue

        # Collect the port list that follows the module declaration.
        port_lines = _collect_port_lines(lines, mod_line_idx)

        for idx, raw_line in enumerate(port_lines):
            line_num = mod_line_idx + 1 + idx + 1  # 1-based
            parsed = _parse_ansi_line(raw_line, line_num, file_path, mod_name)
            if parsed:
                ports.append(parsed)


def _extract_port2001_ports(
    file_path: str,
    content: str,
    ports: list[PortClue],
    diagnostics: list[str],
) -> None:
    """Parse Verilog-2001 style port declarations (direction+width on
    separate lines from the name)."""
    lines = content.splitlines()

    for mod_line_idx, mod_name in _find_all_modules(lines):
        port_lines = _collect_port_lines(lines, mod_line_idx)

        # First pass: collect direction+width lines.
        dir_width: dict[int, tuple[str, str | None]] = {}
        for idx, raw_line in enumerate(port_lines):
            line_num = mod_line_idx + 1 + idx + 1
            match = _RE_PORT_DIR.match(raw_line.strip())
            if match:
                direction = match.group(1)
                width_match = _RE_WIDTH.search(raw_line)
                width_text = width_match.group(0) if width_match else None
                dir_width[idx] = (direction, width_text)

        # Second pass: collect port name lines (not instance mappings).
        for idx, raw_line in enumerate(port_lines):
            stripped = raw_line.strip()
            # Skip lines that are port mappings (start with dot).
            if stripped.startswith("."):
                continue
            # Skip lines that are already direction+width.
            if idx in dir_width:
                continue
            # A port name line: just an identifier (possibly with comma).
            name_match = re.search(r"\b(\w+)\s*(?:,|;|$)", stripped)
            if name_match:
                port_name = name_match.group(1)
                direction = dir_width.get(idx, ("", None))[0]
                width_text = dir_width.get(idx, ("", None))[1]
                ambiguous = width_text is None
                ports.append(
                    PortClue(
                        port_name=port_name,
                        direction=direction,
                        width_text=width_text,
                        source_location=f"{file_path}:{mod_line_idx + 1 + idx + 1}",
                        source_revision="",  # filled by caller
                        ambiguous=ambiguous,
                        module_name=mod_name,
                    )
                )


def _find_all_modules(
    lines: list[str],
) -> list[tuple[int, str]]:
    """Return list of (index, module_name) for every module declaration."""
    results: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        match = _RE_MODULE.search(line)
        if match:
            results.append((i, match.group(1)))
    return results


def _parse_inline_header(
    line: str, file_path: str, line_num: int
) -> list[PortClue]:
    """Parse ports from an inline ANSI header like:
    module foo(input [7:0] a, output [7:0] b);
    Returns list of PortClue or empty list if no inline ports found.
    """
    # Check if there's a parenthesized port list on the module line.
    paren_start = line.find("(")
    if paren_start == -1:
        return []

    paren_end = line.find(")", paren_start)
    if paren_end == -1:
        return []

    port_list = line[paren_start + 1 : paren_end]

    # Extract module name from the line.
    mod_match = _RE_MODULE.search(line)
    mod_name = mod_match.group(1) if mod_match else ""

    ports: list[PortClue] = []

    # Split by comma to get individual port declarations.
    for part in port_list.split(","):
        stripped = part.strip()
        if not stripped:
            continue

        dir_match = _RE_PORT_DIR.search(stripped)
        direction = dir_match.group(1) if dir_match else ""

        width_match = _RE_WIDTH.search(stripped)
        width_text = width_match.group(0) if width_match else None

        # Extract port name: the last identifier on the part.
        name_match = re.search(r"\b(\w+)\s*$", stripped)
        port_name = name_match.group(1) if name_match else ""

        if not port_name:
            continue

        ports.append(
            PortClue(
                port_name=port_name,
                direction=direction,
                width_text=width_text,
                source_location=f"{file_path}:{line_num}",
                source_revision="",  # filled by caller
                ambiguous=width_text is None,
                module_name=mod_name,
            )
        )

    return ports


def _parse_ansi_line(
    raw_line: str, line_num: int, file_path: str, mod_name: str
) -> PortClue | None:
    """Parse a single ANSI-style port line and return PortClue or None."""
    stripped = raw_line.strip()
    if not stripped:
        return None

    dir_match = _RE_PORT_DIR.search(stripped)
    direction = dir_match.group(1) if dir_match else ""

    width_match = _RE_WIDTH.search(stripped)
    width_text = width_match.group(0) if width_match else None

    # Extract port name: the last identifier on the line (before comma/semicolon).
    name_match = re.search(r"\b(\w+)\s*(?:,|;|$)", stripped)
    port_name = name_match.group(1) if name_match else ""

    if not port_name:
        return None

    return PortClue(
        port_name=port_name,
        direction=direction,
        width_text=width_text,
        source_location=f"{file_path}:{line_num}",
        source_revision="",  # filled by caller
        ambiguous=width_text is None,
        module_name=mod_name,
    )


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
