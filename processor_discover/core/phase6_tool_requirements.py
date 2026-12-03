"""Phase 6C — Repository-backed tool requirement proposals.

This module inspects *only* the provided source files and invocation evidence
to propose tool and version requirements.  It never installs tools, never
queries the running system, and never infers a precise version from a generic
missing-command error.

Supported tool families
-----------------------
* Java / JDK  — detected from ``build.sbt``, ``build.sc``, ``.java`` files,
  or invocation evidence referencing ``java``/``javac``.
* Scala       — detected from ``build.sbt``, ``build.sc``, ``.scala`` files,
  or invocation evidence referencing ``sbt``/``mill``.
* SBT         — detected from ``build.sbt`` content or ``sbt`` invocations.
* Mill        — detected from ``build.sc`` content or ``mill`` invocations.
* Perl        — detected from ``*.pl``/``*.pm`` files or invocation evidence.
* Verilator   — detected from invocation evidence referencing ``verilator``.
* GHDL        — detected from invocation evidence referencing ``ghdl``.
* Bluespec bsc — detected from invocation evidence referencing ``bsc``.

Output contract
---------------
Each proposal is a :class:`ToolRequirement` carrying:

* ``tool_name`` — canonical tool identifier.
* ``version_constraint`` — version string extracted from source, or
  ``None`` when only a generic failure was observed (never inferred).
* ``source_path`` — repository-relative path of the declaring file.
* ``source_line`` — line number within the source, or ``None``.
* ``source_hash`` — SHA-256 of the source file content.
* ``invocation_id`` — failed invocation ID, or ``None`` when the evidence
  comes purely from source inspection.
* ``status`` — ``"proposed"``, ``"unknown"``, or ``"unsupported"``.
* ``reason`` — human-readable explanation.

A :class:`ToolRequirementsResult` bundles all proposals for a single
report/diagnostic input.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ToolRequirement:
    """One tool/version requirement proposal.

    Attributes
    ----------
    tool_name : str
        Canonical tool identifier (e.g. ``"sbt"``, ``"java"``, ``"verilator"``).
    version_constraint : str | None
        Version extracted from source or invocation evidence.  ``None`` means
        the tool is required but no precise version could be determined from
        the evidence.
    source_path : str
        Repository-relative path of the declaring file, or empty when the
        evidence comes purely from invocation data.
    source_line : int | None
        Line number within the source file, or ``None``.
    source_hash : str | None
        SHA-256 hex digest of the source file content, or ``None``.
    invocation_id : str | None
        The failed invocation ID that triggered this proposal, or ``None``.
    status : str
        One of ``"proposed"``, ``"unknown"``, ``"unsupported"``.
    reason : str
        Human-readable explanation for the proposal and its status.
    """

    tool_name: str
    version_constraint: Optional[str]
    source_path: str
    source_line: Optional[int] = None
    source_hash: Optional[str] = None
    invocation_id: Optional[str] = None
    status: str = "proposed"
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "version_constraint": self.version_constraint,
            "source_path": self.source_path,
            "source_line": self.source_line,
            "source_hash": self.source_hash,
            "invocation_id": self.invocation_id,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass
class ToolRequirementsResult:
    """Container for all tool requirement proposals from one input.

    Attributes
    ----------
    requirements : list[ToolRequirement]
        All proposals.
    report_invocation_id : str | None
        The pinned report invocation ID, or ``None``.
    diagnostic_text : str | None
        Bounded diagnostic text that was analysed.
    """

    requirements: List[ToolRequirement] = field(default_factory=list)
    report_invocation_id: Optional[str] = None
    diagnostic_text: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requirements": [r.to_dict() for r in self.requirements],
            "report_invocation_id": self.report_invocation_id,
            "diagnostic_text": self.diagnostic_text,
        }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _sha256_of_file(path: Path) -> str:
    """Return the lowercase hex SHA-256 of *path*."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_rel_to_root(path: Path, root: Path) -> str:
    """Return *path* relative to *root*, as a POSIX string."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# Known version patterns found in build files and source declarations.
# Each tuple is (regex, group_index) where group_index extracts the version.
# Ordered by specificity — more specific patterns first so they match before
# generic ones.  Word boundaries prevent substring matches (e.g. "sbt" inside
# "scalaVersion").
_VERSION_PATTERNS: list[tuple[str, int]] = [
    # Scala version in build.sbt: scalaVersion := "2.13.8"
    (r'scalaVersion\s*[:=]+\s*["\'](\d+\.\d+(?:\.\d+)?)["\']', 1),
    # Scala version in log/error text: "Scala 2.12.15" or "Scala 3.3.0"
    (r'\bScala\s+(\d+\.\d+(?:\.\d+)?)', 1),
    # sbt version in build.sbt: "libraryDependencies += \"chisel3\" % \"3.5.0\""
    (r'["\'](?:chisel3|spinalhdl-core|spinalhdl-lib|chisel)\s*["\']\s*%\s*["\'](\d+\.\d+(?:\.\d+)?)["\']', 1),
    # Mill version in build.sc: version("0.11.0") or def version = "0.11.0"
    (r'version\s*=\s*["\'](\d+\.\d+(?:\.\d+)?)["\']', 1),
    (r'version\s*\(\s*["\'](\d+\.\d+(?:\.\d+)?)["\']', 1),
    # sbt version file: sbt 1.6.0  (not scalaVersion)
    (r'(?<!\w)sbt\s+(?:version\s*)?["\']?(\d+\.\d+(?:\.\d+)?)["\']?', 1),
    # Java version in source: // java 11, // Java 8, // JDK 17
    (r'\b(?:java|JDK|Java)\b\s*(?:version\s*)?(?:(\d+))', 1),
    # Perl version: use Perl 5.32, #!/usr/bin/perl -w (Perl 5)
    (r'\b(?:Perl|perl)\b\s*(?:version\s*)?(\d+\.\d+(?:\.\d+)?)', 1),
    # Verilator version from source reference: verilator 5.0xx
    (r'\bverilator\s+(?:version\s*)?(\d+\.\d+(?:\.\d+)?)', 1),
    # GHDL version: ghdl 0.37
    (r'\bghdl\s+(?:version\s*)?(\d+\.\d+(?:\.\d+)?)', 1),
    # bsc version: Bluespec bsc 202101
    (r'\bbsc\s+(?:version\s*)?(\d{4,})', 1),
]


# Tool-specific pattern index mapping.  Each tool only checks its own
# patterns so that, for example, a "Scala 2.13.8" mention in a GHDL log
# never leaks into the GHDL version.
_TOOL_PATTERNS: dict[str, list[int]] = {
    "sbt": [2, 5],         # chisel dep, sbt line (NOT scalaVersion — that's for scala)
    "scala": [0, 1],        # scalaVersion, "Scala X.Y.Z"
    "mill": [3, 4],         # version = / version(
    "java": [6],             # \bjava/JDK/Java\b
    "perl": [7],             # \bPerl\b
    "verilator": [8],        # \bverilator\b
    "ghdl": [9],             # \bghdl\b
    "bsc": [10],             # \bbsc\b
}


def _extract_version_from_text(text: str, tool_name: str) -> Optional[str]:
    """Try to extract a version string from text for *tool_name*.

    Only patterns relevant to *tool_name* are checked, preventing cross-tool
    version leakage (e.g. Scala version in a GHDL log).

    Returns ``None`` when no version pattern matches.
    """
    indices = _TOOL_PATTERNS.get(tool_name)
    if indices is None:
        return None
    for idx in indices:
        pattern, group_idx = _VERSION_PATTERNS[idx]
        m = re.search(pattern, text, re.IGNORECASE)
        if m and m.group(group_idx):
            return m.group(group_idx)
    return None


def _detect_tool_from_source_file(source_path: str, content: str, root: Path) -> list[ToolRequirement]:
    """Analyse a single source file for tool declarations.

    Returns a list of ToolRequirement proposals.  Returns at most one
    requirement per tool family; conflicts are resolved by keeping the
    more specific (lower-level) declaration.
    """
    results: list[ToolRequirement] = []
    rel_path = _file_rel_to_root(Path(source_path), root)
    file_hash = _sha256_of_file(Path(source_path))

    lower = content.lower()
    file_lower = Path(source_path).name.lower()

    # --- build.sbt → sbt + scala + java ---
    if file_lower == "build.sbt":
        # SBT is required
        sbt_ver = _extract_version_from_text(content, "sbt")
        results.append(ToolRequirement(
            tool_name="sbt",
            version_constraint=sbt_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sbt present — SBT build tool required",
        ))
        # Scala
        scala_ver = _extract_version_from_text(content, "scala")
        results.append(ToolRequirement(
            tool_name="scala",
            version_constraint=scala_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sbt present — Scala compiler required",
        ))
        # Java (SBT needs JVM)
        java_ver = _extract_version_from_text(content, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sbt present — Java/JDK required for SBT runtime",
        ))
        return results

    # --- build.sc → Mill + scala + java ---
    if file_lower == "build.sc":
        mill_ver = _extract_version_from_text(content, "mill")
        results.append(ToolRequirement(
            tool_name="mill",
            version_constraint=mill_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sc present — Mill build tool required",
        ))
        scala_ver = _extract_version_from_text(content, "scala")
        results.append(ToolRequirement(
            tool_name="scala",
            version_constraint=scala_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sc present — Scala compiler required",
        ))
        java_ver = _extract_version_from_text(content, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="build.sc present — Java/JDK required for Mill runtime",
        ))
        return results

    # --- .scala files → Scala ---
    if file_lower.endswith(".scala"):
        scala_ver = _extract_version_from_text(content, "scala")
        results.append(ToolRequirement(
            tool_name="scala",
            version_constraint=scala_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="Scala source file present — Scala compiler required",
        ))
        return results

    # --- .java files → Java ---
    if file_lower.endswith(".java"):
        java_ver = _extract_version_from_text(content, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="Java source file present — Java/JDK required",
        ))
        return results

    # --- .pl / .pm files → Perl ---
    if file_lower.endswith((".pl", ".pm")):
        perl_ver = _extract_version_from_text(content, "perl")
        results.append(ToolRequirement(
            tool_name="perl",
            version_constraint=perl_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="Perl source file present — Perl interpreter required",
        ))
        return results

    # --- .v / .sv / .vhdl / .vhd → Verilator / GHDL (HDL tools) ---
    if file_lower.endswith((".v", ".sv", ".vh", ".svh")):
        verilator_ver = _extract_version_from_text(content, "verilator")
        results.append(ToolRequirement(
            tool_name="verilator",
            version_constraint=verilator_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="Verilog/SystemVerilog source present — Verilator may be required",
        ))
        return results

    if file_lower.endswith((".vhd", ".vhdl")):
        ghdl_ver = _extract_version_from_text(content, "ghdl")
        results.append(ToolRequirement(
            tool_name="ghdl",
            version_constraint=ghdl_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="VHDL source present — GHDL may be required",
        ))
        return results

    # --- .bsv → Bluespec bsc ---
    if file_lower.endswith(".bsv"):
        bsc_ver = _extract_version_from_text(content, "bsc")
        results.append(ToolRequirement(
            tool_name="bsc",
            version_constraint=bsc_ver,
            source_path=rel_path,
            source_line=None,
            source_hash=file_hash,
            status="proposed",
            reason="Bluespec source present — bsc compiler may be required",
        ))
        return results

    return results


def _detect_tool_from_invocation(invocation: Dict[str, Any], diagnostic_text: str) -> list[ToolRequirement]:
    """Analyse a failed invocation record for tool requirements.

    Parameters
    ----------
    invocation : dict
        A ``CandidateInvocationRecord``-like dict with keys like
        ``command``, ``argv``, ``raw_log``, ``exit_code``, ``outcome``,
        ``invocation_id``.
    diagnostic_text : str
        Bounded diagnostic text.

    Returns a list of ToolRequirement proposals.
    """
    results: list[ToolRequirement] = []
    command = (invocation.get("command") or "").lower()
    argv = invocation.get("argv", [])
    raw_log = (invocation.get("raw_log") or "")
    invocation_id = invocation.get("invocation_id") or ""
    outcome = invocation.get("outcome") or ""

    combined = " ".join(str(a) for a in argv) + " " + raw_log + " " + diagnostic_text

    # --- SBT ---
    if command == "sbt" or ("sbt" in argv and any("sbt" in str(a).lower() for a in argv)):
        # Extract version from log if present
        sbt_ver = _extract_version_from_text(combined, "sbt")
        if outcome in ("failure", "blocked", "timeout"):
            # Check for missing-command evidence — do NOT infer version
            if "command not found" in raw_log.lower() or "not found" in raw_log.lower():
                results.append(ToolRequirement(
                    tool_name="sbt",
                    version_constraint=None,  # generic error — do not infer
                    source_path="",
                    invocation_id=invocation_id,
                    status="unknown",
                    reason="sbt invocation failed; generic failure observed — version not inferred",
                ))
            else:
                results.append(ToolRequirement(
                    tool_name="sbt",
                    version_constraint=sbt_ver,
                    source_path="",
                    invocation_id=invocation_id,
                    status="proposed",
                    reason=f"sbt invocation failed ({outcome}); version from evidence: {sbt_ver or 'unknown'}",
                ))
        elif outcome == "success":
            results.append(ToolRequirement(
                tool_name="sbt",
                version_constraint=sbt_ver,
                source_path="",
                invocation_id=invocation_id,
                status="proposed",
                reason="sbt invocation succeeded — version from evidence",
            ))
        # SBT always needs Scala and Java
        scala_ver = _extract_version_from_text(combined, "scala")
        results.append(ToolRequirement(
            tool_name="scala",
            version_constraint=scala_ver,
            source_path="",
            invocation_id=invocation_id,
            status="proposed",
            reason="SBT requires Scala compiler",
        ))
        java_ver = _extract_version_from_text(combined, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path="",
            invocation_id=invocation_id,
            status="proposed",
            reason="SBT requires Java/JDK runtime",
        ))
        return results

    # --- Mill ---
    if command == "mill" or ("mill" in argv and any("mill" in str(a).lower() for a in argv)):
        mill_ver = _extract_version_from_text(combined, "mill")
        if outcome in ("failure", "blocked", "timeout"):
            if "command not found" in raw_log.lower() or "not found" in raw_log.lower():
                results.append(ToolRequirement(
                    tool_name="mill",
                    version_constraint=None,
                    source_path="",
                    invocation_id=invocation_id,
                    status="unknown",
                    reason="mill invocation failed; generic failure observed — version not inferred",
                ))
            else:
                results.append(ToolRequirement(
                    tool_name="mill",
                    version_constraint=mill_ver,
                    source_path="",
                    invocation_id=invocation_id,
                    status="proposed",
                    reason=f"mill invocation failed ({outcome}); version from evidence: {mill_ver or 'unknown'}",
                ))
        elif outcome == "success":
            results.append(ToolRequirement(
                tool_name="mill",
                version_constraint=mill_ver,
                source_path="",
                invocation_id=invocation_id,
                status="proposed",
                reason="mill invocation succeeded — version from evidence",
            ))
        scala_ver = _extract_version_from_text(combined, "scala")
        results.append(ToolRequirement(
            tool_name="scala",
            version_constraint=scala_ver,
            source_path="",
            invocation_id=invocation_id,
            status="proposed",
            reason="Mill requires Scala compiler",
        ))
        java_ver = _extract_version_from_text(combined, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path="",
            invocation_id=invocation_id,
            status="proposed",
            reason="Mill requires Java/JDK runtime",
        ))
        return results

    # --- Verilator ---
    if command == "verilator" or "verilator" in combined:
        ver_ver = _extract_version_from_text(combined, "verilator")
        if outcome in ("failure", "blocked", "timeout"):
            if "command not found" in raw_log.lower() or "not found" in raw_log.lower() or "no such file" in raw_log.lower():
                results.append(ToolRequirement(
                    tool_name="verilator",
                    version_constraint=None,
                    source_path="",
                    invocation_id=invocation_id,
                    status="unknown",
                    reason="verilator invocation failed; generic failure observed — version not inferred",
                ))
            else:
                results.append(ToolRequirement(
                    tool_name="verilator",
                    version_constraint=ver_ver,
                    source_path="",
                    invocation_id=invocation_id,
                    status="proposed",
                    reason=f"verilator invocation failed ({outcome}); version from evidence: {ver_ver or 'unknown'}",
                ))
        elif outcome == "success":
            results.append(ToolRequirement(
                tool_name="verilator",
                version_constraint=ver_ver,
                source_path="",
                invocation_id=invocation_id,
                status="proposed",
                reason="verilator invocation succeeded — version from evidence",
            ))
        return results

    # --- GHDL ---
    if command == "ghdl" or "ghdl" in combined:
        ghdl_ver = _extract_version_from_text(combined, "ghdl")
        if outcome in ("failure", "blocked", "timeout"):
            if "command not found" in raw_log.lower() or "not found" in raw_log.lower():
                results.append(ToolRequirement(
                    tool_name="ghdl",
                    version_constraint=None,
                    source_path="",
                    invocation_id=invocation_id,
                    status="unknown",
                    reason="ghdl invocation failed; generic failure observed — version not inferred",
                ))
            else:
                results.append(ToolRequirement(
                    tool_name="ghdl",
                    version_constraint=ghdl_ver,
                    source_path="",
                    invocation_id=invocation_id,
                    status="proposed",
                    reason=f"ghdl invocation failed ({outcome}); version from evidence: {ghdl_ver or 'unknown'}",
                ))
        elif outcome == "success":
            results.append(ToolRequirement(
                tool_name="ghdl",
                version_constraint=ghdl_ver,
                source_path="",
                invocation_id=invocation_id,
                status="proposed",
                reason="ghdl invocation succeeded — version from evidence",
            ))
        return results

    # --- bsc (Bluespec) ---
    if command == "bsc" or "bsc" in combined:
        bsc_ver = _extract_version_from_text(combined, "bsc")
        if outcome in ("failure", "blocked", "timeout"):
            if "command not found" in raw_log.lower() or "not found" in raw_log.lower():
                results.append(ToolRequirement(
                    tool_name="bsc",
                    version_constraint=None,
                    source_path="",
                    invocation_id=invocation_id,
                    status="unknown",
                    reason="bsc invocation failed; generic failure observed — version not inferred",
                ))
            else:
                results.append(ToolRequirement(
                    tool_name="bsc",
                    version_constraint=bsc_ver,
                    source_path="",
                    invocation_id=invocation_id,
                    status="proposed",
                    reason=f"bsc invocation failed ({outcome}); version from evidence: {bsc_ver or 'unknown'}",
                ))
        elif outcome == "success":
            results.append(ToolRequirement(
                tool_name="bsc",
                version_constraint=bsc_ver,
                source_path="",
                invocation_id=invocation_id,
                status="proposed",
                reason="bsc invocation succeeded — version from evidence",
            ))
        return results

    # --- java / javac ---
    if command in ("java", "javac") or command.startswith("java ") or command.startswith("javac "):
        java_ver = _extract_version_from_text(combined, "java")
        results.append(ToolRequirement(
            tool_name="java",
            version_constraint=java_ver,
            source_path="",
            invocation_id=invocation_id,
            status="proposed",
            reason=f"Java invocation ({command}) observed — version from evidence: {java_ver or 'unknown'}",
        ))
        return results

    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def analyse_source_declarations(
    repo_root: str,
    source_paths: Sequence[str],
) -> ToolRequirementsResult:
    """Scan source files for tool/version declarations.

    Parameters
    ----------
    repo_root : str
        Path to the repository root.
    source_paths : sequence of str
        Absolute or relative paths to source files within the repository.

    Returns a :class:`ToolRequirementsResult` with one proposal per
    detected tool family.
    """
    root = Path(repo_root).resolve()
    all_requirements: list[ToolRequirement] = []
    seen_tools: set[str] = set()

    for raw_path in source_paths:
        file_path = Path(raw_path)
        if not file_path.is_file():
            continue
        # Reject symlinks to prevent unsafe path traversal
        if file_path.is_symlink():
            continue
        # Reject files outside the repository root
        try:
            file_path.resolve().relative_to(root)
        except ValueError:
            continue
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except (OSError, UnicodeError):
            continue

        proposals = _detect_tool_from_source_file(str(file_path), content, root)
        for p in proposals:
            # Deduplicate by tool_name + source_path
            dedup_key = (p.tool_name, p.source_path)
            if dedup_key not in seen_tools:
                seen_tools.add(dedup_key)
                all_requirements.append(p)

    return ToolRequirementsResult(
        requirements=all_requirements,
        report_invocation_id=None,
        diagnostic_text=None,
    )


def analyse_failed_invocation(
    invocation: Dict[str, Any],
    diagnostic_text: str = "",
) -> ToolRequirementsResult:
    """Analyse a single failed invocation record.

    Parameters
    ----------
    invocation : dict
        A ``CandidateInvocationRecord``-like dict.
    diagnostic_text : str
        Bounded diagnostic text from the report.

    Returns a :class:`ToolRequirementsResult` with proposals derived
    from the invocation evidence.
    """
    proposals = _detect_tool_from_invocation(invocation, diagnostic_text)
    return ToolRequirementsResult(
        requirements=proposals,
        report_invocation_id=invocation.get("invocation_id", ""),
        diagnostic_text=diagnostic_text or None,
    )


def analyse_failed_invocations(
    invocations: Sequence[Dict[str, Any]],
    diagnostic_text: str = "",
    report_invocation_id: str | None = None,
) -> ToolRequirementsResult:
    """Analyse multiple failed invocations.

    Deduplicates by tool_name + invocation_id.
    """
    seen: set[tuple[str, str]] = set()
    all_requirements: list[ToolRequirement] = []

    for inv in invocations:
        proposals = _detect_tool_from_invocation(inv, diagnostic_text)
        for p in proposals:
            key = (p.tool_name, p.invocation_id or "")
            if key not in seen:
                seen.add(key)
                all_requirements.append(p)

    return ToolRequirementsResult(
        requirements=all_requirements,
        report_invocation_id=report_invocation_id,
        diagnostic_text=diagnostic_text or None,
    )


def propose_tool_requirements(
    repo_root: str,
    source_paths: Sequence[str],
    invocations: Sequence[Dict[str, Any]],
    diagnostic_text: str = "",
    report_invocation_id: str | None = None,
) -> ToolRequirementsResult:
    """Main entry point: combine source inspection and invocation evidence.

    Parameters
    ----------
    repo_root : str
        Repository root path.
    source_paths : sequence of str
        Source file paths to inspect.
    invocations : sequence of dict
        Failed invocation records.
    diagnostic_text : str
        Bounded diagnostic text.
    report_invocation_id : str | None
        The pinned report invocation ID.

    Returns a :class:`ToolRequirementsResult` with all proposals.
    """
    source_result = analyse_source_declarations(repo_root, source_paths)
    inv_result = analyse_failed_invocations(invocations, diagnostic_text, report_invocation_id)

    # Merge: keep source-based proposals first, then invocation-based.
    # Deduplication is by (tool_name, source_path, invocation_id) so that
    # the same tool from a different evidence source is preserved.
    seen_keys: set[tuple[str, str, str]] = set()
    merged: list[ToolRequirement] = []

    for req in source_result.requirements + inv_result.requirements:
        key = (req.tool_name, req.source_path, req.invocation_id or "")
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(req)

    return ToolRequirementsResult(
        requirements=merged,
        report_invocation_id=report_invocation_id or source_result.report_invocation_id or inv_result.report_invocation_id,
        diagnostic_text=diagnostic_text or source_result.diagnostic_text or inv_result.diagnostic_text,
    )


__all__ = [
    "ToolRequirement",
    "ToolRequirementsResult",
    "analyse_source_declarations",
    "analyse_failed_invocation",
    "analyse_failed_invocations",
    "propose_tool_requirements",
]
