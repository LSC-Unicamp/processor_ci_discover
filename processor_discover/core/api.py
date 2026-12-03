from dataclasses import dataclass, field
from hashlib import sha256
import math
import re
import time
from pathlib import Path
from typing import List, Optional, Dict, Any


class UnsupportedResultVersion(ValueError):
    """The requested CLI result major version is unavailable."""


def negotiate_result_version(requested: str) -> str:
    """Return the current v1 wire version for a syntactically valid v1 request.

    Call before discovery so an unsupported major cannot publish artifacts.
    Syntax errors are ValueError; unsupported majors use the dedicated subclass.
    """
    if not isinstance(requested, str) or re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", requested) is None:
        raise ValueError("result version must be MAJOR.MINOR (for example 1.0)")
    major, _minor = (int(part) for part in requested.split("."))
    if major != 1:
        raise UnsupportedResultVersion(f"unsupported result version {requested}; supported major is 1")
    return "1.0"


def compute_candidate_id(
    top_module: Optional[str],
    top_file: Optional[str],
    files: List[str],
    include_dirs: List[str],
    extra_flags: List[str],
    parameters: Dict[str, Any],
    build_context: Dict[str, Any],
    repo_root: Optional[str] = None,
) -> str:
    """Return a deterministic 64-char hex SHA-256 ID for a candidate.

    The ID is stable across checkout roots (when ``repo_root`` is provided)
    and changes when the build context changes.  Source-file order is
    preserved — two candidates with the same files in different order get
    different IDs — while ``include_dirs`` are sorted so that include-order
    does not affect identity.

    When *repo_root* is provided, *files*, *include_dirs*, and *top_file* are
    normalised to be relative to that root, making the ID portable across
    different checkout locations.
    """
    import json
    from pathlib import Path

    if repo_root is not None:
        root = Path(repo_root).resolve()

        def _rel(p: str) -> str:
            try:
                full = Path(p)
                if full.is_absolute():
                    return str(full.relative_to(root))
                return p
            except ValueError:
                return p

        files = [_rel(f) for f in files]
        include_dirs = [_rel(d) for d in include_dirs]
        if top_file is not None:
            top_file = _rel(top_file)

    payload = {
        "top_module": top_module,
        "top_file": top_file,
        "files": files,
        "include_dirs": sorted(include_dirs),
        "extra_flags": extra_flags,
        "parameters": json.dumps(parameters, sort_keys=True, default=str),
        "build_context": json.dumps(build_context, sort_keys=True, default=str),
    }
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return sha256(canonical.encode("utf-8")).hexdigest()


# Patterns that match transient tool workdir arguments that must be
# normalised (replaced with a placeholder) for replay and invocation-id
# stability.  Kept here so both the dataclass and the hashing code share
# one source of truth.  Each entry is a 3-tuple:
#   (full-line-match-regex, replacement-string, short-match-regex)
# The third element mirrors the ``_WORKDIR_RE`` compiled pattern in
# ``ghdl_runner.py`` so that both modules stay in sync.
_WORKDIR_PATTERNS: list[tuple[str, str, str]] = [
    (r"^--workdir=.*?ghdl_work_.+", "--workdir=__WORKDIR__", r"^--workdir=.*?ghdl_work_.+"),
]


def _normalize_argv(argv: List[str]) -> List[str]:
    """Return *argv* with transient workdir arguments replaced by their replay form.

    Each entry in ``_WORKDIR_PATTERNS`` is a 3-tuple::

        (full-line-match, replacement, short-match)

    where *full-line-match* is the primary regex used to test whether an argument
    is a transient workdir argument, and *replacement* is the string that replaces
    it.  The third element (a short match pattern) is for the benefit of runners
    that need a lightweight regex (see ``ghdl_runner._WORKDIR_RE``).

    This produces a *replay argv* — stable across runs — while the original
    argv (evidence of the exact command executed) is kept in the ``argv`` field.
    """
    normalized: List[str] = []
    for arg in argv:
        for pattern, replacement, _short in _WORKDIR_PATTERNS:
            if re.match(pattern, arg):
                normalized.append(replacement)
                break
        else:
            normalized.append(arg)
    return normalized


def compute_invocation_id(
    command: str,
    argv: List[str],
    input_files: List[str],
    raw_log: str,
    exit_code: Optional[int],
    outcome: str,
) -> str:
    """Return a deterministic 64-char hex SHA-256 ID for an invocation.

    The ID is based on the full set of invocation data, so that
    identical invocations across runs produce the same ID.

    Transient workdir paths (e.g. ``--workdir=/tmp/ghdl_work_…``) in
    *argv* are replaced by ``__WORKDIR__`` before hashing, so the ID
    remains stable across different temp roots.  The original argv is
    preserved in the record and used as-is for evidence.
    """
    import json

    normalized_argv = _normalize_argv(argv)

    payload = {
        "command": command,
        "argv": normalized_argv,
        "input_files": input_files,
        "raw_log": raw_log,
        "exit_code": exit_code,
        "outcome": outcome,
    }
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class CandidateInvocationRecord:
    """Captures a single tool invocation for one candidate.

    Fields
    ------
    command : str
        Human-readable command name (e.g. "verilator", "ghdl analyze").
    argv : list[str]
        **Exact** argument vector passed to the subprocess (evidence of
        what was actually run — unmodified, including transient workdir
        paths).
    replay_argv : list[str]
        Normalised argv with transient workdir paths replaced by their
        replay form (e.g. ``--workdir=__WORKDIR__``).  Suitable for replay
        on a different machine because it does not refer to deleted temp
        directories.  The user must substitute a writable temp directory
        and set CWD to the repo root before replaying.
    input_files : list[str]
        Repo-relative input file paths extracted from argv (source files, etc.).
    source_files : list[str]
        Full snapshot of source files used for this invocation, recorded
        at the time of execution.  For analyze, this is the same as
        ``input_files``; for elaborate, this captures all previously
        analyzed files plus the top entity.
    include_dirs : list[str]
        Include directories passed to the tool for this invocation,
        recorded at the time of execution.
    raw_log : str
        Captured stdout/stderr from the subprocess.
    exit_code : int | None
        Process exit code, or ``None`` when not available.
    outcome : str
        One of "success", "failure", "timeout", "skipped".
    reason : str
        Explanation for the outcome (empty string when not applicable).
        Especially useful for "skipped" invocations.
    invocation_id : str
        Within a CandidateResult, deterministic SHA-256 of candidate_id and
        invocation_index; identical retries remain individually addressable.
    replay_fingerprint : str
        Content fingerprint of the normalized replay command and result.
    invocation_index : int
        One-based, per-candidate index assigned during CandidateResult creation.
        Guarantees every invocation record has a unique ``(candidate_id,
        invocation_index)`` pair even when content hashes collide on
        identical retries.
    output_truncated : bool
        Whether the tool output was truncated at the configured limit.
    output_bytes_seen : int or None
        Total bytes read from the tool output before truncation (or the full
        size when not truncated).
    output_limit_bytes : int or None
        The configured byte limit that triggered *output_truncated* when
        *output_bytes_seen* exceeds it.
    cwd : str or None
        Working directory at the time the invocation was executed.  Used by
        the Bluespec report adapter to preserve the ``bsc`` working directory
        so that replay can be performed in the correct context.
    elapsed_seconds : float or None
        Monotonic duration in seconds of the attempted tool command,
        measured from ``time.monotonic()``.  Non-negative when present;
        omitted (``None``) when the command was never executed (e.g. the
        executable or core name was missing before the subprocess call).
        Not included in the invocation identity or replay fingerprint
        because runtime duration is volatile.
    artifact_digests : dict[str, str]
        Repository-relative emitted artifact path to exact lowercase SHA-256
        of bytes written. Not included in invocation identity or fingerprint.
    isolation_mode : str or None
        Isolation used for repository-owned preparation, or ``blocked`` when
        the sandbox could not be established. Omitted for ordinary HDL tools.
    """

    command: str = ""
    argv: List[str] = field(default_factory=list)
    replay_argv: List[str] = field(default_factory=list)
    input_files: List[str] = field(default_factory=list)
    source_files: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    raw_log: str = ""
    exit_code: Optional[int] = None
    outcome: str = "skipped"
    reason: str = ""
    invocation_id: str = ""
    replay_fingerprint: str = ""
    invocation_index: int = 0
    output_truncated: bool = False
    output_bytes_seen: Optional[int] = None
    output_limit_bytes: Optional[int] = None
    cwd: Optional[str] = None
    elapsed_seconds: Optional[float] = None
    artifact_digests: Dict[str, str] = field(default_factory=dict)
    artifact_inputs: Dict[str, List[str]] = field(default_factory=dict)
    cleanup_limitation: Optional[str] = None
    isolation_mode: Optional[str] = None
    not_run_reason: Optional[str] = None

    def __post_init__(self) -> None:
        # When replay_argv is not supplied, derive it from the exact argv.
        if not self.replay_argv and self.argv:
            self.replay_argv = _normalize_argv(self.argv)
        if not self.replay_fingerprint:
            self.replay_fingerprint = compute_invocation_id(
                self.command,
                self.replay_argv,  # use normalised argv for stable ID
                self.input_files,
                self.raw_log,
                self.exit_code,
                self.outcome,
            )
        if not self.invocation_id:
            self.invocation_id = self.replay_fingerprint

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "command": self.command,
            "argv": self.argv,
            "replay_argv": self.replay_argv,
            "input_files": self.input_files,
            "source_files": self.source_files,
            "include_dirs": self.include_dirs,
            "raw_log": self.raw_log,
            "exit_code": self.exit_code,
            "outcome": self.outcome,
            "reason": self.reason,
            "invocation_id": self.invocation_id,
            "replay_fingerprint": self.replay_fingerprint,
            "invocation_index": self.invocation_index,
            "output_truncated": self.output_truncated,
            "output_bytes_seen": self.output_bytes_seen,
            "output_limit_bytes": self.output_limit_bytes,
            "cwd": self.cwd,
            "cleanup_limitation": self.cleanup_limitation,
        }
        if self.elapsed_seconds is not None:
            payload["elapsed_seconds"] = self.elapsed_seconds
        if self.artifact_digests:
            payload["artifact_digests"] = self.artifact_digests
            payload["artifact_inputs"] = self.artifact_inputs or {
                path: list(self.input_files) for path in self.artifact_digests
            }
        if self.isolation_mode is not None:
            payload["isolation_mode"] = self.isolation_mode
        if self.outcome in ("skipped", "unavailable") and self.exit_code is None:
            payload["not_run_reason"] = self.not_run_reason or self.reason or "command was not launched"
        return payload


SOURCE_CONTEXT_MAX = 512


@dataclass
class DiagnosticRecord:
    """A structured diagnostic extracted from a tool's error output.

    Fields
    ------
    category : str
        High-level classification of the diagnostic.  One of:
        ``missing_module``, ``missing_entity``, ``missing_include``,
        ``missing_package``, ``missing_port``, ``syntax_error``,
        ``undefined_macro``, ``tool_failure``, ``unknown``,
        ``source_ordering``, ``parameter_port_mismatch``,
        ``unsupported_language_construct``, ``vendor_ip_dependency``.
    severity : str
        Tool-evidenced ``error`` or ``warning``, otherwise ``unknown``.
    raw_message : str
        The original error / warning line emitted by the tool.
    candidate_id : str
        The ``candidate_id`` of the ``CandidateResult`` this diagnostic
        belongs to.  Filled automatically in ``__post_init__`` when empty.
    invocation_id : str
        The invocation ID that produced this diagnostic.  Empty when the
        diagnostic spans multiple invocations.
    file : str | None
        Source file path (relative to repo root) referenced by the
        diagnostic, or ``None`` when not specified.
    line : int | None
        Line number within *file*, or ``None``.
    column : int | None
        Column number within *line*, or ``None``.
    source_context : str | None
        A short snippet of source code around the diagnostic location,
        bounded to :data:`SOURCE_CONTEXT_MAX` characters.  Empty strings
        are normalised to ``None``.
    recovery_class : str
        Heuristic recovery class.  One of:
        ``auto_add_file``, ``auto_add_include_dir``, ``manual_edit``,
        ``auto_define``, ``fallback``, ``none``.
    """

    category: str = "unknown"
    raw_message: str = ""
    candidate_id: str = ""
    invocation_id: str = ""
    file: Optional[str] = None
    line: Optional[int] = None
    column: Optional[int] = None
    source_context: Optional[str] = None
    recovery_class: str = "none"
    severity: str = "unknown"

    def __post_init__(self) -> None:
        if self.source_context and len(self.source_context) > SOURCE_CONTEXT_MAX:
            self.source_context = self.source_context[:SOURCE_CONTEXT_MAX]
        if self.source_context == "":
            self.source_context = None
        if not self.candidate_id:
            # Will be set by the runner after the candidate_id is known.
            pass

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "severity": self.severity,
            "raw_message": self.raw_message,
            "candidate_id": self.candidate_id,
            "invocation_id": self.invocation_id,
            "file": self.file,
            "line": self.line,
            "column": self.column,
            "source_context": self.source_context,
            "recovery_class": self.recovery_class,
        }


def propose_source_sets(repo_root: str, files: List[str], *,
                        source_files: Optional[List[str]] = None,
                        simulation_files: Optional[List[str]] = None,
                        default_library: Optional[str] = None,
                        library_overrides: Optional[Dict[str, str]] = None,
                        generated_files: Optional[List[str]] = None,
                        simulation_exclude: Optional[List[str]] = None,
                        simulation_include: Optional[List[str]] = None,
                        simulation_ordered_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Candidate-only ordered source proposal; never an operational config.

    Generated paths are trusted only after the caller verified lineage. All
    other paths must exist inside the pinned checkout.
    """
    root = Path(repo_root).resolve()
    errors: List[str] = []
    generated = set(generated_files or [])

    def checked(values: List[str], role: str) -> List[str]:
        result: List[str] = []
        for value in values:
            if not isinstance(value, str) or not value or "\\" in value or any(ord(c) < 32 for c in value):
                errors.append(f"invalid_{role}: {value!r}")
                continue
            path = Path(value)
            resolved = (root / path).resolve()
            if not resolved.is_relative_to(root):
                errors.append(f"path_escape_{role}: {value!r}")
                continue
            relative = resolved.relative_to(root).as_posix()
            if relative in result:
                errors.append(f"duplicate_{role}: {relative}")
            elif not resolved.is_file() and relative not in generated:
                errors.append(f"missing_{role}: {relative}")
            else:
                result.append(relative)
        return result

    base = checked(files, "base")
    authored = checked(source_files or [], "authored")
    simulation = checked(simulation_files if simulation_files is not None else files, "simulation")
    excluded = (checked(simulation_exclude, "simulation_exclude") if simulation_exclude is not None
                else [path for path in base if path not in simulation])
    included = (checked(simulation_include, "simulation_include") if simulation_include is not None
                else [path for path in simulation if path not in base])
    for path in excluded:
        if path not in base:
            errors.append(f"unknown_simulation_exclusion: {path}")
    for path in included:
        if path in base:
            errors.append(f"duplicate_simulation_inclusion: {path}")
    effective = [path for path in base if path not in excluded] + included
    stage = {"exclude": excluded, "include": included, "effective_files": effective}
    if simulation_ordered_override is not None:
        override = simulation_ordered_override
        required = {"files", "reason", "evidence_ref", "review_target"}
        if not isinstance(override, dict) or set(override) != required:
            errors.append("invalid_simulation_ordered_override: neutral metadata shape required")
        elif not all(isinstance(override[key], str) and override[key]
                     for key in required - {"files"}):
            errors.append("invalid_simulation_ordered_override: review metadata required")
        elif not isinstance(override["files"], list):
            errors.append("invalid_simulation_ordered_override: files must be an ordered list")
        else:
            ordered = checked(override["files"], "simulation_override")
            if len(ordered) != len(effective) or set(ordered) != set(effective):
                errors.append("simulation_override_membership: override may change order only")
            elif simulation_files is None or ordered != simulation:
                errors.append("simulation_override_selection_mismatch: reviewed order must match selection")
            else:
                stage["ordered_override"] = {**override, "files": ordered}
                stage["effective_files"] = ordered
    elif effective != simulation:
        errors.append("simulation_order_unrepresentable: exact exclusion then ordered inclusion changes order")
    overrides = library_overrides or {}
    for path in overrides:
        if path not in base or Path(path).suffix.lower() not in {".vhd", ".vhdl"}:
            errors.append(f"invalid_vhdl_library_override: {path}")
    languages = {".sv": "systemverilog", ".svh": "systemverilog",
                 ".v": "verilog", ".vh": "verilog",
                 ".vhd": "vhdl", ".vhdl": "vhdl"}
    file_languages = []
    for path in base:
        language = languages.get(Path(path).suffix.lower())
        if language is None:
            errors.append(f"unsupported_file_language: {path}")
        file_languages.append({"path": path, "language": language,
                               "library": (overrides.get(path, default_library)
                                           if language == "vhdl" else None)})
    if any(item["language"] == "vhdl" for item in file_languages) and any(
            item["language"] in {"verilog", "systemverilog"} for item in file_languages):
        errors.append("unsupported_mixed_language: combined frontend unavailable")
    return {"status": "invalid" if errors else "proposed",
            "files": base, "source_files": authored,
            "simulation": stage,
            "file_languages": file_languages, "vhdl": {"default_library": default_library,
                                                    "library_overrides": overrides},
            "errors": errors, "publication_gate": "CFG-02 effective-job comparison"}


@dataclass
class CandidateResult:
    """Captures the full result of attempting to build one candidate config.

    Fields
    ------
    top_module : str or None
        The candidate module name that was tried.
    top_file : str or None
        Source file where *top_module* is declared (relative to repo root).
    roles : list[str]
        Provenance roles: "requested", "first_heuristic", "fallback", etc.
    heuristic_rank : int
        Heuristic rank assigned by ``rank_top_candidates`` (1 = best).
    status : str
        One of "compilation_success", "failure", "partial", "inconclusive".
    files : list[str]
        Final file list that was used to compile this candidate.
    include_dirs : list[str]
        Include directories used for compilation.
    extra_flags : list[str]
        Compiler / simulator flags applied.
    parameters : dict[str, Any]
        Any simulator-specific parameters.
    build_context : dict[str, Any]
        Build context (e.g. target, flags).
    compile_command : list[str] | str
        The last compilation command run, or an empty string if none ran.
    exit_code : int | None
        Process exit code, or ``None`` when not available.
    errors : list[str]
        Raw error / diagnostic strings extracted from the simulator log.
    log_path : str | None
        Path to the full log file written to disk (``None`` when not saved).
    invocations : list[CandidateInvocationRecord]
        Ordered tool-invocation records (one per subprocess call or early-failure).
    candidate_id : str
        Deterministic SHA-256 of the normalized candidate identity (Phase 2A).
        Computed automatically on construction when empty.
    repo_root : str | None
        Absolute path of the repository root at discovery time.  Used to
        normalise file paths so the same repository checked out at different
        locations produces one stable ``candidate_id``.
    diagnostics : list[DiagnosticRecord]
        Structured diagnostic records extracted from tool errors (Phase 2B).
    """

    top_module: Optional[str] = None
    top_file: Optional[str] = None
    roles: List[str] = field(default_factory=list)
    heuristic_rank: int = 0
    status: str = "failure"
    files: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    extra_flags: List[str] = field(default_factory=list)
    parameters: Dict[str, Any] = field(default_factory=dict)
    build_context: Dict[str, Any] = field(default_factory=dict)
    compile_command: List[str] | str = ""
    exit_code: Optional[int] = None
    errors: List[str] = field(default_factory=list)
    log_path: Optional[str] = None
    invocations: List[CandidateInvocationRecord] = field(default_factory=list)
    candidate_id: str = ""
    repo_root: Optional[str] = None
    diagnostics: List[DiagnosticRecord] = field(default_factory=list)
    define_evidence: List[Dict[str, str]] = field(default_factory=list)
    validation_level: Optional[str] = None
    source_sets: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.validation_level is None:
            # The intended frontend is known from invocation evidence, even
            # when a missing input prevented launch. A file extension alone
            # cannot establish that an HDL validation was attempted.
            commands = [inv.command.split(" ", 1)[0].lower() for inv in self.invocations]
            if "ghdl" in commands:
                self.validation_level = "analyze_elaborate"
            elif "verilator" in commands:
                self.validation_level = "lint"
        if not self.candidate_id:
            self.candidate_id = compute_candidate_id(
                self.top_module,
                self.top_file,
                self.files,
                self.include_dirs,
                self.extra_flags,
                self.parameters,
                self.build_context,
                repo_root=self.repo_root,
            )
        for index, invocation in enumerate(self.invocations, 1):
            invocation.invocation_index = index
            invocation.invocation_id = sha256(
                f"{self.candidate_id}:{index}".encode("utf-8")
            ).hexdigest()
        if not self.diagnostics and self.invocations and self.errors:
            skipped = self.invocations[0]
            if skipped.outcome == "skipped" and self.errors[0].startswith((
                "Missing source file:", "Entity '",
            )):
                self.diagnostics.append(DiagnosticRecord(
                    category="unknown", raw_message=self.errors[0],
                    candidate_id=self.candidate_id,
                    invocation_id=skipped.invocation_id,
                ))

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "top_module": self.top_module,
            "top_file": self.top_file,
            "roles": self.roles,
            "heuristic_rank": self.heuristic_rank,
            "status": self.status,
            "validation_level": self.validation_level,
            "files": self.files,
            "source_sets": self.source_sets,
            "include_dirs": self.include_dirs,
            "extra_flags": self.extra_flags,
            "parameters": self.parameters,
            "build_context": self.build_context,
            "compile_command": self.compile_command,
            "exit_code": self.exit_code,
            "errors": self.errors,
            "log_file": self.log_path,
            "invocations": [i.to_dict() for i in self.invocations],
            "candidate_id": self.candidate_id,
            "repo_root": self.repo_root,
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }
        if self.define_evidence:
            result["define_evidence"] = self.define_evidence
        return result


@dataclass
class DiscoveryReport:
    """Captures the full discovery outcome for one processor repository.

    Fields
    ------
    repo_name : str
        Name of the processor repository (used as config key).
    repository_url : str
        The original Git URL that was cloned.
    report_schema_version : str
        Version of *this* report schema (``"1.0"``), independent of the
        canonical config schema_version below.
    schema_version : str
        Flat producer validation snapshot version (currently ``"2.0"``).
    candidates : list[CandidateResult]
        All candidate configs explored during discovery, in order.
    successful_candidate : CandidateResult | None
        The candidate that produced a working config (if any).
    output_json : dict[str, Any] | None
        Flat producer validation snapshot. The canonical successful core
        document is written separately in neutral core-config/v1 form.
    preparation_invocations : list[CandidateInvocationRecord]
        Ordered preparation commands run before candidate selection.
    """

    repo_name: str = ""
    repository_url: str = ""
    report_schema_version: str = "1.0"
    schema_version: str = "2.0"
    candidates: List[CandidateResult] = field(default_factory=list)
    ranking: List[Dict[str, Any]] = field(default_factory=list)
    successful_candidate: Optional[CandidateResult] = None
    output_json: Optional[Dict[str, Any]] = None
    provenance: Dict[str, Any] = field(default_factory=dict)
    preparation_invocations: List[CandidateInvocationRecord] = field(default_factory=list)
    stop_reason: str = "none"
    untried_candidates: List[Dict[str, str]] = field(default_factory=list)
    report_kind: str = "discovery"
    producer: str = "processor_discover"
    core_input_digest: Optional[str] = None  # None absent, "unavailable" when requested but unreadable
    repo_root: Optional[str] = field(default=None, repr=False)
    manifest_selection: Optional[Dict[str, Any]] = None
    source_plan: Optional[Dict[str, Any]] = None
    generated_lineage: Optional[Dict[str, Any]] = None
    generator_recipes: Optional[List[Dict[str, Any]]] = None
    provenance_records: Optional[List[Dict[str, Any]]] = None
    catalog_proposals: Optional[Dict[str, Any]] = None
    provisional_clues: Optional[List[Dict[str, Any]]] = None
    field_evidence: Optional[List[Dict[str, Any]]] = None
    metadata_proposals: Optional[Dict[str, Any]] = None
    interface_clues: Optional[Dict[str, Any]] = None
    effective_compilation_inputs: Optional[Dict[str, Any]] = None
    cache_evidence: Optional[Dict[str, Any]] = None
    parameter_search: Optional[Dict[str, Any]] = None
    canonical_config_path: Optional[str] = field(default=None, repr=False)

    def to_dict(self) -> Dict[str, Any]:
        import json
        import tempfile

        for i, inv in enumerate(self.preparation_invocations, 1):
            inv.invocation_index = i
            inv.invocation_id = sha256(
                json.dumps(
                    [self.repository_url, self.repo_name, "preparation", i],
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()

        candidates = [c.to_dict() for c in self.candidates]
        preparation = [inv.to_dict() for inv in self.preparation_invocations]
        artifacts = [
            {"invocation_id": inv["invocation_id"], "path": path, "sha256": digest,
             "source_inputs": inv.get("artifact_inputs", {}).get(path, [])}
            for inv in preparation + [i for c in candidates for i in c.get("invocations", [])]
            for path, digest in sorted(inv.get("artifact_digests", {}).items())
        ]
        outcomes = [i.get("outcome") for i in preparation + [i for c in candidates for i in c.get("invocations", [])]]
        if self.successful_candidate is not None:
            final_status = "success"
        elif self.stop_reason != "none" or any(c.get("status") == "inconclusive" for c in candidates) or any(o in ("unavailable", "timeout", "blocked") for o in outcomes):
            final_status = "blocked"
        else:
            final_status = "no_success"
        data = {
            "report_schema_version": self.report_schema_version,
            "report_kind": self.report_kind,
            "producer": self.producer,
            "producer_version": self.provenance.get("discover_version", "unavailable"),
            "final_status": final_status,
            "source_revision": self.provenance.get("repository_revision") or "unavailable",
            "source_dirty": self.provenance.get("repository_dirty"),
            "source_pin_reusable": bool(
                self.provenance.get("repository_dirty") is False
                and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", self.provenance.get("repository_revision") or "")
                and isinstance(self.provenance.get("source_digests"), dict)
                and self.provenance["source_digests"]
                and all(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
                        for digest in self.provenance["source_digests"].values())
            ),
            "core_input_digest": self.core_input_digest,
            "tool_versions": self.provenance.get("tool_versions", {"verilator": "unavailable", "ghdl": "unavailable"}),
            "artifact_references": artifacts,
            "repo_name": self.repo_name,
            "repository_url": self.repository_url,
            "schema_version": self.schema_version,
            "candidates": candidates,
            "ranking": self.ranking,
            "successful_candidate": (
                self.successful_candidate.to_dict()
                if self.successful_candidate
                else None
            ),
            "output_json": self.output_json,
            "provenance": self.provenance,
            "preparation_invocations": preparation,
            "stop_reason": self.stop_reason,
            "untried_candidates": self.untried_candidates,
            "manifest_selection": self.manifest_selection,
            "source_plan": self.source_plan,
            "generated_lineage": self.generated_lineage,
            "generator_recipes": self.generator_recipes,
            "provenance_records": self.provenance_records,
            "catalog_proposals": self.catalog_proposals,
            "provisional_clues": self.provisional_clues,
            "canonical_config_artifact": None,
            "source_sets": ({
                "files": [f["path"] for f in self.generated_lineage["generated_files"]],
                "source_files": [f["path"] for f in self.generated_lineage["authored_sources"]],
            } if self.generated_lineage else None),
        }
        if self.field_evidence is not None:
            data["field_evidence"] = self.field_evidence
        if self.metadata_proposals is not None:
            data["metadata_proposals"] = self.metadata_proposals
        if self.interface_clues is not None:
            data["interface_clues"] = self.interface_clues
        if self.effective_compilation_inputs is not None:
            data["effective_compilation_inputs"] = self.effective_compilation_inputs
        if self.cache_evidence is not None:
            data["cache_evidence"] = self.cache_evidence
        if self.parameter_search is not None:
            data["parameter_search"] = self.parameter_search
        temporary_root = re.escape(tempfile.gettempdir().rstrip("/"))
        staged_path = re.compile(
            temporary_root
            + r"(?:/[^/\s\"']+)*/(?:discover-chisel|processor-ci-bluespec|processor-ci-bender|processor-ci-fusesoc)-[^/\s\"']+"
        )
        def normalize(value):
            if isinstance(value, str):
                if self.repo_root:
                    value = value.replace(self.repo_root, "__REPO__")
                value = staged_path.sub("__WORKDIR__", value)
                return re.sub(r"__REPO__/ghdl_work_[^/\s\"']+", "__WORKDIR__", value)
            return value
        def invocation_identity(inv):
            return {key: normalize(inv.get(key)) for key in ("command", "outcome", "exit_code", "reason", "not_run_reason")} | {
                "replay_argv": [normalize(arg) for arg in inv.get("replay_argv", [])],
                "input_files": [normalize(p) for p in inv.get("input_files", [])],
                "source_files": [normalize(p) for p in inv.get("source_files", [])],
                "include_dirs": [normalize(p) for p in inv.get("include_dirs", [])],
                "artifacts": inv.get("artifact_digests", {}),
                "artifact_inputs": {path: [normalize(source) for source in sources]
                                    for path, sources in inv.get("artifact_inputs", {}).items()},
            }
        identity = {
            "kind": self.report_kind, "version": self.report_schema_version,
            "repo_name": self.repo_name, "repository_url": self.repository_url,
            "source_revision": data["source_revision"], "source_dirty": data["source_dirty"],
            "source_digests": self.provenance.get("source_digests", {}),
            "core_input_digest": self.core_input_digest,
            "final_status": final_status, "stop_reason": self.stop_reason,
            "candidates": [{"id": c["candidate_id"], "status": c.get("status"),
                            "invocations": [invocation_identity(i) for i in c.get("invocations", [])]}
                           for c in candidates],
            "preparation": [invocation_identity(i) for i in preparation],
        }
        data["report_id"] = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
        return data


@dataclass
class RunContext:
    """Lightweight context object carrying common runtime parameters.

    Fill this with fields that are frequently passed through the codebase so
    functions can accept a single ``RunContext`` instead of long parameter lists.
    """

    repo_root: Path
    repo_name: Optional[str] = None
    repository_url: Optional[str] = None
    config_path: Optional[Path] = None
    local_repo: Optional[Path] = None
    plot_graph: bool = False
    add_to_config: bool = False
    language_version: Optional[str] = None
    include_dirs: List[Path] = field(default_factory=list)
    module_files: List[Path] = field(default_factory=list)
    top_module_override: Optional[str] = None
    top_file_override: Optional[Path] = None
    dependency_target: Optional[str] = None
    selected_projection: Optional[Dict[str, Any]] = None
    selection_family: Optional[str] = None
    selection_catalog: Optional[Dict[str, Any]] = None
    selection_recipes: List[Dict[str, Any]] = field(default_factory=list)
    maximize_attempts: int = 6
    dry_run: bool = False
    seed: Optional[str] = None
    max_candidates: int = 3
    run_timeout: Optional[float] = None
    deadline: Optional[float] = None
    stop_reason: str = "none"
    untried_candidates: List[Dict[str, str]] = field(default_factory=list)
    cache: Dict[str, Any] = field(default_factory=dict)

    # Accumulated candidate results from discovery (populated by callers).
    candidates: List[CandidateResult] = field(default_factory=list)

    # Saved discovery report handoff (runtime-only, not serialized).
    report_path: Optional[str] = None
    report_data: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        if self.max_candidates <= 0:
            raise ValueError("max_candidates must be positive")
        if self.run_timeout is not None and (not math.isfinite(self.run_timeout) or self.run_timeout <= 0):
            raise ValueError("run_timeout must be positive and finite")
        if not isinstance(self.repo_root, Path):
            self.repo_root = Path(self.repo_root)
        if self.config_path is not None and not isinstance(self.config_path, Path):
            self.config_path = Path(self.config_path)
        if self.local_repo is not None and not isinstance(self.local_repo, Path):
            self.local_repo = Path(self.local_repo)
        if self.top_file_override is not None and not isinstance(self.top_file_override, Path):
            self.top_file_override = Path(self.top_file_override)
        self.include_dirs = [Path(p) for p in self.include_dirs]
        self.module_files = [Path(p) for p in self.module_files]

    def start_deadline(self) -> None:
        if self.run_timeout is not None and (not math.isfinite(self.run_timeout) or self.run_timeout <= 0):
            raise ValueError("run_timeout must be positive and finite")
        if self.run_timeout is not None and self.deadline is None:
            self.deadline = time.monotonic() + self.run_timeout

    def remaining(self) -> Optional[float]:
        if self.deadline is None:
            return None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.stop_reason = "run_timeout"
        return max(0.0, remaining)

    def command_timeout(self, per_command: float) -> float:
        remaining = self.remaining()
        return per_command if remaining is None else min(per_command, remaining)

    def note_invocation(self, invocation: CandidateInvocationRecord, *, run_budget_limited: Optional[bool] = None) -> bool:
        outcome = invocation.outcome
        if outcome == "timeout":
            if run_budget_limited is None:
                run_budget_limited = self.remaining() == 0
            self.stop_reason = "run_timeout" if run_budget_limited else "command_timeout"
        elif outcome in {"interrupted", "output_limit", "resource_limit"}:
            self.stop_reason = outcome
        return outcome in {"timeout", "interrupted", "output_limit", "unavailable", "resource_limit"}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo_root": str(self.repo_root),
            "repo_name": self.repo_name,
            "repository_url": self.repository_url,
            "config_path": (
                str(self.config_path) if self.config_path is not None else None
            ),
            "local_repo": str(self.local_repo) if self.local_repo is not None else None,
            "plot_graph": self.plot_graph,
            "add_to_config": self.add_to_config,
            "language_version": self.language_version,
            "include_dirs": [str(p) for p in self.include_dirs],
            "module_files": [str(p) for p in self.module_files],
            "top_module_override": self.top_module_override,
            "top_file_override": str(self.top_file_override) if self.top_file_override is not None else None,
            "dependency_target": self.dependency_target,
            "maximize_attempts": self.maximize_attempts,
            "max_candidates": self.max_candidates,
            "run_timeout": self.run_timeout,
            "dry_run": self.dry_run,
            "seed": self.seed,
            "candidates": [c.to_dict() for c in self.candidates],
        }


__all__ = [
    "UnsupportedResultVersion",
    "negotiate_result_version",
    "CandidateInvocationRecord",
    "CandidateResult",
    "DiscoveryReport",
    "RunContext",
    "compute_candidate_id",
    "compute_invocation_id",
]
