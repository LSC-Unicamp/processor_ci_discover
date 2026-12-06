"""Deterministic HDL source-order planner (D3-D).

Pure static planner that orders HDL source files for compilation.  It
preserves manifest-authored order when trusted, otherwise infers
prerequisite edges from package declarations and imports (SystemVerilog)
or package declarations and use clauses (VHDL), topologically sorts
prerequisites before consumers with normalised-path tie-breaking, and
produces structured diagnostics for duplicates, missing includes, path
escapes, missing source files and cycles.

No subprocess calls, no network access, no repository writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Diagnostic:
    """A single structured diagnostic emitted by the planner."""
    code: str          # short machine-readable code
    path: str          # file or "" for global diagnostics
    details: str       # human-readable explanation


@dataclass(frozen=True)
class Edge:
    """A prerequisite->consumer edge with provenance."""
    prerequisite: str  # repo-relative path of the prerequisite
    consumer: str      # repo-relative path of the consumer
    kind: str          # "sv_package_import" | "vhdl_package_use"
    evidence: str      # short description of the detected evidence


@dataclass(frozen=True)
class SourcePlan:
    """Immutable result of ``order_sources``."""
    effective_files: tuple[str, ...]       # ordered, deduplicated source paths
    ordered_include_dirs: tuple[str, ...]  # include directories (deduplicated)
    ordered_defines: tuple[str, ...]       # defines (deduplicated)
    edges: tuple[Edge, ...]               # prerequisite->consumer edges
    diagnostics: tuple[Diagnostic, ...]   # structured diagnostics


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# -- path safety -----------------------------------------------------------

_CONTROL_RE = re.compile(r"[\x00-\x1f]")


def _validate_path(repo_root: Path, name: str) -> str:
    """Return a normalised repository-relative path or raise ``ValueError``.

    Rejects path-escape attempts (absolute paths, ``..`` components,
    control characters, backslashes) and normalises to POSIX separators.
    """
    if not isinstance(name, str) or not name:
        raise ValueError(f"empty path")
    if "\\" in name or _CONTROL_RE.search(name):
        raise ValueError(f"path contains control characters or backslashes: {name!r}")
    part = PurePosixPath(name)
    if part.is_absolute() or ".." in part.parts:
        raise ValueError(f"path escapes repository: {name!r}")
    authored = repo_root / name
    resolved = authored.resolve()
    if not resolved.is_relative_to(repo_root):
        raise ValueError(f"path escapes repository: {name!r}")
    return authored.relative_to(repo_root).as_posix()


# -- file language detection -----------------------------------------------

def _language(path: str) -> str:
    """Return ``'sv'``, ``'vhd'``, ``'verilog'`` or ``'unknown'``."""
    ext = Path(path).suffix.lower()
    if ext in (".sv", ".svh"):
        return "sv"
    if ext in (".vhd", ".vhdl"):
        return "vhd"
    if ext in (".v", ".vh"):
        return "verilog"
    return "unknown"


# -- static pattern matching (no file reads) --------------------------------

# SystemVerilog package declaration: `package pkg_name;`
_SV_PKG_DECL_RE = re.compile(
    r"\bpackage\s+([\w][\w\d_]*)\s*;", re.IGNORECASE
)
# SystemVerilog import: `import pkg_name::*;`
_SV_IMPORT_RE = re.compile(
    r"\bimport\s+([\w][\w\d_]*)\s*::\s*\*", re.IGNORECASE
)
# SystemVerilog package:: qualifier use (e.g. `P::something`)
_SV_PKG_QUALIFIER_RE = re.compile(
    r"\b([\w][\w\d_]*)\s*::\s*\w", re.IGNORECASE
)

# VHDL package declaration: `package pkg_name is`
_VHD_PKG_DECL_RE = re.compile(
    r"\bpackage\s+([\w][\w\d_]*)\s+is\b", re.IGNORECASE
)
# VHDL package body: `package body pkg_name is`
_VHD_PKG_BODY_RE = re.compile(
    r"\bpackage\s+body\s+([\w][\w\d_]*)\s+is\b", re.IGNORECASE
)
# VHDL use clause: `use work.pkg_name.all;` or `use work.pkg_name.*;`
_VHD_USE_RE = re.compile(
    r"\buse\s+work\.([\w][\w\d_]*)\s*(?:\.\w+)?\s*;", re.IGNORECASE
)
_VHD_ENTITY_DECL_RE = re.compile(
    r"\bentity\s+([A-Za-z][A-Za-z0-9_]*)\s+is\b", re.IGNORECASE
)
_VHD_DIRECT_ENTITY_RE = re.compile(
    r"\bentity\s+work\.([A-Za-z][A-Za-z0-9_]*)\b", re.IGNORECASE
)


def _vhdl_code(content: str) -> str:
    """Mask VHDL comments and strings before identifying dependencies."""
    result = list(content)
    index = 0
    while index < len(content):
        if content.startswith("--", index):
            end = content.find("\n", index)
            end = len(content) if end < 0 else end
            for position in range(index, end):
                result[position] = " "
            index = end
        elif content[index] == '"':
            end = index + 1
            while end < len(content):
                if content[end] == '"':
                    if end + 1 < len(content) and content[end + 1] == '"':
                        end += 2
                    else:
                        end += 1
                        break
                else:
                    end += 1
            for position in range(index, min(end, len(content))):
                if content[position] != "\n":
                    result[position] = " "
            index = end
        else:
            index += 1
    return "".join(result)

# Include directive: `` `include "path" `` or `` `include <path> ``
_INCLUDE_DIRECTIVE_RE = re.compile(
    r"`include\s+[\"<]([^\">]+)[\">]"
)


def _read_file_safe(path: Path) -> str | None:
    """Read a file's contents, returning ``None`` on any I/O error."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _extract_sv_packages(content: str) -> tuple[set[str], set[str]]:
    """Return (declared_package_names, imported_package_names)."""
    declared: set[str] = set()
    imported: set[str] = set()
    for m in _SV_PKG_DECL_RE.finditer(content):
        declared.add(m.group(1).lower())
    for m in _SV_IMPORT_RE.finditer(content):
        imported.add(m.group(1).lower())
    for m in _SV_PKG_QUALIFIER_RE.finditer(content):
        imported.add(m.group(1).lower())
    return declared, imported


def _extract_vhdl_packages(content: str) -> tuple[set[str], set[str]]:
    """Return (declared_package_names, used_package_names)."""
    declared: set[str] = set()
    used: set[str] = set()
    for m in _VHD_PKG_DECL_RE.finditer(content):
        declared.add(m.group(1).lower())
    for m in _VHD_USE_RE.finditer(content):
        used.add(m.group(1).lower())
    return declared, used


def _collect_include_paths(content: str) -> list[str]:
    """Return include-path references found in the content."""
    return list(_INCLUDE_DIRECTIVE_RE.findall(content))


# -- topological sort -------------------------------------------------------

def _topo_sort(
    nodes: list[str],
    edges: list[tuple[str, str]],
    input_order: list[str],
) -> tuple[list[str], bool]:
    """Topological sort with normalized repository-path tie breaking.

    Returns a 2-tuple ``(sorted_files, has_cycle)``.  When *has_cycle* is
    *True* the returned list is the original *input_order* (filtered to
    *nodes*) so that callers can decide failure handling.
    """
    # Build adjacency and in-degree
    in_degree: dict[str, int] = {n: 0 for n in nodes}
    adj: dict[str, list[str]] = {n: [] for n in nodes}
    for src, dst in edges:
        if src in in_degree and dst in in_degree:
            adj[src].append(dst)
            in_degree[dst] += 1

    # Paths have already been normalized to repository-relative POSIX form.
    # Input order is retained only on a cycle or for trusted manifest order.
    queue: list[str] = sorted(
        [n for n in nodes if in_degree[n] == 0],
    )
    result: list[str] = []

    while queue:
        node = queue.pop(0)
        result.append(node)
        for neighbour in adj[node]:
            in_degree[neighbour] -= 1
            if in_degree[neighbour] == 0:
                # Insert in lexical path order for a stable zero-degree tie.
                inserted = False
                for i, q_item in enumerate(queue):
                    if neighbour < q_item:
                        queue.insert(i, neighbour)
                        inserted = True
                        break
                if not inserted:
                    queue.append(neighbour)

    has_cycle = len(result) != len(nodes)
    if has_cycle:
        # Return original input order (filtered to nodes)
        return [n for n in input_order if n in set(nodes)], True
    return result, False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def order_sources(
    repo_root: str,
    source_files: Iterable[str],
    *,
    trust_manifest_order: bool = False,
    include_dirs: Iterable[str] = (),
    defines: Iterable[str] = (),
) -> SourcePlan:
    """Order HDL source files deterministically.

    Parameters
    ----------
    repo_root:
        Absolute path to the repository root directory.
    source_files:
        Ordered repository-relative HDL file paths (may contain
        duplicates).  Paths are validated against *repo_root*.
    trust_manifest_order:
        When *True* the first-occurrence authored order is preserved
        and duplicates are diagnosed but otherwise left alone.
        When *False* package-prerequisite edges are inferred and a
        topological sort is attempted.
    include_dirs:
        Explicit include directories (passed through, deduplicated).
    defines:
        Explicit preprocessor defines (passed through, deduplicated).

    Returns
    -------
    SourcePlan
        Immutable plan carrying effective file order, includes, defines,
        prerequisite edges with provenance, and structured diagnostics.

    Raises
    ------
    ValueError
        On path-escape or I/O error reading *repo_root*.
    """
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise ValueError(f"repository root is not a directory: {repo_root!r}")

    # Normalise and validate paths (deduplicate keeping first occurrence)
    seen: set[str] = set()
    unique_files: list[str] = []
    diagnostics: list[Diagnostic] = []

    for path in source_files:
        try:
            norm = _validate_path(root, path)
        except ValueError as exc:
            diagnostics.append(Diagnostic(
                code="path_escape",
                path=str(path),
                details=str(exc),
            ))
            continue
        if norm not in seen:
            seen.add(norm)
            unique_files.append(norm)
        else:
            diagnostics.append(Diagnostic(
                code="duplicate_path",
                path=norm,
                details=f"duplicate entry at position {unique_files.index(norm)} and later",
            ))

    # Validate that every unique file exists
    valid_files: list[str] = []
    for f in unique_files:
        if not (root / f).is_file():
            diagnostics.append(Diagnostic(
                code="missing_source_file",
                path=f,
                details="source file does not exist on disk",
            ))
        else:
            valid_files.append(f)

    effective_files = tuple(valid_files)
    checked_includes = []
    for path in include_dirs:
        try:
            normalized = _validate_path(root, path)
        except ValueError as exc:
            diagnostics.append(Diagnostic("path_escape", str(path), str(exc)))
            continue
        if not (root / normalized).is_dir():
            diagnostics.append(Diagnostic("missing_include_dir", normalized, "include directory is absent"))
        if normalized not in checked_includes:
            checked_includes.append(normalized)
    ordered_include_dirs = tuple(checked_includes)
    ordered_defines = tuple(dict.fromkeys(defines))

    # Includes are looked up relative to their source and explicit include
    # directories. They need not themselves be compilation units.
    contents: dict[str, str] = {}
    for f in valid_files:
        content = _read_file_safe(root / f)
        if content is None:
            diagnostics.append(Diagnostic("unreadable_source", f, "source could not be read"))
            continue
        contents[f] = content
        for inc in _collect_include_paths(content):
            if not inc or Path(inc).is_absolute() or "\\" in inc or _CONTROL_RE.search(inc):
                diagnostics.append(Diagnostic("path_escape", f, f"unsafe include {inc!r}"))
                continue
            locations = [root / Path(f).parent, *(root / name for name in ordered_include_dirs)]
            escaped = False
            for base in locations:
                candidate = (base / inc).resolve()
                if not candidate.is_relative_to(root):
                    escaped = True
                    if candidate.is_file():
                        diagnostics.append(Diagnostic("path_escape", f, f"include escapes repository: {inc!r}"))
                        break
                    continue
                if not candidate.is_file():
                    continue
                break
            else:
                # An authored relative include can be rooted at the parent of
                # an already observed header directory. Infer that -I only
                # when every matching parent resolves to the same in-root
                # file; keep trusted manifest inputs exactly as authored.
                inferred: list[tuple[str, Path]] = []
                if not trust_manifest_order:
                    for directory in sorted(set(checked_includes)):
                        parent = Path(directory).parent.as_posix()
                        if parent == directory or parent in checked_includes:
                            continue
                        base = (root / parent).resolve()
                        candidate = (base / inc).resolve()
                        if base.is_relative_to(root) and candidate.is_relative_to(root) and candidate.is_file():
                            inferred.append((parent, candidate))
                if inferred and len({target for _, target in inferred}) == 1:
                    parent = inferred[0][0]
                    checked_includes.append(parent)
                    ordered_include_dirs = tuple(checked_includes)
                elif escaped:
                    diagnostics.append(Diagnostic("path_escape", f, f"include escapes repository: {inc!r}"))
                else:
                    diagnostics.append(Diagnostic("missing_include", f, f"include path {inc!r} is absent"))

    # -- trusted manifest order -------------------------------------------
    if trust_manifest_order:
        return SourcePlan(
            effective_files=effective_files,
            ordered_include_dirs=ordered_include_dirs,
            ordered_defines=ordered_defines,
            edges=(),
            diagnostics=tuple(diagnostics),
        )

    # -- infer prerequisite edges -----------------------------------------
    edges_list: list[Edge] = []
    # Map package name -> file that declares it
    pkg_decl_file: dict[str, str] = {}
    # Map file -> set of package names it imports/uses
    pkg_imports: dict[str, set[str]] = {}
    entity_declarations: dict[str, set[str]] = {}
    direct_entity_uses: dict[str, set[str]] = {}

    for f, content in contents.items():
        lang = _language(f)

        if lang == "sv":
            declared, imported = _extract_sv_packages(content)
            for pkg in sorted(declared):
                if pkg in pkg_decl_file and pkg_decl_file[pkg] != f:
                    diagnostics.append(Diagnostic("ambiguous_package", f, f"{pkg} also declared in {pkg_decl_file[pkg]}"))
                else:
                    pkg_decl_file[pkg] = f
            if imported:
                pkg_imports[f] = imported
        elif lang == "vhd":
            code = _vhdl_code(content)
            declared, used = _extract_vhdl_packages(code)
            for pkg in sorted(declared):
                if pkg in pkg_decl_file and pkg_decl_file[pkg] != f:
                    diagnostics.append(Diagnostic("ambiguous_package", f, f"{pkg} also declared in {pkg_decl_file[pkg]}"))
                else:
                    pkg_decl_file[pkg] = f
            if used:
                pkg_imports[f] = used
            for match in _VHD_ENTITY_DECL_RE.finditer(code):
                entity_declarations.setdefault(match.group(1).lower(), set()).add(f)
            direct_entity_uses[f] = {
                match.group(1).lower() for match in _VHD_DIRECT_ENTITY_RE.finditer(code)
            }

    # Build edges: import/used -> declaring file
    for f, pkgs in pkg_imports.items():
        for pkg in sorted(pkgs):
            decl = pkg_decl_file.get(pkg)
            if decl is not None and decl != f:
                edges_list.append(Edge(
                    prerequisite=decl,
                    consumer=f,
                    kind="sv_package_import" if _language(f) == "sv" else "vhdl_package_use",
                    evidence=f"{pkg!r} declared in {decl}, imported/used in {f}",
                ))

    # Direct entity instantiations require the provider to be analyzed first.
    # A duplicate entity name has no safe static provider; the compiler can
    # still diagnose that candidate without silently choosing one here.
    for consumer, names in direct_entity_uses.items():
        for name in sorted(names):
            providers = entity_declarations.get(name, set())
            if len(providers) == 1:
                provider = next(iter(providers))
                if provider != consumer:
                    edges_list.append(Edge(
                        prerequisite=provider, consumer=consumer,
                        kind="vhdl_direct_entity",
                        evidence=f"entity work.{name} in {consumer}",
                    ))

    # -- topological sort -------------------------------------------------
    sorted_files, has_cycle = _topo_sort(
        list(effective_files),
        [(e.prerequisite, e.consumer) for e in edges_list],
        list(effective_files),
    )
    if has_cycle:
        diagnostics.append(Diagnostic(
            code="cycle_detected",
            path="",
            details="cyclic prerequisite edges detected; input order retained",
        ))
    effective_files = tuple(sorted_files)

    return SourcePlan(
        effective_files=effective_files,
        ordered_include_dirs=ordered_include_dirs,
        ordered_defines=ordered_defines,
        edges=tuple(edges_list),
        diagnostics=tuple(diagnostics),
    )
