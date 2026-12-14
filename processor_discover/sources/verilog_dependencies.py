"""Discover-owned Verilog/SystemVerilog module dependency expansion.

The caller supplies text from its selected frontend preprocessing pass. The
result is a deterministic checkout-local source closure; it is a heuristic
and does not replace a compiler's own include or elaboration checks.
"""

from __future__ import annotations

import os
import re
from pathlib import Path


def search_files(text_lines: str, files: list[str]):
    modules = set()
    pattern = re.compile(r'(\w+)\s*(\w+)\s*\(')

    # Verilog/SystemVerilog module pattern
    module_pattern = re.compile(r'^\s*module\s+(\w+)\s*\(')
    # VHDL entity pattern
    entity_pattern = re.compile(r'^\s*entity\s+(\w+)\s+is\b', re.IGNORECASE)

    extensions = ['.sv', '.v', '.vh', '.vhd', '.vhdl']

    for line in text_lines:
        if line.strip() == '' or line.startswith('`line'):
            continue
        strip = line.strip()
        out = pattern.search(strip)
        module_out = module_pattern.search(strip)
        entity_out = entity_pattern.search(strip)

        # Verilog/SystemVerilog module detection
        if strip.endswith('#('):
            split = strip.split(' ')
            if 'module' in split[0]:
                modules.add(split[1])
            else:
                modules.add(split[0])

        elif ' #(' in strip:
            split = strip.split(' ')
            if 'module' in split[0]:
                modules.add(split[1])
            else:
                modules.add(split[0])
        else:
            if module_out:
                modules.add(module_out.group(1))
            elif entity_out:
                # VHDL entity detected
                modules.add(entity_out.group(1))
            elif out and out.group(1).casefold() not in {
                'module', 'function', 'task', 'if', 'else', 'for', 'while',
                'case', 'always', 'always_comb', 'always_ff', 'always_latch',
            }:
                # Accept complete one-line instantiations as well as headers
                # ending in "(". The former is the common style in small RTL
                # cores and was previously invisible to dependency discovery.
                modules.add(out.group(1))

    found_files = set()

    # Check if we have any VHDL files in the file list
    has_vhdl_files = any(f.lower().endswith(('.vhd', '.vhdl')) for f in files)

    # Create patterns based on file types present
    hdl_file_patterns = {}
    for name in modules:
        # Always create Verilog/SystemVerilog module pattern
        hdl_file_patterns[f'module_{name}'] = re.compile(
            rf'^\s*module\s+{re.escape(name)}\b', re.IGNORECASE | re.MULTILINE
        )
        # Only create VHDL entity pattern if we have VHDL files
        if has_vhdl_files:
            hdl_file_patterns[f'entity_{name}'] = re.compile(
                rf'^\s*entity\s+{re.escape(name)}\s+is\b',
                re.IGNORECASE | re.MULTILINE,
            )

    for file_path in files:
        try:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                if any(
                    pattern.search(content)
                    for pattern in hdl_file_patterns.values()
                ):
                    found_files.add(os.path.abspath(file_path))
        except Exception:
            pass  # ignora erros de leitura

    return sorted(found_files)


def discover_verilog_dependencies(
    preprocessed_lines: list[str], initial_files: list[str], processor_path: str
) -> list[str]:
    """Find the transitive HDL dependency closure from module instantiations."""
    root = Path(processor_path)
    candidates = [
        str(path.resolve())
        for path in root.rglob('*')
        if path.is_file()
        and path.suffix.casefold() in {'.v', '.sv', '.vh'}
        and '.git' not in path.parts
    ]
    selected = {str(Path(path).resolve()) for path in initial_files}
    frontier = list(preprocessed_lines)
    while frontier:
        discovered = set(search_files(frontier, candidates)) - selected
        if not discovered:
            break
        selected.update(discovered)
        frontier = []
        for path in sorted(discovered):
            try:
                frontier.extend(
                    Path(path).read_text(
                        encoding='utf-8', errors='ignore'
                    ).splitlines()
                )
            except OSError:
                continue
    return sorted(selected)
