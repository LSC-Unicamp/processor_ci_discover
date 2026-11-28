"""Static, fail-closed source proposals from pinned Bender and CAPI 2 manifests.

This module inspects metadata only. It does not resolve dependencies, execute
build scripts, or infer a replacement target after an explicit target fails.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml


@dataclass(frozen=True)
class ManifestProposal:
    manager: str
    manifest_path: str
    target_id: str | None
    source_files: tuple[str, ...] = ()
    include_dirs: tuple[str, ...] = ()
    defines: tuple[str, ...] = ()
    status: str = "supported"
    reason: str = ""
    duplicate_paths: tuple[str, ...] = ()
    unsupported_features: tuple[str, ...] = ()


class _Unsupported(ValueError):
    pass


class _Unsafe(ValueError):
    pass


def _safe_path(root: Path, base: Path, name: str) -> str:
    """Return a repository-relative path without following a path outside root."""
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        raise _Unsafe(f"invalid path: {name!r}")
    part = PurePosixPath(name)
    if part.is_absolute() or ".." in part.parts or any(ord(c) < 32 for c in name):
        raise _Unsafe(f"path escapes repository: {name!r}")
    authored = base / name
    resolved = authored.resolve()
    if not resolved.is_relative_to(root):
        raise _Unsafe(f"path escapes repository: {name!r}")
    return authored.relative_to(root).as_posix()


def _strings(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _Unsupported(f"{label} must be a list of strings")
    return value


def _defines(value: Any, label: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        if not all(isinstance(k, str) and (v is None or isinstance(v, (str, int, bool)))
                   for k, v in value.items()):
            raise _Unsupported(f"{label} contains unsupported define values")
        return [k if v is None else f"{k}={v}" for k, v in value.items()]
    return _strings(value, label)


def _bender(data: dict, root: Path, base: Path, target: str | None) -> tuple[list[str], list[str], list[str], str]:
    if data.get("dependencies") or data.get("plugins") or data.get("scripts"):
        raise _Unsupported("dependency or script resolution is required")
    groups = data.get("sources")
    if not isinstance(groups, list):
        raise _Unsupported("Bender sources must be an ordered list")
    named = set()
    for group in groups:
        if isinstance(group, dict) and "target" in group:
            expression = group["target"]
            if not isinstance(expression, str) or not expression.isidentifier():
                raise _Unsupported("Bender target expression is unsupported")
            named.add(expression)
    if target is not None and target not in named:
        raise KeyError(f"explicit target {target!r} is absent")
    selected = target or "default"
    sources: list[str] = []
    includes = [_safe_path(root, base, path) for path in
                _strings(data.get("export_include_dirs"), "export_include_dirs")]
    defines: list[str] = []
    for group in groups:
        if isinstance(group, str):
            sources.append(_safe_path(root, base, group))
            continue
        if not isinstance(group, dict):
            raise _Unsupported("Bender source group is unsupported")
        if set(group) - {"target", "files", "include_dirs", "defines"}:
            raise _Unsupported("Bender source group has unsupported fields")
        if group.get("target") is not None and group["target"] != target:
            continue
        files = group.get("files")
        if files is None:
            raise _Unsupported("Bender source group has no files")
        sources.extend(_safe_path(root, base, path) for path in _strings(files, "source files"))
        includes.extend(_safe_path(root, base, path) for path in
                        _strings(group.get("include_dirs"), "include_dirs"))
        defines.extend(_defines(group.get("defines"), "defines"))
    if not sources:
        raise _Unsupported("selected Bender target has no sources")
    return sources, includes, defines, selected


def _fusesoc(data: dict, root: Path, base: Path, target: str | None) -> tuple[list[str], list[str], list[str], str]:
    targets = data.get("targets")
    filesets = data.get("filesets")
    if not isinstance(targets, dict) or not isinstance(filesets, dict):
        raise _Unsupported("CAPI 2 targets and filesets mappings are required")
    selected = target or "default"
    if selected not in targets:
        if target is not None:
            raise KeyError(f"explicit target {target!r} is absent")
        raise _Unsupported("CAPI 2 has no default target")
    config = targets[selected]
    if not isinstance(config, dict):
        raise _Unsupported("CAPI 2 target must be a mapping")
    if config.get("generate") or data.get("provider") or config.get("parameters"):
        raise _Unsupported("generator, provider or parameter resolution is required")
    names = _strings(config.get("filesets"), "target filesets")
    if not names:
        raise _Unsupported("target has no filesets")
    sources: list[str] = []
    includes: list[str] = []
    defines: list[str] = []
    for name in names:
        fs = filesets.get(name)
        if not isinstance(fs, dict):
            raise _Unsupported(f"missing fileset {name!r}")
        if fs.get("depend") or fs.get("generate"):
            raise _Unsupported("fileset dependency or generator resolution is required")
        default_type = fs.get("file_type")
        if default_type not in (None, "verilogSource", "systemVerilogSource", "vhdlSource"):
            raise _Unsupported(f"unsupported file type {default_type!r}")
        defines.extend(_defines(fs.get("define"), "fileset define"))
        for item in _strings(fs.get("include_dirs"), "fileset include_dirs"):
            includes.append(_safe_path(root, base, item))
        files = fs.get("files")
        if not isinstance(files, list):
            raise _Unsupported(f"fileset {name!r} has no ordered files")
        for item in files:
            if isinstance(item, str):
                path, attributes = item, {}
            elif isinstance(item, dict) and len(item) == 1:
                path, attributes = next(iter(item.items()))
                if attributes is None:
                    attributes = {}
                if not isinstance(attributes, dict):
                    raise _Unsupported("CAPI 2 file attributes must be a mapping")
                if set(attributes) - {"file_type", "is_include_file"}:
                    raise _Unsupported("CAPI 2 file attributes require unsupported handling")
            else:
                raise _Unsupported("CAPI 2 file entry is unsupported")
            kind = attributes.get("file_type", default_type)
            if kind not in (None, "verilogSource", "systemVerilogSource", "vhdlSource"):
                raise _Unsupported(f"unsupported file type {kind!r}")
            resolved = _safe_path(root, base, path)
            if attributes.get("is_include_file"):
                parent = Path(resolved).parent.as_posix()
                if parent not in includes:
                    includes.append(parent)
            else:
                sources.append(resolved)
    if not sources:
        raise _Unsupported("selected CAPI 2 target has no HDL sources")
    return sources, includes, defines, selected


def propose_manifest(repo_root: str, manifest_path: str, manager: str | None = None,
                     target: str | None = None) -> ManifestProposal:
    """Return a safe ordered proposal, or a reason requiring fallback/failure.

    A caller may use heuristic fallback for ``unsupported_manifest`` only when
    no explicit target was required. Other statuses never authorize fallback.
    """
    kind = manager or ("bender" if Path(manifest_path).name == "Bender.yml" else
                       "fusesoc" if manifest_path.endswith(".core") else "unknown")
    result = dict(manager=kind, manifest_path=manifest_path, target_id=target)
    try:
        root = Path(repo_root).resolve(strict=True)
        if not root.is_dir():
            raise _Unsupported("repository root is not a directory")
        path = _safe_path(root, root, manifest_path)
        full = root / path
        if not full.is_file():
            raise _Unsupported("manifest is not a regular file")
        data_text = full.read_text(encoding="utf-8")
        if kind == "fusesoc":
            if not data_text.startswith("CAPI=2:\n"):
                raise _Unsupported("CAPI 2 header is absent")
            data_text = data_text.split("\n", 1)[1]
        elif kind != "bender":
            raise _Unsupported(f"unknown manager {kind!r}")
        data = yaml.safe_load(data_text)
        if not isinstance(data, dict):
            raise _Unsupported("manifest root must be a mapping")
        base = full.parent
        sources, includes, defines, selected = (
            _bender(data, root, base, target) if kind == "bender" else
            _fusesoc(data, root, base, target)
        )
        duplicate = tuple(path for i, path in enumerate(sources) if path in sources[:i])
        return ManifestProposal(kind, path, selected, tuple(sources), tuple(includes),
                                tuple(defines), duplicate_paths=duplicate)
    except _Unsafe as exc:
        return ManifestProposal(**result, status="unsafe_input", reason=str(exc))
    except KeyError as exc:
        return ManifestProposal(**result, status="invalid_explicit_target", reason=str(exc))
    except (OSError, UnicodeError, yaml.YAMLError, _Unsupported) as exc:
        return ManifestProposal(**result, status="unsupported_manifest", reason=str(exc),
                                unsupported_features=(str(exc),))
