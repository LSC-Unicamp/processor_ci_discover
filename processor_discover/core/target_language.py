"""Target-language closure classifier (D4-E / D4-F).

Pure, no-execution classifier that builds a per-target language closure from
manifest/source-plan evidence and an explicit target identity.  Independent
SV/Verilog and unrelated VHDL targets stay separate; an explicit VHDL target
selects its own closure.  When a single required target closure contains both
SV/Verilog and VHDL with no reviewed combined frontend, the classifier returns
an exact ``unsupported_mixed_language`` proposal with all required paths and
missing capability — never silently dropping a language or claiming validation.

No subprocess calls, no network access, no repository writes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------

_LANG_EXTENSIONS: dict[str, str] = {
    ".sv": "sv",
    ".svh": "sv",
    ".v": "verilog",
    ".vh": "verilog",
    ".vhd": "vhd",
    ".vhdl": "vhd",
}


@dataclass(frozen=True)
class FileLanguage:
    """Language classification for a single source file."""
    path: str
    language: str  # "sv" | "verilog" | "vhd" | "unknown"


@dataclass(frozen=True)
class MixedLanguageEvidence:
    """Evidence for an unsupported mixed-language closure (D4-F)."""
    required_sv_files: tuple[str, ...]
    required_vhd_files: tuple[str, ...]
    missing_capability: str = (
        "combined SV/Verilog and VHDL frontend not available"
    )


@dataclass(frozen=True)
class TargetClosure:
    """A validated language closure for one target."""
    files: tuple[str, ...]
    language: str  # dominant language ("sv" | "verilog" | "vhd")
    source_order_preserved: bool = True


@dataclass(frozen=True)
class TargetClosureResult:
    """Result of classifying a target's language closure.

    Attributes
    ----------
    target_id : str
        The target identifier supplied by the caller.
    closure : TargetClosure | None
        A validated closure when the target is language-independent, or
        ``None`` when the closure is unsupported or empty.
    unsupported_mixed : MixedLanguageEvidence | None
        Present (with ``closure=None``) when the closure mixes languages
        and no combined frontend is available.
    explicit_language : str | None
        The explicit language constraint supplied by the caller, when any.
    independent_files : tuple[str, ...]
        Files that are *not* part of the closure because they belong to an
        unrelated target language.  Empty when the closure is unsupported
        (all files are required).
    diagnostics : tuple[str, ...]
        Human-readable notes for the caller.
    """

    target_id: str
    closure: TargetClosure | None = None
    unsupported_mixed: MixedLanguageEvidence | None = None
    explicit_language: str | None = None
    independent_files: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _classify_file(path: str) -> str:
    """Return the language for *path* based on file extension."""
    ext = Path(path).suffix.lower()
    return _LANG_EXTENSIONS.get(ext, "unknown")


def _validate_path(repo_root: Path, name: str) -> str:
    """Return a normalised repository-relative path or raise ``ValueError``."""
    if not isinstance(name, str) or not name:
        raise ValueError(f"empty path")
    if "\\" in name or "\x00" in name:
        raise ValueError(f"path contains control characters or backslashes: {name!r}")
    part = Path(name)
    if part.is_absolute() or ".." in part.parts:
        raise ValueError(f"path escapes repository: {name!r}")
    resolved = (repo_root / name).resolve()
    if not resolved.is_relative_to(repo_root):
        raise ValueError(f"path escapes repository: {name!r}")
    return name


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def classify_target_closure(
    repo_root: str,
    target_id: str,
    source_files: Iterable[str],
    *,
    explicit_language: str | None = None,
) -> TargetClosureResult:
    """Classify the language closure for *target_id*.

    Parameters
    ----------
    repo_root : str
        Absolute path to the repository root.  Used only for path validation.
    target_id : str
        Unique identifier for the target (e.g. ``"cpu_core"`` or ``"uart"``).
    source_files : iterable of str
        Ordered repository-relative source file paths.  Authored order is
        preserved in the result.
    explicit_language : str or None
        When non-None, the caller requests files of exactly this language.
        Accepted values: ``"sv"`` (SystemVerilog), ``"verilog"``, ``"vhd"``
        (VHDL).  Files of other languages become *independent* (unselected).

    Returns
    -------
    TargetClosureResult
        One of:

        * **Independent closure** — all files share the same HDL language
          (or ``explicit_language`` was set and matched).  ``closure`` is
          populated; ``independent_files`` is empty.
        * **Unsupported mixed-language** — both SV/Verilog and VHDL files
          are present with no explicit language constraint.  ``closure`` is
          ``None``, ``unsupported_mixed`` carries the exact required paths
          and missing capability.
        * **Empty / no-match** — no files matched (including
          ``explicit_language`` set but no matching files).  ``closure`` is
          ``None`` and ``independent_files`` lists all input files.

    Raises
    ------
    ValueError
        On empty *target_id* or path validation failure.
    """
    if not target_id or not isinstance(target_id, str):
        raise ValueError("target_id must be a non-empty string")

    root = Path(repo_root).resolve()

    # Validate and classify every file
    classified: list[FileLanguage] = []
    diagnostics: list[str] = []

    for path in source_files:
        try:
            _validate_path(root, path)
        except ValueError as exc:
            diagnostics.append(f"path validation failed: {exc}")
            continue
        lang = _classify_file(path)
        if lang == "unknown":
            diagnostics.append(f"unknown language extension for {path!r}")
        classified.append(FileLanguage(path=path, language=lang))

    # Separate by language
    # Verilog (.v/.vh) is grouped with SV (.sv/.svh) because they share the
    # same family and a Verilog-only closure is still an SV-family closure.
    sv_files: list[str] = []
    vhd_files: list[str] = []
    other_files: list[str] = []

    for fl in classified:
        if fl.language in ("sv", "verilog"):
            sv_files.append(fl.path)
        elif fl.language == "vhd":
            vhd_files.append(fl.path)
        else:
            other_files.append(fl.path)

    # -- explicit language constraint -------------------------------------
    if explicit_language is not None:
        if explicit_language == "sv":
            matching = sv_files
            non_matching = vhd_files + other_files
        elif explicit_language == "verilog":
            matching = sv_files  # treat verilog as sv group
            non_matching = vhd_files + other_files
        elif explicit_language == "vhd":
            matching = vhd_files
            non_matching = sv_files + other_files
        else:
            diagnostics.append(f"unknown explicit language {explicit_language!r}")
            return TargetClosureResult(
                target_id=target_id,
                explicit_language=explicit_language,
                independent_files=tuple(source_files),
                diagnostics=tuple(diagnostics),
            )

        if not matching:
            return TargetClosureResult(
                target_id=target_id,
                closure=None,
                explicit_language=explicit_language,
                independent_files=tuple(source_files),
                diagnostics=(*diagnostics, "no files matched explicit language constraint"),
            )

        return TargetClosureResult(
            target_id=target_id,
            closure=TargetClosure(
                files=tuple(matching),
                language=explicit_language,
            ),
            explicit_language=explicit_language,
            independent_files=tuple(non_matching),
            diagnostics=tuple(diagnostics),
        )

    # -- no explicit constraint: check for mixed language -----------------
    if sv_files and vhd_files:
        return TargetClosureResult(
            target_id=target_id,
            closure=None,
            unsupported_mixed=MixedLanguageEvidence(
                required_sv_files=tuple(sv_files),
                required_vhd_files=tuple(vhd_files),
            ),
            independent_files=(),
            diagnostics=(*diagnostics, "mixed SV/Verilog and VHDL closure requires combined frontend"),
        )

    # -- single-language (or empty) closure -------------------------------
    if sv_files:
        files = tuple(sv_files)
        dominant = "sv"
    elif vhd_files:
        files = tuple(vhd_files)
        dominant = "vhd"
    elif other_files:
        files = tuple(other_files)
        dominant = "unknown"
    else:
        files = ()
        dominant = ""

    return TargetClosureResult(
        target_id=target_id,
        closure=TargetClosure(
            files=files,
            language=dominant,
        ),
        independent_files=(),
        diagnostics=tuple(diagnostics),
    )


__all__ = [
    "classify_target_closure",
    "FileLanguage",
    "MixedLanguageEvidence",
    "TargetClosure",
    "TargetClosureResult",
]
