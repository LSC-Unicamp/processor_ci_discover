"""Conservative SV/Verilog compilation input evidence from captured argv.

Only captured tokens enter effective ordered lists. Unmatched authored inputs
are separate evidence. An explicit argv token cannot establish a tool default.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

_SOURCES = {'.sv', '.v', '.svh', '.vh'}
_LANGUAGE = {'--language', '--std'}


@dataclass
class SwitchRecord:
    """One exact argv token or an unmatched authored selection."""
    switch: str
    origin: str
    provenance: str
    status: str
    evidence: Optional[str] = None
    observed: bool = True


@dataclass
class BuildSwitchRecord:
    """Effective argv and separate unmatched authored evidence."""
    invocation_id: str
    outcome: str
    switches: list[SwitchRecord] = field(default_factory=list)
    unmatched_authored: list[SwitchRecord] = field(default_factory=list)
    source_files: list[str] = field(default_factory=list)
    include_dirs: list[str] = field(default_factory=list)
    defines: list[str] = field(default_factory=list)
    language_flags: list[str] = field(default_factory=list)
    unknown_switches: list[str] = field(default_factory=list)


def _define_value(token: str) -> str:
    return token[2:] if token.startswith('-D') else token[len('+define+'):]


def _kind(token: str, language_value: bool) -> str:
    if language_value or token in _LANGUAGE or any(token.startswith(f + '=') for f in _LANGUAGE):
        return 'language'
    if token.startswith('-I') and len(token) > 2:
        return 'include_dir'
    if (token.startswith('-D') and len(token) > 2) or (token.startswith('+define+') and len(token) > 8):
        return 'define'
    if os.path.splitext(token)[1] in _SOURCES:
        return 'source_file'
    return 'other'


def classify_switch(
    argv: Sequence[str], *,
    authored_include_dirs: Optional[Sequence[str]] = None,
    authored_defines: Optional[Sequence[str]] = None,
    authored_source_files: Optional[Sequence[str]] = None,
    discover_control_flags: Optional[Sequence[str]] = None,
) -> list[SwitchRecord]:
    """Classify each exact argv token, then mark absent authored inputs.

    A listed Discover language flag covers its immediately following value.
    A full ``--language VALUE`` declaration also identifies that pair.
    """
    includes = list(authored_include_dirs or ())
    defines = list(authored_defines or ())
    sources = list(authored_source_files or ())
    controls = set(discover_control_flags or ())
    seen_includes: set[str] = set()
    seen_defines: set[str] = set()
    seen_sources: set[str] = set()
    names = {d.split('=', 1)[0] for d in defines}
    records: list[SwitchRecord] = []
    for index, token in enumerate(argv):
        previous = argv[index - 1] if index else ''
        language_value = previous in _LANGUAGE and not token.startswith(('-', '+'))
        kind = _kind(token, language_value)
        authored = contradiction = False
        if kind == 'include_dir':
            value = token[2:]
            seen_includes.add(value)
            authored = value in includes
        elif kind == 'define':
            value = _define_value(token)
            seen_defines.add(value)
            authored = value in defines
            contradiction = value.split('=', 1)[0] in names and not authored
        elif kind == 'source_file':
            seen_sources.add(token)
            authored = token in sources
        control = token in controls or (language_value and (
            previous in controls or f'{previous} {token}' in controls
        )) or (token in _LANGUAGE and index + 1 < len(argv) and
               not argv[index + 1].startswith(('-', '+')) and
               f'{token} {argv[index + 1]}' in controls)
        if contradiction or (authored and control):
            provenance, status = 'unknown', 'mismatch'
            evidence = 'Conflicting authored and captured/control evidence'
        elif authored:
            provenance, status = 'authored_selection', 'confirmed'
            evidence = 'Authored selection matched captured argv'
        elif control:
            provenance, status = 'discover_control', 'confirmed'
            evidence = 'Explicit Discover control matched captured argv'
        else:
            provenance, status = 'unknown', 'unknown'
            evidence = 'Captured token has no origin evidence'
        records.append(SwitchRecord(token, kind, provenance, status, evidence))
    for value in includes:
        if value not in seen_includes:
            records.append(SwitchRecord('-I' + value, 'include_dir', 'unknown', 'unsupported',
                                        'Authored include absent from captured argv', False))
    for value in defines:
        if value not in seen_defines:
            records.append(SwitchRecord('-D' + value, 'define', 'unknown', 'unsupported',
                                        'Authored define absent from captured argv', False))
    for value in sources:
        if value not in seen_sources:
            records.append(SwitchRecord(value, 'source_file', 'unknown', 'unsupported',
                                        'Authored source absent from captured argv', False))
    return records


def aggregate_switches(records: Sequence[SwitchRecord], invocation_id: str = '',
                       outcome: str = 'skipped') -> BuildSwitchRecord:
    """Aggregate observed argv only; keep authored gaps separate."""
    result = BuildSwitchRecord(invocation_id, outcome)
    categories = {'source_file': result.source_files, 'include_dir': result.include_dirs,
                  'define': result.defines, 'language': result.language_flags}
    for record in records:
        if not record.observed:
            result.unmatched_authored.append(record)
            continue
        result.switches.append(record)
        if record.origin in categories:
            categories[record.origin].append(record.switch)
        if record.provenance == 'unknown':
            result.unknown_switches.append(record.switch)
    return result


def analyse_invocation(invocation: Any, *,
                       authored_include_dirs: Optional[Sequence[str]] = None,
                       authored_defines: Optional[Sequence[str]] = None,
                       authored_source_files: Optional[Sequence[str]] = None,
                       discover_control_flags: Optional[Sequence[str]] = None) -> BuildSwitchRecord:
    """Analyse a captured invocation object or mapping."""
    if isinstance(invocation, dict):
        argv = invocation.get('argv') or []
        invocation_id = invocation.get('invocation_id', '')
        outcome = invocation.get('outcome', 'skipped')
    else:
        argv = getattr(invocation, 'argv', None) or []
        invocation_id = getattr(invocation, 'invocation_id', '')
        outcome = getattr(invocation, 'outcome', 'skipped')
    records = classify_switch(argv, authored_include_dirs=authored_include_dirs,
                              authored_defines=authored_defines,
                              authored_source_files=authored_source_files,
                              discover_control_flags=discover_control_flags)
    return aggregate_switches(records, invocation_id, outcome)


def analyse_invocations(invocations: Sequence[Any], **kwargs: Any) -> list[BuildSwitchRecord]:
    """Analyse captures independently in supplied order."""
    return [analyse_invocation(invocation, **kwargs) for invocation in invocations]
