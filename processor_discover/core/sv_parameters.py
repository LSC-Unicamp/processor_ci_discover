"""Bounded static extraction of Verilog/SystemVerilog module parameter declarations.

Only declarations in a module parameter header or module body are evidence.
Defaults are proposals, never selected values. This is deliberately a small
parser, not an HDL elaborator; unfamiliar syntax fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

DISPOSITION_KNOWN = "known"
DISPOSITION_UNKNOWN = "unknown"
DISPOSITION_UNSUPPORTED = "unsupported"
DISPOSITION_AMBIGUOUS = "ambiguous"
DISPOSITION_UNAVAILABLE = "unavailable"

_SUMMARY_KEYS = (
    DISPOSITION_KNOWN, DISPOSITION_UNKNOWN, DISPOSITION_UNSUPPORTED,
    DISPOSITION_AMBIGUOUS, DISPOSITION_UNAVAILABLE,
)
_IDENT = r"[A-Za-z_][A-Za-z_0-9$]*"
_MODULE = re.compile(r"\bmodule\s+(?:automatic\s+|static\s+)?(?P<name>" + _IDENT + r")\b")
_DECL = re.compile(r"\b(?:parameter|localparam)\b")
_LHS = re.compile(
    r"(?:(?P<type>(?:(?:const|signed|unsigned|integer|int|shortint|longint|"
    r"byte|time|bit|logic|reg)\s+|\[[^\[\]]+\]\s*)*))"
    r"(?P<name>" + _IDENT + r")\s*$"
)
_LITERAL = re.compile(
    r"(?:-?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
    r"\d+'[sS]?[bBoOdDhH][0-9a-fA-F_]+|\d+(?:\.\d+(?:[eE][+-]?\d+)?)?)|"
    r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")\Z"
)


@dataclass(frozen=True)
class ParameterDeclaration:
    file_path: str
    line_no: int
    name: str
    type_text: str
    default: str | None
    disposition: str
    source_ref: str
    module_name: str = ""
    module_index: int = 0
    occurrence_index: int = 0

    def to_dict(self) -> dict:
        return {
            "file_path": self.file_path, "line_no": self.line_no,
            "name": self.name, "type_text": self.type_text,
            "default": self.default, "disposition": self.disposition,
            "source_ref": self.source_ref, "module_name": self.module_name,
            "module_index": self.module_index,
            "occurrence_index": self.occurrence_index,
        }


@dataclass(frozen=True)
class ParameterLedger:
    declarations: tuple[ParameterDeclaration, ...]
    summary: dict[str, int]

    def to_dict(self) -> dict:
        return {"declarations": [d.to_dict() for d in self.declarations],
                "summary": self.summary}


def _mask(text: str) -> str:
    """Blank comments and quoted strings, preserving offsets and newlines."""
    out = list(text)
    i = 0
    while i < len(text):
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            found = text.find("*/", i + 2)
            end = len(text) if found < 0 else found + 2
        elif text[i] == '"':
            end = i + 1
            while end < len(text):
                if text[end] == "\\":
                    end += 2
                elif text[end] == '"':
                    end += 1
                    break
                else:
                    end += 1
            end = min(end, len(text))
        else:
            i += 1
            continue
        for j in range(i, end):
            if text[j] != "\n":
                out[j] = " "
        i = end
    return "".join(out)


def _close(mask: str, start: int, opening: str, closing: str) -> int | None:
    if start >= len(mask) or mask[start] != opening:
        return None
    depth = 0
    for i in range(start, len(mask)):
        if mask[i] == opening:
            depth += 1
        elif mask[i] == closing:
            depth -= 1
            if depth == 0:
                return i
    return None


def _parts(mask: str, start: int, end: int, separator: str) -> list[tuple[int, int]]:
    parts = []
    begin = start
    stack: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    for i in range(start, end):
        ch = mask[i]
        if ch in pairs:
            stack.append(pairs[ch])
        elif stack and ch == stack[-1]:
            stack.pop()
        elif ch == separator and not stack:
            parts.append((begin, i))
            begin = i + 1
    parts.append((begin, end))
    return parts


def _classify(value: str | None) -> tuple[str | None, str]:
    if value is None or not value.strip():
        return None, DISPOSITION_UNKNOWN
    value = re.sub(r"\\[ \t]*\n[ \t]*", "", value)
    value = " ".join(value.split())
    if _LITERAL.fullmatch(value):
        return value, DISPOSITION_KNOWN
    if re.fullmatch(_IDENT, value):
        return value, DISPOSITION_AMBIGUOUS
    return value, DISPOSITION_UNSUPPORTED


def _decl_items(text: str, mask: str, start: int, end: int):
    """Yield (offset, name, type, default, disposition) for a bounded list."""
    current_type = ""
    declared = False
    for a, b in _parts(mask, start, end, ","):
        visible = mask[a:b].strip()
        if not visible:
            continue
        offset = a + len(mask[a:b]) - len(mask[a:b].lstrip())
        keyword = re.match(r"(?:parameter|localparam)\b", mask[offset:b])
        if keyword:
            declared = True
            offset += keyword.end()
            current_type = ""
        elif not declared:
            continue
        eq_parts = _parts(mask, offset, b, "=")
        lhs_end = eq_parts[0][1]
        lhs_start = offset + len(mask[offset:lhs_end]) - len(mask[offset:lhs_end].lstrip())
        lhs = mask[offset:lhs_end].strip()
        match = _LHS.fullmatch(lhs)
        name = match.group("name") if match else ""
        type_text = " ".join(match.group("type").split()) if match else ""
        if type_text:
            current_type = type_text
        elif match and lhs != name:
            # Unrecognized type spelling is never a known proposal.
            name = ""
        if not name:
            yield offset, "", "", None, DISPOSITION_UNSUPPORTED
            continue
        if len(eq_parts) > 2:
            yield offset, name, current_type, None, DISPOSITION_UNSUPPORTED
            continue
        if len(eq_parts) == 2:
            raw = text[lhs_end + 1:b].strip()
            default, disposition = _classify(raw)
            if not raw:
                disposition = DISPOSITION_UNSUPPORTED
        else:
            default, disposition = None, DISPOSITION_UNKNOWN
        yield lhs_start + match.start("name"), name, current_type, default, disposition


def extract_sv_parameters(source_files: Iterable[str], *, repo_root: str | None = None) -> ParameterLedger:
    """Extract module parameter declarations without elaborating HDL.

    Paths supplied with ``repo_root`` must resolve inside it. Missing or
    unreadable files produce explicit unavailable records.
    """
    summary = {key: 0 for key in _SUMMARY_KEYS}
    declarations: list[ParameterDeclaration] = []
    root = Path(repo_root).resolve() if repo_root is not None else None

    for file_path in source_files:
        path = Path(file_path)
        path = (root / path).resolve() if root is not None else path.resolve()
        if root is not None and not path.is_relative_to(root):
            raise ValueError(f"source path escapes repo_root: {file_path}")
        path_text = str(path)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            declarations.append(ParameterDeclaration(path_text, 0, "", "", None,
                DISPOSITION_UNAVAILABLE, f"{path_text}:0"))
            summary[DISPOSITION_UNAVAILABLE] += 1
            continue

        mask = _mask(text)
        position = 0
        module_index = 0
        while (module := _MODULE.search(mask, position)) is not None:
            module_index += 1
            endmatch = re.search(r"\bendmodule\b", mask[module.end():])
            if endmatch is None:
                break
            module_end = module.end() + endmatch.start()
            position = module.end() + endmatch.end()
            name = module.group("name")
            cursor = module.end()
            while cursor < module_end and mask[cursor].isspace():
                cursor += 1
            header_start = header_end = None
            if mask[cursor:cursor + 1] == "#":
                cursor += 1
                while cursor < module_end and mask[cursor].isspace():
                    cursor += 1
                header_start = cursor
                header_end = _close(mask, cursor, "(", ")")
                if header_end is None or header_end >= module_end:
                    continue
                cursor = header_end + 1
            # The port list may contain nested parentheses; find its end.
            while cursor < module_end and mask[cursor].isspace():
                cursor += 1
            if mask[cursor:cursor + 1] == "(":
                close = _close(mask, cursor, "(", ")")
                if close is None or close >= module_end:
                    continue
                cursor = close + 1
            semi = mask.find(";", cursor, module_end)
            if semi < 0:
                continue
            spans = []
            if header_start is not None:
                spans.append((header_start + 1, header_end))
            body_start = semi + 1
            # A declaration must begin at a statement boundary. This excludes
            # assignments, instance overrides, defparam, and random text.
            for candidate in _DECL.finditer(mask, body_start, module_end):
                prefix = mask[body_start:candidate.start()]
                prior = prefix.rsplit(";", 1)[-1].strip()
                if prior:
                    continue
                stop = mask.find(";", candidate.end(), module_end)
                if stop >= 0:
                    spans.append((candidate.start(), stop))
            occurrence = 0
            for a, b in spans:
                for offset, param_name, type_text, default, disposition in _decl_items(text, mask, a, b):
                    occurrence += 1
                    line_no = text.count("\n", 0, offset) + 1
                    declarations.append(ParameterDeclaration(
                        path_text, line_no, param_name, type_text, default,
                        disposition, f"{path_text}:{line_no}", name,
                        module_index, occurrence,
                    ))
                    summary[disposition] += 1
    return ParameterLedger(tuple(declarations), summary)


def proposal_ledger(source_files: Iterable[str], *, repo_root: str | None = None) -> ParameterLedger:
    """Return only source defaults classified as known literal proposals."""
    ledger = extract_sv_parameters(source_files, repo_root=repo_root)
    proposals = tuple(d for d in ledger.declarations if d.disposition == DISPOSITION_KNOWN)
    return ParameterLedger(proposals, {DISPOSITION_KNOWN: len(proposals)})
