"""Pure static, bounded VHDL entity port clue extraction.

Only names in an entity's port list can become clues. This is deliberately
not a complete HDL parser or a source of connection or protocol facts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from processor_discover.core.provisional_clues import Observation


@dataclass(frozen=True)
class PortClue:
    """One observed port occurrence in an entity declaration."""

    port_name: str
    direction: str  # in, out, inout, buffer, linkage, or unknown (empty)
    type_text: str | None  # the explicit type/width text, if present
    source_location: str  # file_path:line of the declaration occurrence
    source_revision: str
    ambiguous: bool  # True when type/width is absent or unresolved
    entity_name: str = ""


@dataclass(frozen=True)
class PortClueResult:
    file_path: str
    ports: tuple[PortClue, ...]
    diagnostics: tuple[str, ...]
    source_revision: str


# ---------------------------------------------------------------------------
# Regex helpers (all case-insensitive matching is done via flags)
# ---------------------------------------------------------------------------

_ENTITY = re.compile(
    r"\bentity\b\s+([A-Za-z_][A-Za-z0-9_]*)\s+is", re.IGNORECASE
)
# Accept both "end entity name;" and "end name;" (latter is common in practice).
_ENDENTITY = re.compile(
    r"\bend\b\s*(?:entity\s*)?([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE
)
_PORT_LIST = re.compile(r"\bport\b\s*\(", re.IGNORECASE)

# VHDL port direction keywords (case-insensitive).
_DIRECTION = re.compile(
    r"\b(in|out|inout|buffer|linkage)\b", re.IGNORECASE
)

# VHDL type keywords that can appear in a port declaration.
_TYPE_KEYWORDS = re.compile(
    r"\b("
    r"bit|bit_vector|boolean|character|string|time|severity_level|"
    r"integer|natural|positive|real|delay|"
    r"std_logic|std_logic_vector|"
    r"std|"
    r"unsigned|signed|"
    r"float|complex|"
    r"file|"
    r"procedure|function|record"
    r")\b",
    re.IGNORECASE,
)

# Simple identifier (no capturing group – use group(0) for the match).
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Range pattern: e.g. "7 downto 0", "0 to 7", or "WIDTH downto 0".
_RANGE = re.compile(
    r"\d+\s*(?:downto|to)\s*\d+",
    re.IGNORECASE,
)
# Range pattern that also matches identifier-based bounds.
_RANGE_WITH_ID = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\s*\-\s*\d+)?\s*(?:downto|to)\s*\d+",
    re.IGNORECASE,
)
# Pure-numeric range check (digits and whitespace only around downto/to).
_RANGE_NUMERIC = re.compile(
    r"^\d+\s*(?:downto|to)\s*\d+$",
    re.IGNORECASE,
)


def _masked(content: str) -> str:
    """Blank comments and strings while keeping every character offset/line.

    VHDL single-line comment: ``-- ...``
    VHDL block comment: ``/* ... */`` (not standard but common in tools).
    VHDL string: ``"..."`` (with escaped quotes ``""``).
    """
    # Block comments first (may span lines).
    text = re.sub(r"/\*[\s\S]*?\*/", lambda m: re.sub(r"[^\n]", " ", m.group()), content)
    # Single-line comments.
    text = re.sub(r"--[^\n]*", lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    # Strings with escaped-quote handling.
    text = re.sub(
        r'"(?:[^"\\]|\\.)*"',
        lambda m: re.sub(r"[^\n]", " ", m.group()),
        text,
    )
    return text


def _line(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _closing(text: str, opening: int, limit: int) -> int | None:
    """Find a balanced closing parenthesis within a bounded region."""
    depth = 0
    for i in range(opening, limit):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


# ---------------------------------------------------------------------------
# Port declarator parsing
# ---------------------------------------------------------------------------

def _is_identifier(s: str) -> bool:
    """Return True if *s* is a single VHDL identifier."""
    return bool(_IDENTIFIER.fullmatch(s))


def _parse_port_fragment(
    fragment: str,
    inherited_direction: str = "",
    inherited_type: str | None = None,
) -> tuple[str, str, str | None] | list[tuple[str, str, str | None]] | None:
    """Parse one VHDL port declarator fragment.

    Returns a single ``(port_name, direction, type_text)`` tuple, a list of
    such tuples (for comma-separated names), or ``None`` if unsupported.

    VHDL port declaration forms:
      - ``port_name : direction type [range];``
      - ``port_name : type [range];``  (direction from inherited/previous)
      - ``port_name, port_name2 : direction type [range];``  (multiple names)
      - ``port_name, port_name2 : type [range];``  (multiple names, shared type)
      - ``port_name, port_name2 :``  (comma-separated names sharing a later
        line's type/direction)
    """
    value = fragment.strip()
    if not value:
        return None

    # Strip trailing semicolon (VHDL port declarations use semicolons).
    value = value.rstrip(";").strip()
    if not value:
        return None

    # --- Extract direction if present ---
    direction = ""
    dir_match = _DIRECTION.search(value)
    if dir_match:
        direction = dir_match.group(1).lower()
        value = value[:dir_match.start()] + value[dir_match.end():]

    # --- Collect identifiers (port names) before the colon ---
    colon_pos = value.find(":")
    if colon_pos < 0:
        # No colon: could be comma-separated names (multiline port list).
        name_part = value.strip()
        names: list[str] = []
        for token in name_part.split(","):
            token = token.strip()
            if not token:
                continue
            if not _is_identifier(token):
                return None  # Malformed name.
            names.append(token)
        if not names:
            return None
        # All names inherit direction and type from the previous declaration.
        results: list[tuple[str, str, str | None]] = []
        for name in names:
            results.append((name, inherited_direction, inherited_type))
        return results

    name_part = value[:colon_pos].strip()
    type_part = value[colon_pos + 1:].strip()

    # Parse port names (comma-separated identifiers).
    names: list[str] = []
    for token in name_part.split(","):
        token = token.strip()
        if not token:
            continue
        if not _is_identifier(token):
            return None  # Malformed name.
        names.append(token)

    if not names:
        return None

    # --- Parse type and optional range from type_part ---
    type_text = inherited_type  # inherit if nothing explicit.
    if type_part:
        # Check if there's a type keyword or a range.
        type_match = _TYPE_KEYWORDS.search(type_part)
        range_match = _RANGE.search(type_part)
        range_match_id = _RANGE_WITH_ID.search(type_part)

        if type_match and (range_match or range_match_id):
            # Both type and range present: e.g. "std_logic_vector(7 downto 0)"
            # Lowercase the type keyword but preserve range case.
            type_text = type_match.group(0).lower() + type_part[type_match.end():]
        elif type_match:
            # Type only, no range: e.g. "std_logic"
            type_text = type_match.group(0).lower()
        elif range_match:
            # No type keyword but a range present (unusual but possible).
            type_text = range_match.group(0)
        elif range_match_id:
            # Identifier-based range without type keyword.
            type_text = range_match_id.group(0)
        else:
            # Unknown type syntax; treat as unknown type.
            type_text = None

    # For multiple names sharing a type, each port gets the same type_text.
    results: list[tuple[str, str, str | None]] = []
    for name in names:
        results.append((name, direction, type_text))
    return results


def _entity_declarations(
    body: str,
) -> dict[str, tuple[str, str | None, bool]]:
    """Read direction/type declarations in the entity body; never create
    ports from them. Returns {name: (direction, type_text, ambiguous)}."""
    result: dict[str, tuple[str, str | None, bool]] = {}
    for statement in body.split(";"):
        stripped = statement.strip()
        if not stripped:
            continue
        # Check if this statement has a direction keyword (port-like declaration).
        dir_match = _DIRECTION.search(stripped)
        if not dir_match:
            continue
        inherited: tuple[str, str | None] | None = None
        for part in stripped.split(","):
            part = part.strip()
            if not part:
                continue
            parsed = _parse_port_fragment(part, inherited_type=inherited[0] if inherited else None)
            if parsed is None:
                continue
            if isinstance(parsed, list):
                for name, direction, type_text in parsed:
                    if name in result and result[name][:2] != (direction, type_text):
                        result[name] = ("", None, True)
                    elif name not in result:
                        result[name] = (direction, type_text, False)
                # Last name in group provides inheritance.
                if parsed:
                    inherited = (parsed[-1][1], parsed[-1][2])
            else:
                name, direction, type_text = parsed
                if name in result and result[name][:2] != (direction, type_text):
                    result[name] = ("", None, True)
                elif name not in result:
                    result[name] = (direction, type_text, False)
                inherited = (direction, type_text)
    return result


# ---------------------------------------------------------------------------
# Split port list on semicolons (VHDL uses semicolons between declarations)
# ---------------------------------------------------------------------------

def _split_port_declarations(text: str, start: int, end: int) -> list[tuple[str, int]]:
    """Split a VHDL port list on top-level semicolons, retaining offsets."""
    declarations: list[tuple[str, int]] = []
    depth = 0
    item_start = start
    for i in range(start, end):
        ch = text[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ";" and depth == 0:
            declarations.append((text[item_start:i], item_start))
            item_start = i + 1
    declarations.append((text[item_start:end], item_start))
    return declarations


# ---------------------------------------------------------------------------
# Main extraction
# ---------------------------------------------------------------------------

def extract_port_clues(
    file_path: str, content: str, source_revision: str,
) -> PortClueResult:
    """Extract explicitly named ports from bounded entity declarations."""
    if not isinstance(file_path, str) or not file_path:
        raise ValueError("file_path must be a non-empty string")
    if not isinstance(content, str):
        raise TypeError("content must be a string")
    if not isinstance(source_revision, str) or not source_revision:
        raise ValueError("source_revision must be a non-empty string")

    text = _masked(content)
    ports: list[PortClue] = []
    diagnostics: list[str] = []
    entities = list(_ENTITY.finditer(text))

    for index, entity in enumerate(entities):
        entity_name = entity.group(1)
        next_entity = entities[index + 1].start() if index + 1 < len(entities) else len(text)
        end_match = _ENDENTITY.search(text, entity.end(), next_entity)
        limit = end_match.start() if end_match else next_entity
        if not end_match:
            diagnostics.append(
                f"{file_path}:{_line(text, entity.start())}: "
                f"missing end entity for {entity_name}"
            )
        cursor = entity.end()
        # Skip past 'is' keyword and any whitespace/comments to reach port(.
        while cursor < limit and text[cursor].isspace():
            cursor += 1
        # Find the port( list.
        port_match = _PORT_LIST.search(text, cursor, limit)
        if not port_match:
            # No port list — entity has no ports.
            continue
        close = _closing(text, port_match.end() - 1, limit)
        if close is None:
            diagnostics.append(
                f"{file_path}:{_line(text, port_match.start())}: "
                f"unclosed port list in {entity_name}"
            )
            continue
        body_start = close + 1
        declarations = _entity_declarations(text[body_start:limit])
        seen: set[str] = set()
        inherited_direction: str = ""
        inherited_type: str | None = None
        for fragment, offset in _split_port_declarations(text, port_match.end(), close):
            if not fragment.strip():
                continue
            parsed = _parse_port_fragment(
                fragment,
                inherited_direction=inherited_direction,
                inherited_type=inherited_type,
            )
            if parsed is None:
                diagnostics.append(
                    f"{file_path}:{_line(text, offset)}: "
                    f"unsupported port declarator in {entity_name}"
                )
                inherited_direction = ""
                inherited_type = None
                continue
            if isinstance(parsed, list):
                # Multiple names on one line (comma-separated).
                for name, direction, type_text in parsed:
                    if name in seen:
                        diagnostics.append(
                            f"{file_path}:{_line(text, offset)}: "
                            f"duplicate port {name} in {entity_name}"
                        )
                        continue
                    seen.add(name)
                    # If direction is empty, look up from body declarations.
                    if not direction:
                        body_dir, body_type, _ = declarations.get(name, ("", None, False))
                        direction = body_dir or direction
                        type_text = type_text or body_type
                    if direction:
                        inherited_direction = direction
                        inherited_type = type_text
                    # A port is ambiguous when type_text is absent or when
                    # the range contains symbolic (non-numeric) bounds.
                    ambiguous = type_text is None
                    if not ambiguous and type_text is not None:
                        # Extract the range portion inside parentheses.
                        range_content = type_text
                        if "(" in range_content:
                            range_content = range_content.split("(", 1)[1]
                            # Strip trailing parenthes(s) and whitespace.
                            range_content = range_content.rstrip(")").strip()
                        # Remove the downto/to keyword and surrounding whitespace
                        # to check if remaining content is purely numeric.
                        cleaned = re.sub(
                            r"\s*(?:downto|to)\s*",
                            " ",
                            range_content,
                            flags=re.IGNORECASE,
                        ).strip()
                        # If any letter remains after cleaning, it's symbolic.
                        ambiguous = bool(re.search(r"[A-Za-z_]", cleaned))
                    name_offset = offset + fragment.rfind(name)
                    ports.append(
                        PortClue(
                            name, direction, type_text,
                            f"{file_path}:{_line(text, name_offset)}",
                            source_revision, ambiguous, entity_name,
                        )
                    )
            else:
                name, direction, type_text = parsed
                if name in seen:
                    diagnostics.append(
                        f"{file_path}:{_line(text, offset)}: "
                        f"duplicate port {name} in {entity_name}"
                    )
                    continue
                seen.add(name)
                if not direction:
                    body_dir, body_type, _ = declarations.get(name, ("", None, False))
                    direction = body_dir or direction
                    type_text = type_text or body_type
                if direction:
                    inherited_direction = direction
                    inherited_type = type_text
                # A port is ambiguous when type_text is absent or when
                # the range contains symbolic (non-numeric) bounds.
                ambiguous = type_text is None
                if not ambiguous and type_text is not None:
                    # Extract the range portion inside parentheses.
                    range_content = type_text
                    if "(" in range_content:
                        range_content = range_content.split("(", 1)[1]
                        # Strip trailing parenthes(s) and whitespace.
                        range_content = range_content.rstrip(")").strip()
                    # Remove the downto/to keyword and surrounding whitespace
                    # to check if remaining content is purely numeric.
                    cleaned = re.sub(
                        r"\s*(?:downto|to)\s*",
                        " ",
                        range_content,
                        flags=re.IGNORECASE,
                    ).strip()
                    # If any letter remains after cleaning, it's symbolic.
                    ambiguous = bool(re.search(r"[A-Za-z_]", cleaned))
                name_offset = offset + fragment.rfind(name)
                ports.append(
                    PortClue(
                        name, direction, type_text,
                        f"{file_path}:{_line(text, name_offset)}",
                        source_revision, ambiguous, entity_name,
                    )
                )
    return PortClueResult(file_path, tuple(ports), tuple(diagnostics), source_revision)


def extract_port_observations(
    file_path: str, content: str, source_revision: str,
) -> tuple[Observation, ...]:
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
