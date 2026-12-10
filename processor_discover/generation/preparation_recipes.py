"""Pure preparation-recipe proposal from bounded repository evidence.

This module reads a small, bounded set of evidence files from a supplied
target core repository and proposes structured preparation recipes from
explicit repository evidence only.  No RV-Bench config, history, scripts,
MCP branch, or benchmark data is used by runtime code.

Supported evidence types
------------------------
* ``Makefile`` / ``makefile`` — build targets, variables, include directives.
* Shell scripts (``*.sh``, ``*.bash``) — ``--help`` / ``-h`` text, ``source``
  / ``.`` references, and variable assignments.
* ``*.config`` — VEER-style configuration sections (generic key-value with
  section headers; not hard-coded to any specific core or command).

Evidence file safety
--------------------
* Only relative paths are accepted.  Absolute paths, ``..`` components, and
  empty strings are rejected.
* Symlinks at any level are rejected (``O_NOFOLLOW`` traversal).
* The resolved path must remain inside the repository root.
* A configurable byte cap limits total content read per file.
* Missing evidence files are recorded as absent rather than failing the
  entire proposal.

Recipe proposal output
----------------------
Each proposal carries:

* ``candidate_argv`` — the command and arguments as authored in evidence.
* ``workdir`` — repository-relative working directory for the recipe.
* ``required_env`` — environment variables the evidence declares as required.
* ``source_ref`` — SHA-256 digest of the evidence file contents.
* ``status`` — one of ``proposed``, ``unknown``, or ``unsupported``.
* ``reason`` — human-readable explanation for the status.

The module never executes a command, installs tools, uses shell strings,
or claims a recipe validated.  When target or arguments are ambiguous the
module fails closed and returns ``unknown`` with a reason.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Optional, Sequence


# ---------------------------------------------------------------------------
# Exception types
# ---------------------------------------------------------------------------

class EvidenceRejected(ValueError):
    """Raised when an evidence file path or content violates safety constraints."""


class EvidenceMissing(FileNotFoundError):
    """Raised when a required evidence file is absent."""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PreparationRecipeProposal:
    """A single preparation-recipe proposal derived from repository evidence.

    Attributes
    ----------
    recipe_id : str
        Stable identifier for the recipe.
    recipe_kind : str
        One of ``"makefile"``, ``"shell_script"``, ``"config_file"``,
        ``"unknown"`` when the evidence type cannot be determined.
    candidate_argv : tuple[str, ...]
        Command and arguments extracted from evidence.  Empty tuple when
        no command can be determined.
    workdir : str
        Repository-relative working directory for the recipe.
    required_env : tuple[tuple[str, str], ...]
        Environment variables declared as required, stored as
        ``(key, value)`` pairs.  Value is empty string when not set.
    source_files : tuple[str, ...]
        Source files referenced by the evidence.
    include_dirs : tuple[str, ...]
        Include directories referenced by the evidence.
    source_ref : str | None
        SHA-256 digest of the evidence file contents, or ``None`` when
        the file is missing or unreadable.
    status : str
        One of ``"proposed"``, ``"unknown"``, ``"unsupported"``.
    reason : str
        Human-readable explanation for the status.
    evidence_files : tuple[str, ...]
        Evidence files that were read (present) in this proposal.
    missing_files : tuple[str, ...]
        Evidence files that were requested but not found.
    unresolved : tuple[str, ...]
        Fields that could not be resolved from the evidence.
    """

    recipe_id: str
    recipe_kind: str
    candidate_argv: tuple[str, ...] = ()
    workdir: str = "."
    required_env: tuple[tuple[str, str], ...] = ()
    source_files: tuple[str, ...] = ()
    include_dirs: tuple[str, ...] = ()
    source_ref: Optional[str] = None
    status: str = "unknown"
    reason: str = ""
    evidence_files: tuple[str, ...] = ()
    missing_files: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "recipe_kind": self.recipe_kind,
            "candidate_argv": list(self.candidate_argv),
            "workdir": self.workdir,
            "required_env": {k: v for k, v in self.required_env},
            "source_files": list(self.source_files),
            "include_dirs": list(self.include_dirs),
            "source_ref": self.source_ref,
            "status": self.status,
            "reason": self.reason,
            "evidence_files": list(self.evidence_files),
            "missing_files": list(self.missing_files),
            "unresolved": list(self.unresolved),
        }


@dataclass(frozen=True)
class PreparationRecipeSet:
    """Container for all preparation-recipe proposals from a discovery run."""

    proposals: tuple[PreparationRecipeProposal, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"proposals": [p.to_dict() for p in self.proposals]}


# ---------------------------------------------------------------------------
# Safety helpers
# ---------------------------------------------------------------------------

def _safe_relative_path(root: Path, name: str) -> str:
    """Validate and return a repository-relative path.

    Rejects absolute paths, ``..`` components, empty strings, NUL bytes,
    and paths that escape the repository root (including through symlinks).

    Parameters
    ----------
    root : Path
        The repository root.  Must be an existing directory.
    name : str
        The path to validate.  Must be a relative path.

    Returns
    -------
    str
        The validated relative path as a POSIX-style string.

    Raises
    ------
    EvidenceRejected
        If the path is unsafe.
    """
    if not isinstance(name, str) or not name:
        raise EvidenceRejected(f"path must be a non-empty string, got {name!r}")
    if "\x00" in name or "\x0a" in name or "\x0d" in name:
        raise EvidenceRejected(f"path contains control characters: {name!r}")
    part = PurePosixPath(name)
    if part.is_absolute() or ".." in part.parts:
        raise EvidenceRejected(f"path escapes repository: {name!r}")
    authored = root / name
    # Check for symlinks at intermediate components (without requiring existence).
    current = root
    for component in part.parts:
        current = current / component
        if current.is_symlink():
            raise EvidenceRejected(f"symlink rejected at component {component!r}")
    # Check the leaf file (must exist and not be a symlink).
    if authored.is_symlink():
        raise EvidenceRejected(f"symlink rejected: {name!r}")
    # Verify the resolved path stays within root.
    try:
        resolved = authored.resolve()
    except (OSError, ValueError) as exc:
        raise EvidenceRejected(f"cannot resolve path {name!r}: {exc}") from exc
    if not resolved.is_relative_to(root.resolve()):
        raise EvidenceRejected(f"path escapes repository: {name!r}")
    return name


def _read_bounded_file(path: Path, *, max_bytes: int) -> bytes:
    """Read a file with bounded size and symlink rejection.

    Parameters
    ----------
    path : Path
        The file to read.  Must be a regular file (not a symlink).
    max_bytes : int
        Maximum number of bytes to read.

    Returns
    -------
    bytes
        The file contents.

    Raises
    ------
    EvidenceRejected
        If the file is a symlink, exceeds the byte cap, or is not a regular file.
    EvidenceMissing
        If the file does not exist.
    """
    if not path.exists():
        raise EvidenceMissing(f"evidence file not found: {path}")
    if path.is_symlink():
        raise EvidenceRejected(f"symlink rejected: {path}")
    if not path.is_file():
        raise EvidenceRejected(f"not a regular file: {path}")
    try:
        st = path.stat()
    except OSError as exc:
        raise EvidenceRejected(f"cannot stat {path}: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise EvidenceRejected(f"not a regular file: {path}")
    if st.st_size > max_bytes:
        raise EvidenceRejected(
            f"file {path} ({st.st_size} bytes) exceeds {max_bytes} byte cap"
        )
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise EvidenceRejected(f"not a regular file: {path}")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                content = stream.read(max_bytes + 1)
        finally:
            os.close(fd)
    except OSError as exc:
        raise EvidenceRejected(f"cannot read {path}: {exc}") from exc
    if len(content) > max_bytes:
        raise EvidenceRejected(f"file {path} exceeds {max_bytes} byte cap")
    return content


def _file_digest(content: bytes) -> str:
    """Return lowercase SHA-256 hex digest of file contents."""
    return hashlib.sha256(content).hexdigest()


def _literal_argv(value: str) -> tuple[str, ...]:
    """Tokenize one literal command, rejecting shell expansion and operators."""
    if not value or not value.isprintable() or any(c in value for c in "$`\\;|&<>(){}*?[]\ufffd"):
        return ()
    try:
        argv = shlex.split(value, comments=True, posix=True)
    except ValueError:
        return ()
    if not argv or argv[0] not in ("make", "cmake", "ninja", "meson"):
        return ()
    return tuple(argv)


# ---------------------------------------------------------------------------
# Evidence reader
# ---------------------------------------------------------------------------

class EvidenceReader:
    """Read bounded evidence files from a repository root.

    Parameters
    ----------
    root : Path
        The repository root directory.  Must exist and be a directory.
    max_bytes : int
        Maximum bytes to read per file.  Default 65536 (64 KiB).
    """

    def __init__(self, root: Path, max_bytes: int = 65536) -> None:
        try:
            self._root = root.resolve(strict=True)
        except (OSError, ValueError) as exc:
            raise EvidenceRejected(
                f"repository root is not a valid directory: {root}"
            ) from exc
        if not self._root.is_dir():
            raise EvidenceRejected(
                f"repository root is not a directory: {root}"
            )
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
            raise EvidenceRejected(
                f"max_bytes must be a positive int, got {max_bytes!r}"
            )
        if max_bytes <= 0:
            raise EvidenceRejected(f"max_bytes must be positive, got {max_bytes}")
        self._max_bytes = max_bytes

    @property
    def root(self) -> Path:
        return self._root

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def read(self, name: str) -> bytes:
        """Read a single evidence file.

        Parameters
        ----------
        name : str
            Relative path to the evidence file.

        Returns
        -------
        bytes
            File contents.

        Raises
        ------
        EvidenceRejected
            If the path is unsafe or the file exceeds the byte cap.
        EvidenceMissing
            If the file does not exist.
        """
        safe = _safe_relative_path(self._root, name)
        return _read_bounded_file(self._root / safe, max_bytes=self._max_bytes)

    def read_optional(self, name: str) -> Optional[bytes]:
        """Read a single evidence file, returning None if absent.

        Parameters
        ----------
        name : str
            Relative path to the evidence file.

        Returns
        -------
        bytes or None
            File contents, or None if the file does not exist.
        """
        try:
            return self.read(name)
        except EvidenceMissing:
            return None
        except EvidenceRejected:
            return None

    def digest(self, name: str) -> Optional[str]:
        """Return SHA-256 digest of an evidence file, or None if absent/unsafe."""
        content = self.read_optional(name)
        if content is None:
            return None
        return _file_digest(content)


# ---------------------------------------------------------------------------
# Makefile parser
# ---------------------------------------------------------------------------

def _parse_makefile(content: bytes) -> dict[str, Any]:
    """Parse a Makefile and extract targets, variables, and includes.

    Parameters
    ----------
    content : bytes
        Raw Makefile content.

    Returns
    -------
    dict
        Keys: ``targets`` (list of target names), ``variables`` (dict of
        name=value), ``includes`` (list of included file paths),
        ``default_target`` (str or None).
    """
    text = content.decode("utf-8", errors="replace")
    targets: list[str] = []
    variables: dict[str, str] = {}
    includes: list[str] = []
    default_target: Optional[str] = None
    seen_targets: set[str] = set()

    for line in text.splitlines():
        stripped = line.strip()
        # Skip comments and empty lines
        if not stripped or stripped.startswith("#"):
            continue
        # Skip recipe lines (indented with tab)
        if line.startswith("\t"):
            continue
        # Variable assignment: VAR = value, VAR := value, VAR ?= value
        var_match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*[:?+]?=\s*(.*)", stripped)
        if var_match:
            variables[var_match.group(1)] = var_match.group(2).strip()
            continue
        # Include directive
        inc_match = re.match(r"^(-)?include\s+(.+)", stripped)
        if inc_match:
            for inc_file in inc_match.group(2).split():
                includes.append(inc_file)
            continue
        # Target rule: target: prerequisites
        target_match = re.match(r"^([^:=\t][^:=]*?)\s*:\s*(.*?)\s*$", stripped)
        if target_match:
            target_name = target_match.group(1).strip()
            # Skip pattern rules and special targets
            if "%" not in target_name and not target_name.startswith("."):
                if target_name not in seen_targets:
                    targets.append(target_name)
                    seen_targets.add(target_name)
                    if default_target is None:
                        default_target = target_name

    return {
        "targets": targets,
        "variables": variables,
        "includes": includes,
        "default_target": default_target,
    }


def _makefile_to_recipe(
    reader: EvidenceReader,
    evidence_name: str,
    *,
    recipe_id: str,
    content: Optional[bytes] = None,
) -> PreparationRecipeProposal:
    """Convert a Makefile evidence into a preparation-recipe proposal.

    Parameters
    ----------
    reader : EvidenceReader
        The evidence reader.
    evidence_name : str
        Path to the Makefile (e.g. "Makefile", "makefile").
    recipe_id : str
        Stable identifier for the proposal.

    Returns
    -------
    PreparationRecipeProposal
    """
    if content is None:
        content = reader.read(evidence_name)
    digest = _file_digest(content)
    parsed = _parse_makefile(content)

    candidate_argv: list[str] = []
    workdir = "."
    required_env: list[tuple[str, str]] = []
    source_files: list[str] = []
    include_dirs: list[str] = []
    unresolved: list[str] = []
    status = "proposed"
    reason = ""

    # Make variables are local assignments, and make includes are dependency
    # files. Neither establishes an external environment or HDL include path.

    # Build candidate argv from default target
    if parsed["default_target"] and re.fullmatch(r"[A-Za-z0-9_./+-]+", parsed["default_target"]):
        candidate_argv = ["make", parsed["default_target"]]

    if not candidate_argv:
        unresolved.append("candidate_argv")
        status = "unknown"
        reason = "no default target found in Makefile"

    if not source_files:
        unresolved.append("source_files")

    if not include_dirs:
        unresolved.append("include_dirs")

    return PreparationRecipeProposal(
        recipe_id=recipe_id,
        recipe_kind="makefile",
        candidate_argv=tuple(candidate_argv),
        workdir=workdir,
        required_env=tuple(required_env),
        source_files=tuple(source_files),
        include_dirs=tuple(include_dirs),
        source_ref=digest,
        status=status,
        reason=reason,
        evidence_files=(evidence_name,),
        missing_files=(),
        unresolved=tuple(unresolved),
    )


# ---------------------------------------------------------------------------
# Shell script parser
# ---------------------------------------------------------------------------

def _parse_shell_script(content: bytes) -> dict[str, Any]:
    """Parse a shell script and extract help text, source refs, and env vars.

    Parameters
    ----------
    content : bytes
        Raw shell script content.

    Returns
    -------
    dict
        Keys: ``help_text`` (str), ``sources`` (list of sourced file paths),
        ``env_vars`` (list of exported variable names), ``commands`` (list
        of command references).
    """
    text = content.decode("utf-8", errors="replace")
    help_lines: list[str] = []
    sources: list[str] = []
    env_vars: list[str] = []
    commands: list[tuple[str, ...]] = []
    other_statements = False

    in_help = False
    help_indent = 0

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#!"):
            continue

        # Detect help section markers (comment lines starting with --help, -h, usage, etc.)
        if re.match(r"^#\s*(--help|-h|usage|help|USAGE)", stripped, re.IGNORECASE):
            in_help = True
            help_indent = len(line) - len(line.lstrip())
            help_lines.append(stripped)
            continue

        if in_help:
            current_indent = len(line) - len(line.lstrip()) if line.strip() else 0
            # End help section on a non-comment line that is at or before the help indent level
            if line.strip() and not line.strip().startswith("#"):
                if current_indent <= help_indent:
                    in_help = False
                    # Fall through to process this line as a regular line
                else:
                    help_lines.append(stripped)
                    continue
            else:
                if line.strip():
                    help_lines.append(stripped)
                continue

        # Source / . references
        source_match = re.match(
            r"^(\s*)(source|\.)\s+([^\s;#&|]+)", line
        )
        if source_match:
            sources.append(source_match.group(3))
            other_statements = True
            continue

        # Export / declare env vars
        export_match = re.match(
            r"^(\s*)(export|declare|typeset)\s+([A-Za-z_][A-Za-z0-9_]*)", line
        )
        if export_match:
            env_vars.append(export_match.group(3))
            other_statements = True
            continue

        # Command references (simple patterns) — must be a bare command, not in a comment or assignment
        if re.match(r"^(make|cmake|ninja|meson)(?:\s|$)", stripped):
            commands.append(_literal_argv(stripped))
        elif not stripped.startswith("#"):
            other_statements = True

    return {
        "help_text": "\n".join(help_lines),
        "sources": sources,
        "env_vars": env_vars,
        "commands": commands,
        "other_statements": other_statements,
    }


def _shell_script_to_recipe(
    reader: EvidenceReader,
    evidence_name: str,
    *,
    recipe_id: str,
    content: Optional[bytes] = None,
) -> PreparationRecipeProposal:
    """Convert a shell script evidence into a preparation-recipe proposal.

    Parameters
    ----------
    reader : EvidenceReader
        The evidence reader.
    evidence_name : str
        Path to the shell script (e.g. "build.sh", "setup.sh").
    recipe_id : str
        Stable identifier for the proposal.

    Returns
    -------
    PreparationRecipeProposal
    """
    if content is None:
        content = reader.read(evidence_name)
    digest = _file_digest(content)
    parsed = _parse_shell_script(content)

    candidate_argv: list[str] = []
    workdir = "."
    required_env: list[tuple[str, str]] = []
    source_files: list[str] = []
    include_dirs: list[str] = []
    unresolved: list[str] = []
    status = "proposed"
    reason = ""

    # A script can have many branches; only a single literal build line gives
    # an unambiguous argv. Sourced and exported values are not requirements.
    if len(parsed["commands"]) == 1 and not parsed["other_statements"]:
        candidate_argv = list(parsed["commands"][0])

    if not candidate_argv:
        unresolved.append("candidate_argv")
        status = "unknown"
        reason = "no single literal build command found in shell script"

    if not parsed["help_text"]:
        unresolved.append("help_text")

    return PreparationRecipeProposal(
        recipe_id=recipe_id,
        recipe_kind="shell_script",
        candidate_argv=tuple(candidate_argv),
        workdir=workdir,
        required_env=tuple(required_env),
        source_files=tuple(source_files),
        include_dirs=tuple(include_dirs),
        source_ref=digest,
        status=status,
        reason=reason,
        evidence_files=(evidence_name,),
        missing_files=(),
        unresolved=tuple(unresolved),
    )


# ---------------------------------------------------------------------------
# Config file parser (VEER-style key-value sections)
# ---------------------------------------------------------------------------

def _parse_config_file(content: bytes) -> dict[str, Any]:
    """Parse a VEER-style configuration file.

    Supports generic key-value pairs within section headers like
    ``[section]`` or ``section { ... }``.  Not hard-coded to any
    specific core or command.

    Parameters
    ----------
    content : bytes
        Raw config file content.

    Returns
    -------
    dict
        Keys: ``sections`` (dict of section_name -> list of (key, value)),
        ``global_vars`` (dict of top-level key=value).
    """
    text = content.decode("utf-8", errors="replace")
    sections: dict[str, list[tuple[str, str]]] = {}
    global_vars: dict[str, str] = {}
    current_section: Optional[str] = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Key-value pair — check first when inside a section context,
        # because section-like identifiers (e.g. "command = make")
        # must be treated as key-value, not section headers.
        kv_match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*[=:]\s*(.*)", stripped)
        if kv_match and current_section is not None:
            key = kv_match.group(1)
            value = kv_match.group(2).strip()
            sections.setdefault(current_section, []).append((key, value))
            continue

        # Section header: [section] or section {
        section_match = re.match(r"^\[([^\]]+)\]|^([A-Za-z_][A-Za-z0-9_]*)\s*\{", stripped)
        if section_match:
            current_section = section_match.group(1) or section_match.group(2)
            if current_section not in sections:
                sections[current_section] = []
            # Check for closing brace on same line
            if "}" in stripped:
                current_section = None
            continue

        # Global key-value pair (outside any section)
        if kv_match:
            key = kv_match.group(1)
            value = kv_match.group(2).strip()
            global_vars[key] = value

    return {
        "sections": sections,
        "global_vars": global_vars,
    }


def _config_to_recipe(
    reader: EvidenceReader,
    evidence_name: str,
    *,
    recipe_id: str,
    content: Optional[bytes] = None,
) -> PreparationRecipeProposal:
    """Convert a config file evidence into a preparation-recipe proposal.

    Parameters
    ----------
    reader : EvidenceReader
        The evidence reader.
    evidence_name : str
        Path to the config file (e.g. "configs/veer.config").
    recipe_id : str
        Stable identifier for the proposal.

    Returns
    -------
    PreparationRecipeProposal
    """
    if content is None:
        content = reader.read(evidence_name)
    digest = _file_digest(content)
    parsed = _parse_config_file(content)

    candidate_argv: list[str] = []
    workdir = "."
    required_env: list[tuple[str, str]] = []
    source_files: list[str] = []
    include_dirs: list[str] = []
    unresolved: list[str] = []
    status = "proposed"
    reason = ""

    # Only an explicit command key can identify a command. Section metadata,
    # path values and ordinary assignments do not prove external requirements.
    commands: list[tuple[str, ...]] = []
    explicit_workdir = False
    for section_name, entries in parsed["sections"].items():
        for key, value in entries:
            upper_key = key.upper()
            if upper_key in ("COMMAND", "BUILDCMD", "MAKECMD"):
                commands.append(_literal_argv(value))
            elif upper_key == "WORKDIR" and value != ".":
                explicit_workdir = True

    # A workdir hint may contain expansion or point outside the repository;
    # keep the repository root until a separate verifier can pin it.
    for key, value in parsed["global_vars"].items():
        upper_key = key.upper()
        if upper_key in ("COMMAND", "BUILDCMD", "MAKECMD"):
            commands.append(_literal_argv(value))
        elif upper_key == "WORKDIR" and value != ".":
            explicit_workdir = True

    if len(commands) == 1 and not explicit_workdir:
        candidate_argv = list(commands[0])

    if not candidate_argv:
        unresolved.append("candidate_argv")
        status = "unknown"
        reason = "no single literal command with repository-root workdir found in config file"

    if not source_files:
        unresolved.append("source_files")

    return PreparationRecipeProposal(
        recipe_id=recipe_id,
        recipe_kind="config_file",
        candidate_argv=tuple(candidate_argv),
        workdir=workdir,
        required_env=tuple(required_env),
        source_files=tuple(source_files),
        include_dirs=tuple(include_dirs),
        source_ref=digest,
        status=status,
        reason=reason,
        evidence_files=(evidence_name,),
        missing_files=(),
        unresolved=tuple(unresolved),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def propose_recipes(
    repo_root: Path,
    *,
    evidence_files: Optional[Sequence[str]] = None,
    max_bytes: int = 65536,
    _recipe_id: Optional[str] = None,
) -> PreparationRecipeSet:
    """Propose preparation recipes from bounded repository evidence.

    Reads a bounded set of evidence files from the repository root and
    proposes structured preparation recipes.  Missing files are recorded
    but do not prevent proposals from other evidence types.

    Parameters
    ----------
    repo_root : Path
        Path to the repository root.  Must be an existing directory.
    evidence_files :
        Ordered list of evidence file paths to read.  When ``None`` (default),
        the following standard evidence files are attempted:

        * ``Makefile``
        * ``makefile``
        * ``build.sh``
        * ``setup.sh``
        * ``configs/veer.config``

    max_bytes : int
        Maximum bytes to read per evidence file.  Default 65536 (64 KiB).
    _recipe_id :
        Optional override for the recipe_id of the first proposal.  Used
        internally by :func:`propose_single_recipe`.

    Returns
    -------
    PreparationRecipeSet
        One proposal per successfully-read evidence file.  Proposals carry
        ``status`` of ``proposed``, ``unknown``, or ``unsupported``.

    Raises
    ------
    EvidenceRejected
        If the repository root is not a valid directory or ``max_bytes``
        is invalid.
    """
    if not isinstance(repo_root, Path):
        repo_root = Path(repo_root)

    reader = EvidenceReader(repo_root, max_bytes=max_bytes)

    # Default evidence files
    if evidence_files is None:
        evidence_files = [
            "Makefile",
            "makefile",
            "build.sh",
            "setup.sh",
            "configs/veer.config",
        ]

    proposals: list[PreparationRecipeProposal] = []
    evidence_idx = 0

    for evidence_name in evidence_files:
        evidence_idx += 1
        if _recipe_id is not None and evidence_idx == 1:
            recipe_id = _recipe_id
        else:
            recipe_id = f"recipe-{evidence_idx:03d}"

        # Check if file exists and is readable
        try:
            content = reader.read(evidence_name)
        except EvidenceMissing:
            # File is missing — create a placeholder proposal
            proposals.append(PreparationRecipeProposal(
                recipe_id=recipe_id,
                recipe_kind="unknown",
                status="unknown",
                reason=f"evidence file not found: {evidence_name}",
                evidence_files=(),
                missing_files=(evidence_name,),
                unresolved=("candidate_argv", "source_ref", "source_files"),
            ))
            continue
        except EvidenceRejected as exc:
            # Symlink or unsafe path — record as unsupported
            proposals.append(PreparationRecipeProposal(
                recipe_id=recipe_id,
                recipe_kind="unknown",
                status="unsupported",
                reason=f"evidence rejected: {exc}",
                evidence_files=(),
                missing_files=(),
                unresolved=("candidate_argv", "source_ref", "source_files"),
            ))
            continue

        # Determine evidence type and parse
        lower = evidence_name.lower()
        try:
            if lower in ("makefile", "makefile.win", "makefile.linux",
                          "makefile.mingw", "makefile.macos",
                          "makefile.freebsd", "makefile.solaris"):
                proposal = _makefile_to_recipe(reader, evidence_name, recipe_id=recipe_id, content=content)
            elif lower.endswith((".sh", ".bash")):
                proposal = _shell_script_to_recipe(reader, evidence_name, recipe_id=recipe_id, content=content)
            elif lower.endswith(".config"):
                proposal = _config_to_recipe(reader, evidence_name, recipe_id=recipe_id, content=content)
            else:
                # Unknown evidence type — record as unsupported
                proposal = PreparationRecipeProposal(
                    recipe_id=recipe_id,
                    recipe_kind="unknown",
                    status="unsupported",
                    reason=f"unsupported evidence type: {evidence_name!r}",
                    source_ref=_file_digest(content),
                    evidence_files=(evidence_name,),
                    missing_files=(),
                    unresolved=("candidate_argv", "recipe_kind"),
                )
        except EvidenceMissing:
            proposal = PreparationRecipeProposal(
                recipe_id=recipe_id,
                recipe_kind="unknown",
                status="unknown",
                reason=f"evidence file not found: {evidence_name}",
                evidence_files=(),
                missing_files=(evidence_name,),
                unresolved=("candidate_argv", "source_ref", "source_files"),
            )
        except EvidenceRejected as exc:
            proposal = PreparationRecipeProposal(
                recipe_id=recipe_id,
                recipe_kind="unknown",
                status="unsupported",
                reason=f"evidence rejected: {exc}",
                evidence_files=(),
                missing_files=(),
                unresolved=("candidate_argv", "source_ref", "source_files"),
            )

        proposals.append(proposal)

    return PreparationRecipeSet(tuple(proposals))


def propose_single_recipe(
    repo_root: Path,
    evidence_name: str,
    *,
    recipe_id: str = "recipe-001",
    max_bytes: int = 65536,
) -> PreparationRecipeProposal:
    """Propose a single preparation recipe from one evidence file.

    Convenience wrapper around :func:`propose_recipes` for reading a
    single evidence file.

    Parameters
    ----------
    repo_root : Path
        Path to the repository root.
    evidence_name : str
        Path to the evidence file.
    recipe_id : str
        Stable identifier for the proposal.
    max_bytes : int
        Maximum bytes to read.

    Returns
    -------
    PreparationRecipeProposal
    """
    result = propose_recipes(
        repo_root, evidence_files=[evidence_name], max_bytes=max_bytes,
        _recipe_id=recipe_id,
    )
    if result.proposals:
        return result.proposals[0]
    return PreparationRecipeProposal(
        recipe_id=recipe_id,
        recipe_kind="unknown",
        status="unknown",
        reason="no proposal generated",
        missing_files=(evidence_name,),
        unresolved=("candidate_argv", "source_ref", "source_files"),
    )
