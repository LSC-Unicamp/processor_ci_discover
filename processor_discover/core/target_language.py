"""Classify an already resolved target closure without running a frontend.

``source_files`` are all files *required by this target*, in authored order.
Unrelated repository files must be supplied separately as ``independent_files``;
an explicit language is a constraint, never permission to discard a required
file. The caller remains responsible for deriving target-specific closures.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


_SV_SUFFIXES = {".v", ".sv", ".vh", ".svh"}
_VHDL_SUFFIXES = {".vhd", ".vhdl"}


@dataclass(frozen=True)
class TargetClosure:
    files: tuple[str, ...]
    language: str  # "sv" or "vhd"; classification is not HDL validation


@dataclass(frozen=True)
class MixedLanguageEvidence:
    required_files: tuple[str, ...]
    required_sv_files: tuple[str, ...]
    required_vhd_files: tuple[str, ...]
    missing_capability: str = "reviewed combined SV/Verilog and VHDL frontend"


@dataclass(frozen=True)
class TargetClosureResult:
    target_id: str
    status: str  # "ready", "unsupported_mixed_language", or "unsupported"
    closure: TargetClosure | None = None
    unsupported_mixed: MixedLanguageEvidence | None = None
    independent_files: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()


def _checked_files(root: Path, files: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    accepted: list[str] = []
    errors: list[str] = []
    for value in files:
        if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
            errors.append(f"invalid source path: {value!r}")
            continue
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            errors.append(f"source path escapes repository: {value!r}")
            continue
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root):
            errors.append(f"source path escapes repository: {value!r}")
        elif not resolved.is_file():
            errors.append(f"source file unavailable: {value!r}")
        else:
            accepted.append(path.as_posix())
    return tuple(accepted), tuple(errors)


def classify_target_closure(
    repo_root: str | Path,
    target_id: str,
    source_files: Iterable[str],
    *,
    independent_files: Iterable[str] = (),
    explicit_language: str | None = None,
) -> TargetClosureResult:
    """Return a target's frontend family or an explicit unsupported result.

    The supplied target closure is authoritative. Independent files are kept
    for evidence but never enter this target's HDL invocation.
    """
    if not isinstance(target_id, str) or not target_id:
        raise ValueError("target_id must be a non-empty string")
    if explicit_language not in {None, "sv", "verilog", "vhd"}:
        raise ValueError(f"unsupported explicit language: {explicit_language!r}")
    root = Path(repo_root).resolve()
    required, required_errors = _checked_files(root, source_files)
    independent, independent_errors = _checked_files(root, independent_files)
    errors = (*required_errors, *independent_errors)
    if errors:
        return TargetClosureResult(target_id, "unsupported", independent_files=independent,
                                   diagnostics=errors)
    if not required:
        return TargetClosureResult(target_id, "unsupported", independent_files=independent,
                                   diagnostics=("target has no required HDL files",))

    sv = tuple(path for path in required if Path(path).suffix.lower() in _SV_SUFFIXES)
    vhdl = tuple(path for path in required if Path(path).suffix.lower() in _VHDL_SUFFIXES)
    unknown = tuple(path for path in required if path not in sv and path not in vhdl)
    if unknown:
        return TargetClosureResult(target_id, "unsupported", independent_files=independent,
                                   diagnostics=(f"unsupported required HDL source: {unknown[0]}",))
    if sv and vhdl:
        return TargetClosureResult(
            target_id, "unsupported_mixed_language",
            unsupported_mixed=MixedLanguageEvidence(required, sv, vhdl),
            independent_files=independent,
            diagnostics=("required closure needs a combined frontend",),
        )

    family = "sv" if sv else "vhd"
    if explicit_language is not None and (
        (explicit_language == "vhd" and family != "vhd") or
        (explicit_language in {"sv", "verilog"} and family != "sv")
    ):
        return TargetClosureResult(
            target_id, "unsupported", independent_files=independent,
            diagnostics=(f"explicit {explicit_language} target has {family} sources",),
        )
    return TargetClosureResult(target_id, "ready", TargetClosure(required, family),
                               independent_files=independent)
