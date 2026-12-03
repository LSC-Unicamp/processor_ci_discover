"""Phase 7B — Pure FuseSoC/CAPI 2 target and stage source proposal helper.

This module inspects a CAPI 2 ``.core`` manifest statically. It does not
resolve dependencies, execute build scripts, or infer a replacement target
after an explicit target fails.

Public interface
----------------

``propose_fusesoc_targets``
    Parse a CAPI 2 manifest and return a ``Phase7FuseSoCResult`` describing
    every top-level target, its fileset closure, per-file VHDL library
    metadata (when declared), include directories, defines, language
    classification, and a stage label.  Unsupported features are classified
    rather than silently ignored.

Design notes for High integration
----------------------------------

* The returned ``Phase7FuseSoCResult`` is an immutable snapshot that can be
  forwarded directly to the source planner (``source_order.order_sources``)
  or to the neutral writer once reviewed.
* ``evidence_source`` always points at the manifest file that produced the
  data, enabling traceability.
* ``unsupported_features`` on every target carries a stable list of reasons
  so that later integration can decide per-target policy without re-parsing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Internal exception types — mirrors manifest_proposals.py conventions
# ---------------------------------------------------------------------------


class _Unsupported(ValueError):
    """Feature present in the manifest that this adapter cannot handle."""


class _Unsafe(ValueError):
    """Path or input that would escape the repository."""


class _MissingTarget(KeyError):
    """An explicitly requested target does not exist in the manifest."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FileEntry:
    """A single HDL source file extracted from a fileset.

    Attributes
    ----------
    path : str
        Repository-relative path (POSIX).
    file_type : str | None
        CAPI 2 ``file_type`` value (e.g. ``vhdlSource``).
    vhdl_library : str | None
        Per-file VHDL library name when the ``vhdl_library`` attribute is
        present in the CAPI 2 file entry.  *None* when the file is not VHDL
        or when no library is declared.
    """
    path: str
    file_type: str | None
    vhdl_library: str | None = None


@dataclass(frozen=True)
class TargetProposal:
    """Metadata extracted for a single CAPI 2 target.

    Attributes
    ----------
    target_id : str
        The target name from the manifest.
    filesets : tuple[str, ...]
        Ordered list of fileset names referenced by this target.
    sources : tuple[FileEntry, ...]
        Ordered source files with type and VHDL library metadata.
    include_dirs : tuple[str, ...]
        Deduplicated include directories collected from all referenced
        filesets.
    defines : tuple[str, ...]
        Deduplicated defines collected from all referenced filesets.
    language : str
        Primary language classification: ``"sv"``, ``"verilog"``, ``"vhd"``,
        or ``"mixed"`` when both VHDL and Verilog/SystemVerilog are present.
    stage : str
        ``"synthesis"`` for the ``synth`` target, ``"simulation"`` for the
        ``sim`` target, or ``"other"`` for any additional target.
    unsupported_features : tuple[str, ...]
        Reasons this target cannot be used as-is (e.g. generator, provider).
    """
    target_id: str
    filesets: tuple[str, ...]
    sources: tuple[FileEntry, ...]
    include_dirs: tuple[str, ...]
    defines: tuple[str, ...]
    language: str
    stage: str
    unsupported_features: tuple[str, ...] = ()


@dataclass(frozen=True)
class Phase7FuseSoCResult:
    """Immutable result of parsing a CAPI 2 manifest.

    Attributes
    ----------
    manifest_path : str
        Repository-relative path to the ``.core`` manifest.
    core_name : str | None
        CAPI 2 ``name`` field (VLNV) when present.
    targets : tuple[TargetProposal, ...]
        One entry per top-level target in the manifest.
    core_level_features : tuple[str, ...]
        Unsupported features detected at the core level (provider, generate,
        parameters).  These apply to every target.
    evidence_source : str
        Absolute path to the manifest file used as evidence.
    """
    manifest_path: str
    core_name: str | None
    targets: tuple[TargetProposal, ...]
    core_level_features: tuple[str, ...] = ()
    evidence_source: str = ""


# ---------------------------------------------------------------------------
# Path helpers (reuse pattern from manifest_proposals.py)
# ---------------------------------------------------------------------------

_CONTROL_RE = re.compile(r"[\x00-\x1f]")


def _safe_path(root: Path, base: Path, name: str) -> str:
    """Return a repository-relative path without following outside *root*.

    Raises ``_Unsafe`` on escape attempts.
    """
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


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _strings(value: Any, label: str) -> list[str]:
    """Normalize a value to a list of strings.

    Raises ``_Unsupported`` when the value is not ``None`` and not a list
    of strings.
    """
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _Unsupported(f"{label} must be a list of strings")
    return value


def _defines(value: Any, label: str) -> list[str]:
    """Normalize defines to ``KEY`` or ``KEY=VALUE`` strings.

    Accepts a list of strings or a mapping of string keys to
    ``None``/``str``/``int``/``bool`` values.
    """
    if value is None:
        return []
    if isinstance(value, dict):
        if not all(isinstance(k, str) and (v is None or isinstance(v, (str, int, bool)))
                   for k, v in value.items()):
            raise _Unsupported(f"{label} contains unsupported define values")
        return [k if v is None else f"{k}={v}" for k, v in value.items()]
    return _strings(value, label)


# ---------------------------------------------------------------------------
# Core-level feature detection
# ---------------------------------------------------------------------------

def _detect_core_features(data: dict) -> tuple[list[str], bool]:
    """Check the top-level manifest for unsupported core features.

    Returns (feature_list, has_generate) where *has_generate* indicates
    whether the core-level ``generate`` key is present.
    """
    features: list[str] = []
    has_generate = False

    if data.get("provider"):
        features.append("provider")
    if data.get("generate"):
        has_generate = True
        features.append("generate")
    if data.get("parameters"):
        features.append("parameters")

    return features, has_generate


# ---------------------------------------------------------------------------
# Fileset extraction
# ---------------------------------------------------------------------------

def _parse_fileset(
    name: str,
    fs: dict,
    root: Path,
    base: Path,
) -> tuple[list[FileEntry], list[str], list[str]]:
    """Extract sources, includes and defines from a single fileset.

    Returns (files, includes, defines).
    """
    default_type = fs.get("file_type")
    # Only accept known file types; reject unsupported ones early.
    if default_type not in (None, "verilogSource", "systemVerilogSource",
                            "vhdlSource", "vhdlHeader"):
        raise _Unsupported(f"unsupported file type {default_type!r}")

    files: list[FileEntry] = []
    includes: list[str] = []
    defines: list[str] = []

    defines.extend(_defines(fs.get("define"), "fileset define"))
    for item in _strings(fs.get("include_dirs"), "fileset include_dirs"):
        includes.append(_safe_path(root, base, item))

    file_list = fs.get("files")
    if not isinstance(file_list, list):
        raise _Unsupported(f"fileset {name!r} has no ordered files")

    # Known CAPI 2 file attributes that this adapter handles
    _KNOWN_FILE_ATTRS = frozenset({"file_type", "vhdl_library", "is_include_file"})

    for item in file_list:
        if isinstance(item, str):
            path_str, attributes = item, {}
        elif isinstance(item, dict) and len(item) == 1:
            path_str, attributes = next(iter(item.items()))
            if attributes is None:
                attributes = {}
            if not isinstance(attributes, dict):
                raise _Unsupported("CAPI 2 file attributes must be a mapping")
            # Fail-closed: reject unknown attributes (e.g. is_include_file must be handled)
            unknown_attrs = set(attributes) - _KNOWN_FILE_ATTRS
            if unknown_attrs:
                raise _Unsupported(
                    f"unknown file attribute(s) {sorted(unknown_attrs)!r}"
                )
        else:
            raise _Unsupported("CAPI 2 file entry is unsupported")

        kind = attributes.get("file_type", default_type)
        if kind not in (None, "verilogSource", "systemVerilogSource",
                        "vhdlSource", "vhdlHeader"):
            raise _Unsupported(f"unsupported file type {kind!r}")

        resolved = _safe_path(root, base, path_str)

        # Handle is_include_file: treat as include directory, not a source
        if attributes.get("is_include_file"):
            parent = Path(resolved).parent.as_posix()
            if parent not in includes:
                includes.append(parent)
            continue

        # Per-file VHDL library metadata (CAPI 2 spec section 4.3.2)
        vhdl_lib = attributes.get("vhdl_library")
        if vhdl_lib is not None and not isinstance(vhdl_lib, str):
            raise _Unsupported("vhdl_library attribute must be a string")

        # Verify source file exists on disk
        full_path = root / resolved
        if not full_path.is_file():
            raise _Unsupported(f"source file does not exist: {resolved!r}")

        files.append(FileEntry(
            path=resolved,
            file_type=kind,
            vhdl_library=vhdl_lib if vhdl_lib else None,
        ))

    return files, includes, defines


# ---------------------------------------------------------------------------
# Target extraction
# ---------------------------------------------------------------------------

def _parse_target(
    target_id: str,
    config: dict,
    filesets: dict,
    root: Path,
    base: Path,
    has_core_generate: bool,
    core_features: list[str],
) -> TargetProposal:
    """Parse a single target and its fileset closure.

    Raises ``_MissingTarget`` when the target config is not a mapping,
    ``_Unsupported`` for generators / dependencies / unsupported features,
    or ``KeyError`` when a referenced fileset is absent.
    """
    if not isinstance(config, dict):
        raise _Unsupported("CAPI 2 target must be a mapping")

    # Check target-level generate / parameters
    unsupported: list[str] = []
    if config.get("generate"):
        unsupported.append("generate")
    if config.get("parameters"):
        unsupported.append("parameters")

    fileset_names = _strings(config.get("filesets"), "target filesets")
    if not fileset_names:
        raise _Unsupported("target has no filesets")

    sources: list[FileEntry] = []
    include_set: list[str] = []
    define_set: list[str] = []
    seen_includes: set[str] = set()
    seen_defines: set[str] = set()

    for fs_name in fileset_names:
        fs = filesets.get(fs_name)
        if not isinstance(fs, dict):
            raise _MissingTarget(f"missing fileset {fs_name!r}")

        # Fileset-level generate or dependencies -> unsupported
        if fs.get("depend"):
            unsupported.append(f"fileset_dependency:{fs_name}")
            continue
        if fs.get("generate"):
            unsupported.append(f"fileset_generate:{fs_name}")
            continue

        file_entries, incs, defs = _parse_fileset(fs_name, fs, root, base)
        sources.extend(file_entries)
        for inc in incs:
            if inc not in seen_includes:
                seen_includes.add(inc)
                include_set.append(inc)
        for d in defs:
            if d not in seen_defines:
                seen_defines.add(d)
                define_set.append(d)

    # Classify language from file types
    has_vhdl = any(
        f.file_type in ("vhdlSource", "vhdlHeader") for f in sources
    )
    has_sv = any(f.file_type == "systemVerilogSource" for f in sources)
    has_verilog = any(f.file_type == "verilogSource" for f in sources)

    if has_vhdl and (has_sv or has_verilog):
        language = "mixed"
    elif has_vhdl:
        language = "vhd"
    elif has_sv and has_verilog:
        language = "sv"  # Verilog+SV is treated as SV family
    elif has_sv:
        language = "sv"
    elif has_verilog:
        language = "verilog"
    else:
        language = "other"

    # Stage classification: static target selection may produce a stage hint,
    # but an unexecuted stage cannot be represented as a validated
    # simulation/synthesis job.  Only assign simulation/synthesis when the
    # target has sources; otherwise fall back to "other".
    if sources and target_id == "synth":
        stage = "synthesis"
    elif sources and target_id == "sim":
        stage = "simulation"
    else:
        stage = "other"

    # Core-level features propagate to every target's unsupported list
    for feat in core_features:
        unsupported.append(feat)
    if has_core_generate:
        unsupported.append("core_generate")

    return TargetProposal(
        target_id=target_id,
        filesets=tuple(fileset_names),
        sources=tuple(sources),
        include_dirs=tuple(include_set),
        defines=tuple(define_set),
        language=language,
        stage=stage,
        unsupported_features=tuple(unsupported),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def propose_fusesoc_targets(
    repo_root: str,
    manifest_path: str,
    target: str | None = None,
) -> Phase7FuseSoCResult:
    """Parse a CAPI 2 manifest and return a Phase 7B target proposal.

    Parameters
    ----------
    repo_root : str
        Absolute path to the repository root directory.
    manifest_path : str
        Repository-relative path to the ``.core`` manifest.
    target : str | None
        Optional explicit target name.  When provided and absent from the
        manifest, the function raises ``KeyError`` rather than falling back.

    Returns
    -------
    Phase7FuseSoCResult
        Immutable snapshot of all targets, their fileset closures, and
        metadata.

    Raises
    ------
    _Unsupported
        When the manifest uses features outside the supported subset
        (provider, generate, parameters, dependencies, unknown file types).
    _Unsafe
        When a path escapes the repository.
    KeyError
        When an explicit *target* is absent from the manifest.
    """
    try:
        root = Path(repo_root).resolve(strict=True)
        if not root.is_dir():
            raise _Unsupported("repository root is not a directory")

        manifest = Path(manifest_path)
        if manifest.is_absolute():
            raise _Unsafe("manifest path must be repository-relative")

        full = root / manifest
        if not full.is_file():
            raise _Unsupported("manifest is not a regular file")

        data_text = full.read_text(encoding="utf-8")
        if not data_text.startswith("CAPI=2:\n"):
            raise _Unsupported("CAPI 2 header is absent")
        data_text = data_text.split("\n", 1)[1]

        data = yaml.safe_load(data_text)
        if not isinstance(data, dict):
            raise _Unsupported("manifest root must be a mapping")

        # Core-level feature detection
        core_features, has_core_generate = _detect_core_features(data)

        targets_map = data.get("targets")
        filesets_map = data.get("filesets")
        if not isinstance(targets_map, dict) or not isinstance(filesets_map, dict):
            raise _Unsupported("CAPI 2 targets and filesets mappings are required")

        base = full.parent
        core_name = data.get("name")

        # When an explicit target is requested, validate it exists first
        if target is not None and target not in targets_map:
            raise KeyError(f"explicit target {target!r} is absent")

        # If explicit target requested, only parse that one
        if target is not None:
            config = targets_map[target]
            if not isinstance(config, dict):
                raise _Unsupported("CAPI 2 target must be a mapping")
            tp = _parse_target(target, config, filesets_map, root, base,
                               has_core_generate, core_features)
            return Phase7FuseSoCResult(
                manifest_path=manifest.as_posix(),
                core_name=core_name,
                targets=(tp,),
                core_level_features=tuple(core_features),
                evidence_source=str(full.resolve()),
            )

        # No explicit target: enumerate all targets
        proposals: list[TargetProposal] = []
        for tid, cfg in targets_map.items():
            if not isinstance(cfg, dict):
                # Non-mapping entries are not valid targets — report as
                # unsupported rather than silently skipping.
                proposals.append(TargetProposal(
                    target_id=tid,
                    filesets=(),
                    sources=(),
                    include_dirs=(),
                    defines=(),
                    language="other",
                    stage="other",
                    unsupported_features=("non_mapping_target",),
                ))
                continue
            try:
                tp = _parse_target(tid, cfg, filesets_map, root, base,
                                   has_core_generate, core_features)
            except (_MissingTarget, _Unsupported) as exc:
                # Record the target as unsupported rather than failing the
                # entire parse -- the caller needs visibility into all targets.
                tp = TargetProposal(
                    target_id=tid,
                    filesets=(),
                    sources=(),
                    include_dirs=(),
                    defines=(),
                    language="other",
                    stage="other",
                    unsupported_features=(str(exc),),
                )
            proposals.append(tp)

        return Phase7FuseSoCResult(
            manifest_path=manifest.as_posix(),
            core_name=core_name,
            targets=tuple(proposals),
            core_level_features=tuple(core_features),
            evidence_source=str(full.resolve()),
        )

    except _Unsafe:
        raise
    except KeyError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError, _Unsupported) as exc:
        raise


def list_fusesoc_targets(
    repo_root: str,
    manifest_path: str,
) -> tuple[str, ...]:
    """Return the ordered list of target names without full parsing.

    This is a lightweight helper for callers that only need the target
    inventory.  Raises the same exceptions as ``propose_fusesoc_targets``
    when the manifest cannot be read.
    """
    root = Path(repo_root).resolve(strict=True)
    # Validate manifest path does not escape the repository
    if manifest_path.startswith("..") or "/../" in manifest_path:
        raise _Unsafe(f"manifest path escapes repository: {manifest_path!r}")
    full = root / manifest_path
    data_text = full.read_text(encoding="utf-8")
    if not data_text.startswith("CAPI=2:\n"):
        raise _Unsupported("CAPI 2 header is absent")
    data = yaml.safe_load(data_text.split("\n", 1)[1])
    targets = data.get("targets", {})
    if not isinstance(targets, dict):
        raise _Unsupported("CAPI 2 targets must be a mapping")
    return tuple(targets.keys())


def classify_target_status(
    proposal: TargetProposal,
) -> str:
    """Return a concise status string for a single target proposal.

    Returns ``"supported"`` when the target has sources and no
    unsupported features, ``"unsupported_<reason>"`` when features prevent
    use, or ``"empty"`` when no sources were extracted and no unsupported
    features are present.  Unsupported features always take priority over
    the empty check so that an unexecuted stage cannot be represented as a
    successful simulation/synthesis job.
    """
    if proposal.unsupported_features:
        return f"unsupported_{'_'.join(proposal.unsupported_features)}"
    if not proposal.sources:
        return "empty"
    return "supported"


def extract_vhdl_libraries(
    proposal: TargetProposal,
) -> dict[str, str]:
    """Return a mapping of file path -> VHDL library name.

    Only files that declare a ``vhdl_library`` attribute are included.
    Returns an empty dict when no VHDL library metadata is present.
    """
    return {
        entry.path: entry.vhdl_library  # type: ignore[misc]
        for entry in proposal.sources
        if entry.vhdl_library is not None
    }
