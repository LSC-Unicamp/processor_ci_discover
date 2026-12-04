"""Phase 6C — Host-side bounded probe for locally available tool versions.

This module provides a *trusted* caller-supplied probe that discovers the
installed versions of known compiler / runtime tools on the local host.  It
is designed to feed the separate Phase 6C compatibility adapter with
evidence-only data: it never infers a required version, never installs or
downloads anything, and never claims a core is compatible.

Supported tool families (fixed allowlist)
-----------------------------------------
* ``java``  → ``java -version``   (stderr)
* ``scala`` → ``scala -version``  (stderr)
* ``perl``  → ``perl -e 'print $^V'``
* ``verilator`` → ``verilator --version``
* ``ghdl``  → ``ghdl --version``
* ``bsc``   → ``bsc -version``

Tools ``sbt`` and ``mill`` are explicitly excluded: their version invocation
may bootstrap downloads, so the probe returns *unprobed* without launching
them.  Source-declared requirements remain the source of truth.

Output contract
---------------
Each probe result is a :class:`ToolVersionProbeResult` carrying:

* ``tool_name`` — canonical tool identifier.
* ``version`` — parsed version string (e.g. ``"17.0.9"``) or ``None``.
* ``disposition`` — one of ``"installed"``, ``"unavailable"``,
  ``"unprobed"``, ``"error"``.
* ``argv`` — the fixed argv list used for the probe.
* ``output_excerpt`` — bounded excerpt of captured output (≤ 64 KiB).
* ``output_digest`` — SHA-256 hex digest of retained version-stream bytes.
* ``reason`` — human-readable explanation.

A :class:`ToolVersionProbeResults` bundles all results for a single call.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import select
import signal
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_OUTPUT_BYTES: int = 64 * 1024  # 64 KiB per tool
MAX_TIMEOUT_SECONDS: float = 5.0  # absolute ceiling
DEFAULT_TIMEOUT_SECONDS: float = 3.0

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ToolVersionProbeResult:
    """Result of probing a single tool's installed version.

    Attributes
    ----------
    tool_name : str
        Canonical tool identifier.
    version : str | None
        Parsed version string, or ``None`` when the tool could not be
        confirmed installed or the banner was unparseable.
    disposition : str
        One of ``"installed"``, ``"unavailable"``, ``"unprobed"``,
        ``"error"``.
    argv : list[str]
        The fixed argv list used for the probe.
    output_excerpt : str
        Bounded excerpt of captured output (≤ 64 KiB).
    output_digest : str
        SHA-256 hex digest of retained version-stream bytes (always present).
    reason : str
        Human-readable explanation.
    """

    tool_name: str
    version: Optional[str]
    disposition: str
    argv: List[str]
    output_excerpt: str
    output_digest: str
    reason: str

    def to_dict(self) -> Dict:
        return {
            "tool_name": self.tool_name,
            "version": self.version,
            "disposition": self.disposition,
            "argv": self.argv,
            "output_excerpt": self.output_excerpt,
            "output_digest": self.output_digest,
            "reason": self.reason,
        }


@dataclass
class ToolVersionProbeResults:
    """Container for all probe results from a single call.

    Attributes
    ----------
    results : list[ToolVersionProbeResult]
        One result per requested tool name (after deduplication).
    """

    results: List[ToolVersionProbeResult] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {"results": [r.to_dict() for r in self.results]}


# ---------------------------------------------------------------------------
# Tool registry — fixed allowlist with command templates and version patterns
# ---------------------------------------------------------------------------

# Each entry: (fixed_argv, stderr_flag, version_regex, banner_description)
# The version regex must have exactly one capturing group.
_TOOL_REGISTRY: Dict[str, tuple] = {
    "java": (
        ["java", "-version"],
        True,   # stderr
        re.compile(r'(?:openjdk|java)\s+version\s+"?(\d+(?:\.\d+)*)'),
        "Java/JDK version banner",
    ),
    "scala": (
        ["scala", "-version"],
        True,   # stderr
        re.compile(r'(?:Scala)\s+(?:code\s+runner\s+)?(?:version\s+)?(\d+\.\d+(?:\.\d+)?)'),
        "Scala version banner",
    ),
    "perl": (
        ["perl", "-e", "print $^V"],
        False,  # stdout
        re.compile(r'v?(\d+\.\d+(?:\.\d+)?)'),
        "Perl version output",
    ),
    "verilator": (
        ["verilator", "--version"],
        False,  # stdout
        re.compile(r'version\s+(\d+\.\d+(?:\.\d+)?)'),
        "Verilator version banner",
    ),
    "ghdl": (
        ["ghdl", "--version"],
        False,  # stdout
        re.compile(r'GHDL\s+(\d+\.\d+(?:\.\d+)?)'),
        "GHDL version banner",
    ),
    "bsc": (
        ["bsc", "-version"],
        False,  # stdout
        re.compile(r'(?:Bluespec|BSV)\s+bsc\s+(?:version\s+)?(\S+)'),
        "Bluespec bsc version banner",
    ),
}

# Tools that are explicitly excluded because their version invocation may
# bootstrap downloads (sbt and mill).
_EXCLUDED_TOOLS: set[str] = {"sbt", "mill"}


# ---------------------------------------------------------------------------
# Version-specific patterns — reject unrelated version tokens
# ---------------------------------------------------------------------------

# Patterns that indicate a version-like token is *not* a tool version.
_UNRELATED_VERSION_TOKENS: list[re.Pattern] = [
    re.compile(r'\b\d{4,}\b(?!\.)'),  # bare 4+ digit numbers (e.g. year, PID) but not X.Y
    re.compile(r'build-\d+'),   # build identifiers
    re.compile(r'v\d+\.\d+\.\d+'),  # git-style version tags (not tool versions)
]


def _is_unrelated_version(token: str) -> bool:
    """Return True if *token* looks like an unrelated version token."""
    for pat in _UNRELATED_VERSION_TOKENS:
        if pat.search(token):
            return True
    return False


# ---------------------------------------------------------------------------
# Bounded subprocess execution
# ---------------------------------------------------------------------------

def _probe_tool_version(
    tool_name: str,
    timeout_seconds: float,
) -> ToolVersionProbeResult:
    """Execute the fixed probe command for *tool_name* with bounded output.

    Read both pipes incrementally, retaining at most 64 KiB combined. The
    deadline covers pipe EOF, including descendants that inherit a pipe.
    """
    timeout_seconds = _validated_timeout(timeout_seconds)
    if tool_name not in _TOOL_REGISTRY:
        return ToolVersionProbeResult(
            tool_name=tool_name,
            version=None,
            disposition="error",
            argv=[],
            output_excerpt="",
            output_digest=hashlib.sha256(b"").hexdigest(),
            reason=f"Unsupported tool name: {tool_name!r}",
        )

    argv, use_stderr, version_regex, banner_desc = _TOOL_REGISTRY[tool_name]

    # Build the safe environment: clear GIT_* and proxy vars, set locale.
    safe_env = _build_safe_env()
    deadline = time.monotonic() + timeout_seconds

    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            env=safe_env,
            start_new_session=True,  # process group isolation
        )
    except OSError:
        return ToolVersionProbeResult(
            tool_name=tool_name,
            version=None,
            disposition="unavailable",
            argv=list(argv),
            output_excerpt="",
            output_digest=hashlib.sha256(b"").hexdigest(),
            reason=f"Cannot launch {argv[0]}: binary not found or not executable",
        )

    captured = {proc.stdout: bytearray(), proc.stderr: bytearray()}
    open_pipes = set(captured)
    retained = 0
    failure = None
    try:
        while open_pipes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure = f"Probe timed out after {timeout_seconds}s"
                break
            ready, _, _ = select.select(list(open_pipes), [], [], remaining)
            if not ready:
                failure = f"Probe timed out after {timeout_seconds}s"
                break
            for pipe in ready:
                # One extra byte detects overflow without retaining it.
                chunk = os.read(pipe.fileno(), min(8192, MAX_OUTPUT_BYTES - retained + 1))
                if not chunk:
                    open_pipes.remove(pipe)
                    continue
                keep = min(len(chunk), MAX_OUTPUT_BYTES - retained)
                captured[pipe].extend(chunk[:keep])
                retained += keep
                if keep < len(chunk):
                    failure = "Captured output exceeded 64 KiB limit [OUTPUT_TRUNCATED]"
                    break
            if failure:
                break
        if not failure:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure = f"Probe timed out after {timeout_seconds}s"
            else:
                try:
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    failure = f"Probe timed out after {timeout_seconds}s"
    finally:
        if failure or proc.poll() is None:
            _kill_process_group(proc.pid, force=True)
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
        for pipe in captured:
            pipe.close()

    raw_output = captured[proc.stderr if use_stderr else proc.stdout]

    output_digest = hashlib.sha256(raw_output).hexdigest()

    # Decode output
    try:
        text_output = raw_output.decode("utf-8", errors="replace")
    except Exception:
        text_output = ""

    # Build excerpt: first 512 chars + "..." if truncated
    excerpt_limit = 512
    if len(text_output) > excerpt_limit:
        excerpt = text_output[:excerpt_limit] + "..."
    else:
        excerpt = text_output

    rc = proc.returncode

    if failure:
        return ToolVersionProbeResult(
            tool_name=tool_name,
            version=None,
            disposition="error",
            argv=list(argv),
            output_excerpt=excerpt + ("\n[OUTPUT_TRUNCATED]" if "OUTPUT_TRUNCATED" in failure else ""),
            output_digest=output_digest,
            reason=failure,
        )

    if rc != 0:
        return ToolVersionProbeResult(
            tool_name=tool_name,
            version=None,
            disposition="error",
            argv=list(argv),
            output_excerpt=excerpt,
            output_digest=output_digest,
            reason=f"Probe launched but exited with code {rc}; availability is unproved",
        )

    # Try to extract version from output
    version = _extract_version(text_output, version_regex)

    if version is None:
        return ToolVersionProbeResult(
            tool_name=tool_name,
            version=None,
            disposition="error",
            argv=list(argv),
            output_excerpt=excerpt,
            output_digest=output_digest,
            reason=f"Probe succeeded but {banner_desc} could not be parsed",
        )

    return ToolVersionProbeResult(
        tool_name=tool_name,
        version=version,
        disposition="installed",
        argv=list(argv),
        output_excerpt=excerpt,
        output_digest=output_digest,
        reason=f"{banner_desc} extracted successfully",
    )


def _build_safe_env() -> Dict[str, str]:
    """Build a safe environment without launcher injection or network settings."""
    safe_env = os.environ.copy()

    # Clear Git-related variables
    for key in list(safe_env):
        if key.startswith("GIT_"):
            del safe_env[key]

    # Clear proxy variables
    for key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                "no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY"):
        safe_env.pop(key, None)

    # These can alter launchers, inject code, or override tool roots.
    for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS",
                "JAVA_OPTS", "CLASSPATH", "SCALA_OPTS", "SBT_OPTS",
                "MILL_OPTS", "PERL5OPT", "PERL5LIB", "PERLLIB",
                "VERILATOR_ROOT", "GHDL_PREFIX", "BSC_OPTIONS",
                "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH",
                "BASH_ENV", "ENV"):
        safe_env.pop(key, None)
    for key in list(safe_env):
        if key.startswith("DYLD_"):
            del safe_env[key]

    # Set safe locale
    safe_env["LC_ALL"] = "C"
    safe_env["LC_MESSAGES"] = "C"
    safe_env["LANG"] = "C"

    return safe_env


def _kill_process_group(pid: int, force: bool = False) -> None:
    """Send SIGTERM (or SIGKILL if *force*) to the process group of *pid*."""
    if pid <= 0:
        return
    try:
        sig = signal.SIGKILL if force else signal.SIGTERM
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _extract_version(text: str, regex: re.Pattern) -> Optional[str]:
    """Extract version string from *text* using *regex*.

    Returns ``None`` if no match or if the match looks unrelated.
    """
    m = regex.search(text)
    if m:
        version = m.group(1)
        # Reject unrelated version tokens
        if not _is_unrelated_version(version):
            return version
    return None


def _validated_timeout(value: float) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError("timeout_seconds must be positive and finite")
    return min(value, MAX_TIMEOUT_SECONDS)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def probe_installed_tool_versions(
    tool_names: Sequence[str],
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ToolVersionProbeResults:
    """Probe the local host for installed versions of the given tools.

    Parameters
    ----------
    tool_names : sequence of str
        Canonical tool identifiers to probe.  Duplicates are deduplicated
        in first-seen order.  Unsupported names produce an ``error``
        disposition without launching any subprocess.
    timeout_seconds : float, optional
        Per-tool timeout in seconds (default 3.0, absolute max 5.0).

    Returns
    -------
    ToolVersionProbeResults
        A structured result containing one entry per requested tool name.

    Notes
    -----
    * ``sbt`` and ``mill`` are explicitly excluded: they return
      ``disposition="unprobed"`` without any subprocess invocation.
    * The probe never installs, downloads, or infers required versions.
    * Executables are resolved from the host PATH only.
    * Captured output is bounded to 64 KiB per tool.
    """
    timeout_seconds = _validated_timeout(timeout_seconds)
    if isinstance(tool_names, (str, bytes)) or not isinstance(tool_names, Sequence):
        raise TypeError("tool_names must be a sequence of strings")
    if any(not isinstance(name, str) for name in tool_names):
        raise TypeError("tool_names must contain only strings")
    # Deduplicate in first-seen order
    seen: set[str] = set()
    unique_names: list[str] = []
    for name in tool_names:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            unique_names.append(name)

    results: list[ToolVersionProbeResult] = []

    for name in unique_names:
        # Normalize to lowercase for lookup
        norm = name.lower()

        if norm in _EXCLUDED_TOOLS:
            results.append(ToolVersionProbeResult(
                tool_name=name,
                version=None,
                disposition="unprobed",
                argv=[],
                output_excerpt="",
                output_digest=hashlib.sha256(b"").hexdigest(),
                reason=(
                    f"Tool {name!r} excluded: version invocation may "
                    f"bootstrap downloads; source-declared requirements "
                    f"remain the source of truth"
                ),
            ))
            continue

        if norm not in _TOOL_REGISTRY:
            results.append(ToolVersionProbeResult(
                tool_name=name,
                version=None,
                disposition="error",
                argv=[],
                output_excerpt="",
                output_digest=hashlib.sha256(b"").hexdigest(),
                reason=f"Unsupported tool name: {name!r}",
            ))
            continue

        result = _probe_tool_version(norm, timeout_seconds)
        # Preserve original casing in the result
        result = ToolVersionProbeResult(
            tool_name=name,
            version=result.version,
            disposition=result.disposition,
            argv=result.argv,
            output_excerpt=result.output_excerpt,
            output_digest=result.output_digest,
            reason=result.reason,
        )
        results.append(result)

    return ToolVersionProbeResults(results=results)


__all__ = [
    "ToolVersionProbeResult",
    "ToolVersionProbeResults",
    "probe_installed_tool_versions",
    "MAX_OUTPUT_BYTES",
    "MAX_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
]
