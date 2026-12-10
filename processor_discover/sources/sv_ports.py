"""Pure static, bounded SV/Verilog module port clue extraction.

Only names in a module's port header can become clues. This is deliberately
not a complete HDL parser or a source of connection or protocol facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from processor_discover.sources.provisional_clues import Observation


@dataclass(frozen=True)
class PortClue:
    """One observed port occurrence in a module declaration."""

    port_name: str
    direction: str  # input, output, inout, or unknown (empty)
    width_text: str | None  # the explicit packed dimension, if present
    source_location: str  # file_path:line of the header occurrence
    source_revision: str
    ambiguous: bool  # True when the packed width is absent or unresolved
    module_name: str = ""


@dataclass(frozen=True)
class PortClueResult:
    file_path: str
    ports: tuple[PortClue, ...]
    diagnostics: tuple[str, ...]
    source_revision: str


_IDENTIFIER = r"[A-Za-z_$][A-Za-z0-9_$]*"
_MODULE = re.compile(r"\bmodule\s+(?:(?:automatic|static)\s+)?(" + _IDENTIFIER + r")\b")
_ENDMODULE = re.compile(r"\bendmodule\b")
_DIRECTION = re.compile(r"^(input|output|inout)\b")
_NAME = re.compile(r"^(" + _IDENTIFIER + r")\s*$")
_QUALIFIER = re.compile(r"^(?:wire|reg|logic|bit|signed|unsigned|var|tri|integer)\b")


def _masked(content: str) -> str:
    """Blank comments and strings while keeping every character offset/line."""
    pattern = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"')
    return pattern.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), content)


def _line(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _closing(text: str, opening: int, limit: int) -> int | None:
    """Find a balanced closing parenthesis within a module's declaration."""
    depth = 0
    for i in range(opening, limit):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


def _parts(text: str, start: int, end: int) -> list[tuple[str, int]]:
    """Split a list on top-level commas and retain each item's offset."""
    parts = []
    depth = 0
    item_start = start
    for i in range(start, end):
        if text[i] in "([{":
            depth += 1
        elif text[i] in ")]}":
            depth -= 1
        elif text[i] == "," and depth == 0:
            parts.append((text[item_start:i], item_start))
            item_start = i + 1
    parts.append((text[item_start:end], item_start))
    return parts


def _declaration(fragment: str, inherited: tuple[str, str | None] | None = None
                 ) -> tuple[str, str, str | None] | None:
    """Parse one simple port declarator; reject expressions and unknown syntax."""
    value = fragment.strip()
    direction = ""
    match = _DIRECTION.match(value)
    if match:
        direction = match.group(1)
        value = value[match.end():].strip()
    elif inherited is not None:
        direction = inherited[0]
    width: str | None = inherited[1] if inherited is not None and not match else None
    while True:
        qualifier = _QUALIFIER.match(value)
        if not qualifier:
            break
        value = value[qualifier.end():].strip()
    if value.startswith("["):
        close = value.find("]")
        if close < 0:
            return None
        width = value[:close + 1]
        value = value[close + 1:].strip()
    name = _NAME.fullmatch(value)
    if not name:
        return None
    return name.group(1), direction, width


def _body_declarations(body: str) -> dict[str, tuple[str, str | None, bool]]:
    """Read direction declarations in the body; never create ports from them."""
    result: dict[str, tuple[str, str | None, bool]] = {}
    for statement in body.split(";"):
        stripped = statement.strip()
        if not _DIRECTION.match(stripped):
            continue
        inherited: tuple[str, str | None] | None = None
        for part, _ in _parts(stripped, 0, len(stripped)):
            parsed = _declaration(part, inherited)
            if parsed is None or not parsed[1]:
                continue
            name, direction, width = parsed
            if name in result and result[name][:2] != (direction, width):
                result[name] = ("", None, True)
            elif name not in result:
                result[name] = (direction, width, False)
            inherited = (direction, width)
    return result


def extract_port_clues(file_path: str, content: str, source_revision: str) -> PortClueResult:
    """Extract explicitly named ports from bounded module declarations."""
    if not isinstance(file_path, str) or not file_path:
        raise ValueError("file_path must be a non-empty string")
    if not isinstance(content, str):
        raise TypeError("content must be a string")
    if not isinstance(source_revision, str) or not source_revision:
        raise ValueError("source_revision must be a non-empty string")

    text = _masked(content)
    ports: list[PortClue] = []
    diagnostics: list[str] = []
    modules = list(_MODULE.finditer(text))
    for index, module in enumerate(modules):
        module_name = module.group(1)
        next_module = modules[index + 1].start() if index + 1 < len(modules) else len(text)
        end_match = _ENDMODULE.search(text, module.end(), next_module)
        limit = end_match.start() if end_match else next_module
        if not end_match:
            diagnostics.append(f"{file_path}:{_line(text, module.start())}: missing endmodule for {module_name}")
        cursor = module.end()
        while cursor < limit and text[cursor].isspace():
            cursor += 1
        if cursor < limit and text[cursor] == "#":
            cursor += 1
            while cursor < limit and text[cursor].isspace():
                cursor += 1
            if cursor >= limit or text[cursor] != "(":
                diagnostics.append(f"{file_path}:{_line(text, module.start())}: malformed parameter list")
                continue
            close = _closing(text, cursor, limit)
            if close is None:
                diagnostics.append(f"{file_path}:{_line(text, module.start())}: unclosed parameter list")
                continue
            cursor = close + 1
            while cursor < limit and text[cursor].isspace():
                cursor += 1
        if cursor >= limit or text[cursor] != "(":
            # A module without a port list has no port clues.
            continue
        close = _closing(text, cursor, limit)
        terminator = re.match(r"\s*;", text[close + 1:limit]) if close is not None else None
        if terminator is None:
            diagnostics.append(f"{file_path}:{_line(text, module.start())}: malformed port header")
            continue
        body_start = close + 1 + terminator.end()
        declarations = _body_declarations(text[body_start:limit])
        inherited: tuple[str, str | None] | None = None
        seen: set[str] = set()
        for fragment, offset in _parts(text, cursor + 1, close):
            if not fragment.strip():
                continue
            parsed = _declaration(fragment, inherited)
            if parsed is None:
                diagnostics.append(f"{file_path}:{_line(text, offset)}: unsupported port declarator in {module_name}")
                inherited = None
                continue
            name, direction, width = parsed
            if name in seen:
                diagnostics.append(f"{file_path}:{_line(text, offset)}: duplicate port {name} in {module_name}")
                continue
            seen.add(name)
            if direction:
                inherited = (direction, width)
            else:
                direction, width, _ = declarations.get(name, ("", None, False))
            # Symbolic or unknown-value bounds remain unresolved.
            ambiguous = width is None or bool(re.search(r"[A-Za-z_$?xXzZ]", width))
            name_offset = offset + fragment.rfind(name)
            ports.append(PortClue(name, direction, width,
                                  f"{file_path}:{_line(text, name_offset)}",
                                  source_revision, ambiguous, module_name))
    return PortClueResult(file_path, tuple(ports), tuple(diagnostics), source_revision)


def extract_port_observations(file_path: str, content: str, source_revision: str) -> tuple[Observation, ...]:
    """Adapt port clues to the existing provisional source observation shape."""
    result = extract_port_clues(file_path, content, source_revision)
    return tuple(
        Observation(
            clue_type="source",
            value=f"{clue.direction}:{clue.port_name}" if clue.direction else clue.port_name,
            origin="source_declaration",
            evidence_reference=clue.source_location,
            source_revision=clue.source_revision,
        )
        for clue in result.ports
    )
