"""Repository-authored VHDL library and source closure planning.

Recognizes the common lib/<library>/dirs.txt and per-directory vhdlsyn.txt
layout. Manifest files take priority; uniquely referenced source files under
the same library layout can complete an otherwise incomplete manifest.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re

from processor_discover.sources.source_order import _vhdl_code


_PACKAGE = re.compile(r"\bpackage\s+(?!body\b)([a-z]\w*)\s+is\b", re.I)
_PACKAGE_BODY = re.compile(r"\bpackage\s+body\s+([a-z]\w*)\s+is\b", re.I)
_ENTITY = re.compile(r"\bentity\s+([a-z]\w*)\s+is\b", re.I)
_LIBRARY_DECL = re.compile(r"\blibrary\s+([a-z]\w*)\s*;", re.I)
_QUALIFIED_UNIT = re.compile(r"\b([a-z]\w*)\.([a-z]\w*)\.[a-z]\w*\b", re.I)
_USE_UNIT = re.compile(r"\buse\s+([a-z]\w*)\.([a-z]\w*)\s*;", re.I)
_DIRECT_ENTITY = re.compile(r"\bentity\s+([a-z]\w*)\.([a-z]\w*)\b", re.I)
_COMPONENT_INSTANCE = re.compile(
    r"\b[a-z]\w*\s*:\s*([a-z]\w*)\s+(?:generic|port)\s+map\s*\(", re.I
)


@dataclass(frozen=True)
class LibraryPlan:
    files: tuple[str, ...]
    libraries: dict[str, str]
    top_library: str


def _tokens(path: Path, limit: int = 65536) -> list[str]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"unavailable manifest: {path}")
    result: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        result.extend(line.split("#", 1)[0].split())
    if len(result) > 4096:
        raise ValueError("manifest has too many entries")
    return result


def plan_vhdl_libraries(repo_root: str, top_file: str) -> LibraryPlan | None:
    root = Path(repo_root).resolve()
    lib_root = root / "lib"
    top = (root / top_file).resolve()
    if not top.is_relative_to(root) or not top.is_file() or not lib_root.is_dir():
        return None
    if len(Path(top_file).parts) < 3 or Path(top_file).parts[0] != "lib":
        return None
    paths: list[str] = []
    libraries: dict[str, str] = {}
    try:
        for library_dir in sorted(lib_root.iterdir()):
            if not library_dir.is_dir() or library_dir.is_symlink():
                continue
            library = library_dir.name
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", library):
                continue
            dirs_file = library_dir / "dirs.txt"
            if not dirs_file.is_file():
                continue
            for directory_name in _tokens(dirs_file):
                part = PurePosixPath(directory_name)
                if part.is_absolute() or ".." in part.parts or "\\" in directory_name:
                    raise ValueError("unsafe library directory")
                directory = (library_dir / directory_name).resolve()
                if not directory.is_relative_to(library_dir):
                    raise ValueError("library directory escapes root")
                for manifest_name in ("vhdlsyn.txt", "vhdlsim.txt"):
                    manifest = directory / manifest_name
                    if not manifest.is_file():
                        continue
                    for file_name in _tokens(manifest):
                        if file_name == "vhdlstd=93":
                            continue
                        part = PurePosixPath(file_name)
                        if (part.is_absolute() or ".." in part.parts or "\\" in file_name
                                or part.suffix.lower() not in {".vhd", ".vhdl"}):
                            raise ValueError("unsafe or non-VHDL manifest entry")
                        source = (directory / file_name).resolve()
                        if not source.is_relative_to(root):
                            raise ValueError("escaping VHDL source")
                        # Some upstream manifests list optional technology
                        # files absent from this checkout.
                        if not source.is_file():
                            continue
                        relative = source.relative_to(root).as_posix()
                        if relative in libraries:
                            if libraries[relative] != library:
                                raise ValueError("conflicting VHDL library assignment")
                            continue
                        libraries[relative] = library
                        paths.append(relative)
    except (OSError, UnicodeError, ValueError):
        return None
    if top_file not in libraries or len(paths) > 4096:
        return None

    # A repository may keep optional simulation helpers outside vhdlsyn/vhdlsim
    # or omit a directory from dirs.txt. They are candidates only when a
    # selected file names their package/entity; the authored manifests retain
    # priority over alternative implementations.
    manifest_paths = set(paths)
    for library_dir in sorted(lib_root.iterdir()):
        if not library_dir.is_dir() or library_dir.is_symlink() or not (library_dir / "dirs.txt").is_file():
            continue
        for source in sorted(library_dir.rglob("*.vhd")):
            if source.is_symlink() or not source.resolve().is_relative_to(root):
                continue
            relative = source.relative_to(root).as_posix()
            if relative not in libraries:
                libraries[relative] = library_dir.name
                paths.append(relative)
    if len(paths) > 4096:
        return None

    packages: dict[tuple[str, str], set[str]] = defaultdict(set)
    bodies: dict[tuple[str, str], set[str]] = defaultdict(set)
    entities: dict[tuple[str, str], set[str]] = defaultdict(set)
    contents: dict[str, str] = {}
    for path in paths:
        source = root / path
        if source.stat().st_size > 1024 * 1024:
            return None
        code = _vhdl_code(source.read_text(encoding="utf-8", errors="replace"))
        available_libraries = set(libraries.values()) | {"ieee", "std", "synopsys", "work"}
        if any(match.group(1).lower() not in available_libraries
               for match in _LIBRARY_DECL.finditer(code)) and path != top_file:
            continue
        contents[path] = code
        library = libraries[path]
        for match in _PACKAGE.finditer(code):
            packages[(library, match.group(1).lower())].add(path)
        for match in _PACKAGE_BODY.finditer(code):
            bodies[(library, match.group(1).lower())].add(path)
        for match in _ENTITY.finditer(code):
            entities[(library, match.group(1).lower())].add(path)

    prerequisites: dict[str, set[str]] = defaultdict(set)

    def choose(providers: set[str], consumer: str, related: set[str] = frozenset()) -> str | None:
        if len(providers) == 1:
            return next(iter(providers))
        authored = providers & manifest_paths
        if len(authored) == 1:
            return next(iter(authored))
        nearby = {path for path in providers if Path(path).parent in {Path(item).parent for item in related}}
        if len(nearby) == 1:
            return next(iter(nearby))
        return None

    for path, code in contents.items():
        library = libraries[path]
        related_packages: set[str] = set()
        for match in _QUALIFIED_UNIT.finditer(code):
            named_library = match.group(1).lower()
            key = (library if named_library == "work" else named_library,
                   match.group(2).lower())
            providers = packages.get(key, set())
            provider = choose(providers, path)
            if provider:
                related_packages.add(provider)
                prerequisites[path].add(provider) if provider != path else None
                body = choose(bodies.get(key, set()), path)
                if body and body not in {path, provider}:
                    prerequisites[path].add(body)
        for match in _USE_UNIT.finditer(code):
            named_library = match.group(1).lower()
            key = (library if named_library == "work" else named_library,
                   match.group(2).lower())
            provider = choose(packages.get(key, set()) | entities.get(key, set()),
                              path, related_packages)
            if provider and provider != path:
                prerequisites[path].add(provider)
        for match in _DIRECT_ENTITY.finditer(code):
            named_library = match.group(1).lower()
            providers = entities.get((library if named_library == "work" else named_library,
                                      match.group(2).lower()), set())
            provider = choose(providers, path, related_packages)
            if provider and provider != path:
                prerequisites[path].add(provider)
        for match in _COMPONENT_INSTANCE.finditer(code):
            name = match.group(1).lower()
            providers = entities.get((library, name), set())
            if not providers:
                matches = [p for (lib, entity), ps in entities.items() if entity == name for p in ps]
                providers = set(matches)
            provider = choose(providers, path, related_packages)
            if provider and provider != path:
                prerequisites[path].add(provider)
    for key, providers in bodies.items():
        body = choose(providers, "")
        declaration = choose(packages.get(key, set()), "")
        if body and declaration and body != declaration:
            prerequisites[body].add(declaration)

    required = {top_file}
    frontier = [top_file]
    while frontier:
        for prerequisite in prerequisites[frontier.pop()]:
            if prerequisite not in required:
                required.add(prerequisite)
                frontier.append(prerequisite)
    index = {path: number for number, path in enumerate(paths)}
    order: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(path: str) -> None:
        if path in visiting:
            raise ValueError("cyclic VHDL dependency")
        if path in visited:
            return
        visiting.add(path)
        for prerequisite in sorted(prerequisites[path] & required, key=index.__getitem__):
            visit(prerequisite)
        visiting.remove(path)
        visited.add(path)
        order.append(path)

    try:
        for path in sorted(required, key=index.__getitem__):
            visit(path)
    except ValueError:
        return None
    return LibraryPlan(tuple(order), {path: libraries[path] for path in order}, libraries[top_file])
