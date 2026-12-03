"""Static extraction of VHDL entity generic declarations.

Pure static parser: reads VHDL source files and extracts entity generic
declarations with exact source file/line, name, written type, and default
value text.  Ambiguous or unsupported syntax is explicitly marked with an
``unsupported`` or ``unknown`` disposition so that downstream code can
decide whether to accept a proposal default.

Defaults are proposals only; they are never automatically placed in
``design.selected_values``.  A small documented interface is provided so
that later typed-selection integration can reference these declarations
without re-parsing.

Supported dispositions::

    known       -- simple, recognised type with an optional literal default
    unknown     -- default is present but cannot be interpreted (e.g.
                   identifier reference, function call)
    unsupported -- the syntax itself is outside the simple default scope
                   (ranges, arrays, composite types, unconstrained types)

Supported simple types (lowercase match)::

    integer, boolean, bit, std_logic, std_logic_vector,
    natural, positive, real, time, string, character,
    bit_vector

All other types, or complex constraints, are flagged ``unsupported``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# ── disposition constants ────────────────────────────────────────────
DISPOSITION_KNOWN: str = "known"
DISPOSITION_UNKNOWN: str = "unknown"
DISPOSITION_UNSUPPORTED: str = "unsupported"

# Simple types we can handle without further resolution
_SIMPLE_TYPES: frozenset[str] = frozenset((
    "integer", "boolean", "bit", "std_logic", "std_logic_vector",
    "natural", "positive", "real", "time", "string", "character",
    "bit_vector",
))

# Regex: entity declaration line  (entity <name> is  or  entity <name> is <label>)
_RE_ENTITY_START = re.compile(
    r"\bentity\b\s+([A-Za-z_][A-Za-z0-9_]*)\s+is\b", re.IGNORECASE
)

# Regex: generic clause open  (generic  (  with optional label)
_RE_GENERIC_OPEN = re.compile(
    r"\bgeneric\b\s*\(", re.IGNORECASE
)

# Regex: generic clause close  ) or );  (semicolon optional for last item)
# The ')' must be at the start of the line (with optional whitespace) to
# avoid matching closing parens inside expressions like (others => '0').
_RE_GENERIC_CLOSE = re.compile(r"^\s*\)\s*;?\s*$", re.IGNORECASE)

# Regex: single generic declaration  name : type [:= default];
# Captures: group(1)=name, group(2)=type, group(3)=default (with :=)
# The default value is captured as everything between := and the next ; or EOL.
# VHDL comments must be stripped before matching so that -- and ; inside
# comments do not corrupt the parse.
_RE_GENERIC_DECL = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*:\s*"       # generic name
    r"([A-Za-z_][A-Za-z0-9_.\"]*)\s*"        # type (may include dots for qualified names)
    r"(?::=\s*(.+?))?"                        # optional := default (non-greedy)
    r"\s*(?:;.*)?$",                          # optional trailing semicolon + rest of line
    re.IGNORECASE,
)

# Regex: detect complex/unsupported constructs in a generic line
_RE_UNSUPPORTED = re.compile(
    r"\b(?:range|of|array|function|procedure|access|record|file|open)\b",
    re.IGNORECASE,
)

# Regex: detect identifier-only default (unknown, not a literal)
_RE_IDENTIFIER_DEFAULT = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_.]*$", re.IGNORECASE
)

# Regex: VHDL single-line comment (--)  — used for stripping
_RE_VHDL_COMMENT = re.compile(r"--.*$")


# ── data classes ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class GenericDeclaration:
    """A single VHDL entity generic declaration found in source.

    Attributes
        entity_name:  VHDL entity this generic belongs to.
        generic_name: Identifier of the generic parameter.
        written_type: Type as written in source (e.g. ``integer``).
        default_text: Default value text as written, or ``None``.
        default_status: ``known`` | ``unknown`` | ``unsupported``.
        source_file:  Path to the source file (as provided).
        line_number:  1-based line where the generic was declared.
        disposition:  Explicit disposition for downstream use.
        confidence:   Extraction confidence level.
        entity_start_line:  1-based line where the entity declaration begins.
    """

    entity_name: str
    generic_name: str
    written_type: str
    default_text: str | None
    default_status: str
    source_file: str
    line_number: int
    disposition: str
    confidence: str
    entity_start_line: int

    def to_dict(self) -> dict:
        """Return a JSON-serialisable dictionary."""
        return {
            "entity_name": self.entity_name,
            "generic_name": self.generic_name,
            "written_type": self.written_type,
            "default_text": self.default_text,
            "default_status": self.default_status,
            "source_file": self.source_file,
            "line_number": self.line_number,
            "disposition": self.disposition,
            "confidence": self.confidence,
            "entity_start_line": self.entity_start_line,
        }


@dataclass(frozen=True)
class EntityGenerics:
    """All generic declarations from a single VHDL entity.

    Attributes
        entity_name:  Entity identifier.
        generics:     Ordered list of generic declarations (preserves source order).
        source_file:  The file containing this entity.
        entity_start_line:  1-based line where the entity declaration begins.
    """

    entity_name: str
    generics: tuple[GenericDeclaration, ...]
    source_file: str
    entity_start_line: int

    def to_dict(self) -> dict:
        """Return a JSON-serialisable dictionary."""
        return {
            "entity_name": self.entity_name,
            "generics": [g.to_dict() for g in self.generics],
            "source_file": self.source_file,
            "entity_start_line": self.entity_start_line,
        }


@dataclass(frozen=True)
class VhdlGenericExtraction:
    """Result of extracting generics from one or more VHDL files.

    Attributes
        entities:  Ordered list of entities found (in source-file order).
    """

    entities: tuple[EntityGenerics, ...]

    def to_dict(self) -> dict:
        """Return a JSON-serialisable dictionary."""
        return {
            "entities": [e.to_dict() for e in self.entities],
        }


# ── internal helpers ─────────────────────────────────────────────────

def _strip_vhdl_comment(line: str) -> str:
    """Remove VHDL single-line comments from *line*.

    Quoted strings containing ``--`` are preserved (simple heuristic:
    only strip when ``--`` appears outside of balanced double-quotes).
    """
    result: list[str] = []
    in_string = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == '"' and not in_string:
            in_string = True
            result.append(ch)
        elif ch == '"' and in_string:
            in_string = False
            result.append(ch)
        elif ch == '-' and not in_string and i + 1 < len(line) and line[i + 1] == '-':
            # Rest of line is a comment — drop it
            break
        else:
            result.append(ch)
        i += 1
    return "".join(result)

def _classify_default(
    raw_type: str, default_text: str | None,
) -> tuple[str, str]:
    """Determine default_status and disposition for a generic declaration.

    Returns ``(default_status, disposition)``.
    """
    # No default provided → known, no default
    if default_text is None:
        return DISPOSITION_KNOWN, DISPOSITION_KNOWN

    # Check if the type itself is unsupported (ranges, arrays, etc.)
    if _RE_UNSUPPORTED.search(raw_type):
        return DISPOSITION_UNSUPPORTED, DISPOSITION_UNSUPPORTED

    # Check if the type is a simple recognised type
    type_lower = raw_type.strip().lower()
    if type_lower not in _SIMPLE_TYPES:
        # Not a recognised simple type → unsupported
        return DISPOSITION_UNSUPPORTED, DISPOSITION_UNSUPPORTED

    # Type is simple; check the default value
    default_stripped = default_text.strip()

    # String literal → known only for string-compatible types
    if default_stripped.startswith('"') and default_stripped.endswith('"'):
        if type_lower in ("string", "character", "bit_vector", "std_logic_vector"):
            return DISPOSITION_KNOWN, DISPOSITION_KNOWN
        # String literal on non-string type → unsupported (type mismatch)
        return DISPOSITION_UNSUPPORTED, DISPOSITION_UNSUPPORTED

    # Numeric literal (integer or real) → known
    if re.match(r"^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$", default_stripped):
        return DISPOSITION_KNOWN, DISPOSITION_KNOWN

    # Boolean literal → known
    if default_stripped.lower() in ("true", "false"):
        return DISPOSITION_KNOWN, DISPOSITION_KNOWN

    # Bit literal (single character) → known
    if re.match(r"^[01xzLH-]$", default_stripped):
        return DISPOSITION_KNOWN, DISPOSITION_KNOWN

    # Identifier reference → unknown (we can't resolve it statically)
    if _RE_IDENTIFIER_DEFAULT.match(default_stripped):
        return DISPOSITION_UNKNOWN, DISPOSITION_UNKNOWN

    # Anything else → unknown
    return DISPOSITION_UNKNOWN, DISPOSITION_UNKNOWN


def _parse_generic_declarations(
    source: str, *, source_file: str
) -> list[GenericDeclaration]:
    """Parse generic declarations from a single entity's generic clause.

    Scans *source* for ``entity <name> is`` blocks, finds the ``generic (...)``
    clause (which may span multiple lines), and returns a list of
    :class:`GenericDeclaration` objects in declared order.

    Parameters
        source:      Full VHDL source text.
        source_file: Path to the source file (used in every result).

    Returns
        A list of :class:`GenericDeclaration` objects.
    """
    results: list[GenericDeclaration] = []
    lines = source.splitlines()

    entity_start: int | None = None
    entity_name: str | None = None
    in_generic: bool = False
    generic_lines: list[str] = []
    generic_start_line: int = 0
    _paren_depth: int = 0  # tracks nesting inside generic clause

    for idx, line in enumerate(lines):
        line_number = idx + 1  # 1-based

        # Strip VHDL comments so that -- and content inside comments
        # do not produce fake declarations or corrupt parsing.
        line_clean = _strip_vhdl_comment(line)

        # ── detect entity start ──────────────────────────────────
        if not in_generic:
            m = _RE_ENTITY_START.search(line_clean)
            if m:
                entity_start = line_number
                entity_name = m.group(1)
                generic_lines = []
                _paren_depth = 0
                # Do NOT continue here: the generic clause may be on
                # the same line (e.g. "entity cpu is; generic (...);")

        # ── inside an entity, look for generic clause ────────────
        if entity_name is not None and not in_generic:
            if _RE_GENERIC_OPEN.search(line_clean):
                in_generic = True
                generic_start_line = line_number
                generic_lines = []
                # Reset depth and let the walk below count all parens
                _paren_depth = 0
                # The part after '(' on the same line is still part of
                # the generic clause body; we add the full line and let
                # the collector handle it.
                generic_lines.append(line_clean)
                # Walk the line to set up nesting depth
                for ch in line_clean:
                    if ch == "(":
                        _paren_depth += 1
                    elif ch == ")":
                        _paren_depth -= 1
                # Check if the generic clause closes on this line
                if _paren_depth <= 0:
                    in_generic = False
                    _collect_generics(
                        entity_name, generic_lines, source_file,
                        generic_start_line, entity_start, results,
                    )
                    entity_name = None
                    entity_start = None
                continue

        # ── collect generic clause lines ─────────────────────────
        if in_generic:
            generic_lines.append(line_clean)
            # Walk the line to update nesting depth
            for ch in line_clean:
                if ch == "(":
                    _paren_depth += 1
                elif ch == ")":
                    _paren_depth -= 1
            # Check if this line closes the generic clause (depth reaches 0)
            if _paren_depth <= 0:
                in_generic = False
                # Process collected lines
                _collect_generics(
                    entity_name, generic_lines, source_file,
                    generic_start_line, entity_start, results,
                )
                entity_name = None
                entity_start = None
                _paren_depth = 0

    return results


def _collect_generics(
    entity_name: str,
    generic_lines: list[str],
    source_file: str,
    start_line: int,
    entity_start_line: int,
    results: list[GenericDeclaration],
) -> None:
    """Parse individual generic declarations from collected clause lines."""
    # Reconstruct the full generic clause text
    full_text = "\n".join(generic_lines)

    # Remove the outer generic(...) wrapper using proper paren nesting.
    # Find the first '(' and then walk forward tracking nesting depth;
    # the matching ')' that brings depth back to 0 is the clause closer.
    open_paren = full_text.index("(")
    depth = 0
    close_paren = len(full_text) - 1  # fallback: last char
    in_str = False
    for i in range(open_paren, len(full_text)):
        ch = full_text[i]
        if ch == '"' and (i == 0 or full_text[i - 1] != "\\"):
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close_paren = i
                    break
    body = full_text[open_paren + 1 : close_paren]

    # Split on semicolons to get individual declarations
    # But be careful: semicolons can appear inside string literals
    parts: list[str] = []
    current: list[str] = []
    in_string = False

    for char in body:
        if char == '"' and (not current or current[-1] != "\\"):
            in_string = not in_string
            current.append(char)
        elif char == ";" and not in_string:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if current:
        remaining = "".join(current).strip()
        if remaining:
            parts.append(remaining)

    for part in parts:
        part = part.strip()
        if not part:
            continue

        # Find the line number for this declaration within the source
        # We search from the start of the generic clause
        decl_text_upper = part.upper()
        decl_line_offset = 0
        for i, gline in enumerate(generic_lines):
            if decl_text_upper[:20] in gline.upper():
                decl_line_offset = i
                break

        m = _RE_GENERIC_DECL.match(part)
        if m:
            name = m.group(1)
            raw_type = m.group(2)
            default_raw = m.group(3)

            # Determine default text
            default_text: str | None = None
            if default_raw is not None:
                default_text = default_raw.strip()

            default_status, disposition = _classify_default(raw_type, default_text)

            # Determine confidence
            confidence = "high" if disposition == DISPOSITION_KNOWN else "medium"

            results.append(GenericDeclaration(
                entity_name=entity_name,
                generic_name=name,
                written_type=raw_type,
                default_text=default_text,
                default_status=default_status,
                source_file=source_file,
                line_number=start_line + decl_line_offset,
                disposition=disposition,
                confidence=confidence,
                entity_start_line=entity_start_line,
            ))
        else:
            # Could not parse → mark as unsupported
            # Try to extract at least a name
            name_m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", part)
            if name_m:
                name = name_m.group(1)
            else:
                name = f"unparseable_{len(results)}"

            results.append(GenericDeclaration(
                entity_name=entity_name,
                generic_name=name,
                written_type="unknown",
                default_text=part,
                default_status=DISPOSITION_UNSUPPORTED,
                source_file=source_file,
                line_number=start_line + decl_line_offset,
                disposition=DISPOSITION_UNSUPPORTED,
                confidence="low",
                entity_start_line=entity_start_line,
            ))


# ── public API ───────────────────────────────────────────────────────

def extract_vhdl_generics(
    file_paths: Iterable[str | Path],
) -> VhdlGenericExtraction:
    """Extract all VHDL entity generic declarations from the given files.

    Scans each file for ``entity … is`` declarations, extracts their
    ``generic (...)`` clauses, and returns a :class:`VhdlGenericExtraction`
    with entities in source-file order and generics in declared order.

    Parameters
        file_paths: Iterable of file path strings or :class:`Path` objects.

    Returns
        A :class:`VhdlGenericExtraction` containing all found entities.

    Raises
        FileNotFoundError: if any file path does not exist.
    """
    all_entities: list[EntityGenerics] = []
    seen_entities: set[tuple[str, str, int]] = set()  # (entity_name, source_file, start_line)

    for path in file_paths:
        path_str = str(Path(path).resolve())
        source = Path(path).read_text(encoding="utf-8")

        # Parse all entity generic declarations from this file
        generics = _parse_generic_declarations(source, source_file=path_str)

        if generics:
            # Group by entity name AND start line (preserving order of first appearance)
            entity_map: dict[tuple[str, int], list[GenericDeclaration]] = {}
            entity_order: list[tuple[str, int]] = []

            for g in generics:
                key = (g.entity_name, g.entity_start_line)
                if key not in entity_map:
                    entity_map[key] = []
                    entity_order.append(key)
                entity_map[key].append(g)

            for key in entity_order:
                dedup_key = (key[0], path_str, key[1])
                if dedup_key not in seen_entities:
                    seen_entities.add(dedup_key)
                    decls = tuple(entity_map[key])
                    all_entities.append(EntityGenerics(
                        entity_name=key[0],
                        generics=decls,
                        source_file=path_str,
                        entity_start_line=key[1],
                    ))

    return VhdlGenericExtraction(entities=tuple(all_entities))


def get_generics_for_entity(
    extraction: VhdlGenericExtraction,
    entity_name: str,
) -> tuple[GenericDeclaration, ...]:
    """Convenience accessor: return generics for a specific entity.

    Parameters
        extraction:  Result from :func:`extract_vhdl_generics`.
        entity_name: Entity identifier to look up.

    Returns
        A tuple of :class:`GenericDeclaration` for the named entity,
        or an empty tuple if the entity is not found.
    """
    for entity in extraction.entities:
        if entity.entity_name == entity_name:
            return entity.generics
    return ()


def get_known_defaults(
    extraction: VhdlGenericExtraction,
) -> dict[str, str]:
    """Return a mapping of *generic_name → default_text* for all known defaults.

    Only declarations with ``disposition == 'known'`` and a concrete
    ``default_text`` are included.  When the same generic name appears in
    more than one entity the function fails closed (raises ``ValueError``)
    rather than silently picking one; use :func:`get_generics_for_entity`
    for entity-scoped lookups.

    Parameters
        extraction:  Result from :func:`extract_vhdl_generics`.

    Returns
        A dictionary mapping generic names to their default text.

    Raises
        ValueError: if the same generic name has known defaults in
            multiple entities.
    """
    result: dict[str, str] = {}
    seen_in: dict[str, str] = {}  # name → entity_name
    for entity in extraction.entities:
        for g in entity.generics:
            if g.disposition == DISPOSITION_KNOWN and g.default_text is not None:
                name = g.generic_name
                if name in seen_in and seen_in[name] != entity.entity_name:
                    raise ValueError(
                        f"Duplicate known default for generic '{name}' "
                        f"in entities '{seen_in[name]}' and '{entity.entity_name}'"
                    )
                seen_in[name] = entity.entity_name
                result[name] = g.default_text
    return result
