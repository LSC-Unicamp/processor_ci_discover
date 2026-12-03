"""Static, pure extractor for Verilog/SystemVerilog parameter declarations.

Reads source files and emits a ledger of parameter declarations with exact
file path, line number, name, type, default text, and an honest disposition
when parsing is ambiguous or unsupported.  Source defaults are preserved as
proposals only -- no automatic ``selected_values``, sweeps, or HDL execution.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParameterDeclaration:
    """One parameter declaration discovered in a source file."""

    file_path: str
    line_no: int
    name: str
    type_text: str
    default: str | None
    disposition: str
    source_ref: str

    def to_dict(self) -> dict:
        return {
            "file_path": self.file_path,
            "line_no": self.line_no,
            "name": self.name,
            "type_text": self.type_text,
            "default": self.default,
            "disposition": self.disposition,
            "source_ref": self.source_ref,
        }


@dataclass(frozen=True)
class ParameterLedger:
    """Collection of parameter declarations from one or more source files."""

    declarations: tuple[ParameterDeclaration, ...]
    summary: dict[str, int]

    def to_dict(self) -> dict:
        return {
            "declarations": [d.to_dict() for d in self.declarations],
            "summary": self.summary,
        }


# ---------------------------------------------------------------------------
# Disposition constants
# ---------------------------------------------------------------------------

DISPOSITION_KNOWN = "known"
DISPOSITION_UNKNOWN = "unknown"
DISPOSITION_UNSUPPORTED = "unsupported"
DISPOSITION_AMBIGUOUS = "ambiguous"

_PROPOSAL_DISPOSITIONS = {DISPOSITION_KNOWN}


# ---------------------------------------------------------------------------
# Regex patterns  (pure text -- no AST)
#
# Key design: \s+ between keyword and modifiers is OUTSIDE optional groups,
# so the space after `parameter` is always consumed before trying optional
# const/signed/width groups.
# ---------------------------------------------------------------------------

# Matches a parameter declaration with width and default value.
# Groups: kw, const, signed, width, name, default
# The default capture handles balanced braces: { ... } or plain text.
_PARAM_WIDTH_DEFAULT_RE = re.compile(
    r"(?P<kw>localparam|parameter)\b\s+"
    r"(?:(?P<const>const)\s+)?(?:(?P<signed>signed|unsigned)\s+)?"
    r"(?:(?P<width>\[[^\]]*\])\s+)?(?P<name>\w+)\s*=\s*"
    r"(?P<default>(?:\{[^}]*\}|[^;,)]+))",
    re.IGNORECASE,
)

# Matches a parameter declaration with width but no default.
# Groups: kw, const, signed, width, name
_PARAM_WIDTH_NO_DEFAULT_RE = re.compile(
    r"(?P<kw>localparam|parameter)\b\s+"
    r"(?:(?P<const>const)\s+)?(?:(?P<signed>signed|unsigned)\s+)?"
    r"(?:(?P<width>\[[^\]]*\])\s+)?(?P<name>\w+)\s*[,;)]",
    re.IGNORECASE,
)

# Matches a parameter declaration without width but with default.
# Groups: kw, const, signed, name, default
# The default capture handles balanced braces: { ... } or plain text.
_PARAM_SIMPLE_DEFAULT_RE = re.compile(
    r"(?P<kw>localparam|parameter)\b\s+"
    r"(?:(?P<const>const)\s+)?(?:(?P<signed>signed|unsigned)\s+)?"
    r"(?P<name>\w+)\s*=\s*"
    r"(?P<default>(?:\{[^}]*\}|[^;,)]+))",
    re.IGNORECASE,
)

# Matches a parameter declaration without width and without default.
# Groups: kw, const, signed, name
_PARAM_SIMPLE_NO_DEFAULT_RE = re.compile(
    r"(?P<kw>localparam|parameter)\b\s+"
    r"(?:(?P<const>const)\s+)?(?:(?P<signed>signed|unsigned)\s+)?"
    r"(?P<name>\w+)\s*[,;)]",
    re.IGNORECASE,
)

# Matches a bare name = value pair (no keyword) inside #(...).
# Used for comma-separated parameters like: parameter A = 1, B = 2
# The default capture handles balanced braces: { ... } or plain text.
# We match the pattern and filter by context in the extraction loop.
_BARE_PARAM_RE = re.compile(
    r"(?P<name>\w+)\s*=\s*(?P<default>(?:\{[^}]*\}|[^;,)]+))",
    re.IGNORECASE,
)

# Matches a Verilog instance parameter override:  .name(val) inside #(...)
_INSTANCE_PARAM_RE = re.compile(
    r"\.(?P<name>\w+)\s*\(\s*(?P<value>[^)]+)\s*\)",
    re.IGNORECASE,
)

# Matches a defparam assignment.
_DEFPARAM_RE = re.compile(
    r"defparam\s+(?P<qualified>\w+(?:\.\w+)+)\s*=\s*(?P<value>[^;]+)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _source_ref(file_path: str, line_no: int) -> str:
    """Return a short reference like rtl/cpu.sv:42."""
    return f"{file_path}:{line_no}"


def _normalize_whitespace(text: str) -> str:
    """Collapse internal whitespace to single spaces."""
    return re.sub(r"\s+", " ", text).strip()


def _classify_default(default_text: str) -> tuple[str | None, str]:
    """Return (cleaned_default, disposition) from raw default text.

    Handles size-prefixed literals that may have been split across lines
    and joined with spaces (e.g. ``32'hDEAD BEEF`` from a backslash
    continuation).  Strips all whitespace and re-checks against known
    literal patterns before falling back to the normalized version.
    """
    stripped = _normalize_whitespace(default_text)
    if not stripped:
        return None, DISPOSITION_UNKNOWN

    # Strip ALL whitespace and check if the cleaned value is a known literal.
    # This catches size-prefixed literals split across continuation lines.
    all_stripped = stripped.replace(" ", "").replace("\t", "").replace("\n", "")
    if all_stripped and all_stripped != stripped:
        # Check negative form first
        neg_literal_re = re.compile(
            r"^-([0-9]+|[0-9]+\.[0-9]+(?:[eE][+-]?\d+)?|"
            r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
            r"'[^\']*'|\"[^\"]*\")\s*$",
        )
        if neg_literal_re.match(all_stripped):
            return all_stripped, DISPOSITION_KNOWN

        # Check positive literal forms
        literal_re = re.compile(
            r"^(\d+'[bBoOdDhH][0-9a-fA-F_]+|"
            r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
            r"0|[1-9]\d*|"
            r"[\d]+\.[\d]+(?:[eE][+-]?\d+)?|"
            r"'[^\']*'|\"[^\"]*\")\s*$",
        )
        if literal_re.match(all_stripped):
            return all_stripped, DISPOSITION_KNOWN

    # Negative numbers: -1, -32, -0x10, -8'b0
    neg_literal_re = re.compile(
        r"^-([0-9]+|[0-9]+\.[0-9]+(?:[eE][+-]?\d+)?|"
        r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
        r"'[^\']*'|\"[^\"]*\")\s*$",
    )
    if neg_literal_re.match(stripped):
        return stripped, DISPOSITION_KNOWN

    # Known literal patterns: integers, hex, binary, octal, real, string,
    # and size-prefixed formats like 8'b1010, 32'hDEADBEEF
    literal_re = re.compile(
        r"^(\d+'[bBoOdDhH][0-9a-fA-F_]+|"
        r"0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
        r"0|[1-9]\d*|"
        r"[\d]+\.[\d]+(?:[eE][+-]?\d+)?|"
        r"'[^\']*'|\"[^\"]*\")\s*$",
    )
    if literal_re.match(stripped):
        return stripped, DISPOSITION_KNOWN

    # Single identifier reference -- ambiguous (could be another param)
    if re.match(r"^\w+\s*$", stripped):
        return stripped, DISPOSITION_AMBIGUOUS

    # Expression with operators, concatenations, function calls -> unsupported
    if any(ch in stripped for ch in ("+", "-", "*", "/", "%", "&", "|", "^", "~", "{", "}", "(", ")", "&&", "||", "<<", ">>")):
        return stripped, DISPOSITION_UNSUPPORTED

    # Everything else: treat as ambiguous
    return stripped, DISPOSITION_AMBIGUOUS


def _type_text_from_match(match: re.Match) -> str:
    """Reconstruct the type portion from regex groups."""
    g = match.groupdict()
    parts: list[str] = []
    if g.get("const"):
        parts.append("const")
    if g.get("signed"):
        parts.append(g["signed"])
    if g.get("width"):
        parts.append(g["width"])
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Multi-line joiner
# ---------------------------------------------------------------------------

def _join_continuation_lines(lines: list[str]) -> list[tuple[int, str]]:
    """Join lines ending with backslash (Verilog line continuation).

    Returns a list of ``(original_line_no, joined_line)`` preserving the
    starting line number of each logical line.
    """
    result: list[tuple[int, str]] = []
    buffer: list[str] = []
    start_line: int = 0
    for idx, raw_line in enumerate(lines):
        line_no = idx + 1
        stripped = raw_line.rstrip()
        if not buffer:
            start_line = line_no
        buffer.append(stripped)
        if stripped.endswith("\\"):
            buffer[-1] = stripped[:-1]
        else:
            result.append((start_line, " ".join(buffer)))
            buffer = []
            start_line = 0
    if buffer:
        result.append((start_line, " ".join(buffer)))
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_sv_parameters(
    source_files: Iterable[str],
    *,
    repo_root: str | None = None,
) -> ParameterLedger:
    """Extract parameter declarations from Verilog / SystemVerilog sources.

    This is a *static* extractor: it parses text with regular expressions,
    never executes HDL, and never resolves cross-references.
    """
    declarations: list[ParameterDeclaration] = []
    summary: dict[str, int] = {
        DISPOSITION_KNOWN: 0,
        DISPOSITION_UNKNOWN: 0,
        DISPOSITION_UNSUPPORTED: 0,
        DISPOSITION_AMBIGUOUS: 0,
    }

    seen_keys: set[tuple[str, str]] = set()

    for file_path in source_files:
        if repo_root:
            resolved = Path(repo_root).resolve() / file_path
            abs_path = str(resolved.resolve())
        else:
            abs_path = str(Path(file_path).resolve())

        try:
            text = Path(abs_path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            ref = _source_ref(abs_path, 0)
            declarations.append(ParameterDeclaration(
                file_path=abs_path, line_no=0, name="",
                type_text="", default=None,
                disposition=DISPOSITION_UNSUPPORTED,
                source_ref=ref,
            ))
            summary[DISPOSITION_UNSUPPORTED] += 1
            continue

        logical_lines = _join_continuation_lines(text.splitlines())

        for start_line, line in logical_lines:
            # --- parameter / localparam declarations (use finditer) ---
            # Process these BEFORE bare params so type_text is captured.
            for m in _PARAM_WIDTH_DEFAULT_RE.finditer(line):
                name = m.group("name")
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                default_raw = m.group("default").strip()
                default_val, disposition = _classify_default(default_raw)
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text=_type_text_from_match(m),
                    default=default_val, disposition=disposition,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[disposition] += 1

            for m in _PARAM_WIDTH_NO_DEFAULT_RE.finditer(line):
                name = m.group("name")
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text=_type_text_from_match(m),
                    default=None, disposition=DISPOSITION_UNKNOWN,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[DISPOSITION_UNKNOWN] += 1

            for m in _PARAM_SIMPLE_DEFAULT_RE.finditer(line):
                name = m.group("name")
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                default_raw = m.group("default").strip()
                default_val, disposition = _classify_default(default_raw)
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text=_type_text_from_match(m),
                    default=default_val, disposition=disposition,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[disposition] += 1

            for m in _PARAM_SIMPLE_NO_DEFAULT_RE.finditer(line):
                name = m.group("name")
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text=_type_text_from_match(m),
                    default=None, disposition=DISPOSITION_UNKNOWN,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[DISPOSITION_UNKNOWN] += 1

            # --- instance parameter overrides: .NAME(value) inside #(...) ---
            if "#(" in line:
                for m in _INSTANCE_PARAM_RE.finditer(line):
                    name = m.group("name")
                    value = m.group("value")
                    if not name or not value:
                        continue
                    key = (abs_path, name)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    declarations.append(ParameterDeclaration(
                        file_path=abs_path, line_no=start_line, name=name,
                        type_text="override", default=_normalize_whitespace(value),
                        disposition=DISPOSITION_UNKNOWN,
                        source_ref=_source_ref(abs_path, start_line),
                    ))
                    summary[DISPOSITION_UNKNOWN] += 1

            # --- bare name = value inside #(...) (comma-separated params) ---
            for m in _BARE_PARAM_RE.finditer(line):
                name = m.group("name")
                value = m.group("default")
                if not name or not value:
                    continue
                # Skip if preceded by parameter/localparam keyword (bare
                # params after a comma are valid -- e.g. `parameter A=1, B=2`).
                before = line[:m.start()]
                if re.search(
                    r"\b(?:localparam|parameter)\b\s*\S*$",
                    before,
                    re.IGNORECASE,
                ):
                    continue
                # Skip if preceded by `assign` (not a parameter).
                if re.search(r"\bassign\b", before):
                    continue
                # Skip if preceded by a dot (hierarchical defparam ref).
                if before.rstrip().endswith("."):
                    continue
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                default_val, disposition = _classify_default(value.strip())
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text="", default=default_val,
                    disposition=disposition,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[disposition] += 1

            # --- defparam ---
            for m in _DEFPARAM_RE.finditer(line):
                qualified = m.group("qualified")
                value = _normalize_whitespace(m.group("value"))
                name = qualified.split(".")[-1] if qualified else ""
                if not name:
                    continue
                key = (abs_path, name)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                declarations.append(ParameterDeclaration(
                    file_path=abs_path, line_no=start_line, name=name,
                    type_text="defparam", default=value,
                    disposition=DISPOSITION_UNKNOWN,
                    source_ref=_source_ref(abs_path, start_line),
                ))
                summary[DISPOSITION_UNKNOWN] += 1

    return ParameterLedger(
        declarations=tuple(declarations),
        summary=summary,
    )


def proposal_ledger(
    source_files: Iterable[str],
    *,
    repo_root: str | None = None,
) -> ParameterLedger:
    """Convenience alias: returns only declarations with proposal dispositions.

    Filters to ``known`` dispositions so the caller gets a list of
    source-default proposals without needing to filter manually.
    """
    ledger = extract_sv_parameters(source_files, repo_root=repo_root)
    proposals = tuple(
        d for d in ledger.declarations
        if d.disposition in _PROPOSAL_DISPOSITIONS
    )
    proposal_summary: dict[str, int] = {
        DISPOSITION_KNOWN: len(proposals),
    }
    return ParameterLedger(declarations=proposals, summary=proposal_summary)
