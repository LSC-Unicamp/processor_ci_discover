from dataclasses import dataclass, field
from hashlib import sha256
import re
from pathlib import Path
from typing import List, Optional, Dict, Any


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

    GHDL ``--workdir=/tmp/ghdl_work_…*`` paths are stripped from *argv*
    before hashing so that transient temp directories do not break
    invocation-id stability across runs.
    """
    import json

    _WORKDIR_RE = re.compile(r"^--workdir=.*?ghdl_work_.+")
    normalized_argv = [a for a in argv if not _WORKDIR_RE.match(a)]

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
        Full argument vector passed to the subprocess.
    input_files : list[str]
        Repo-relative input file paths (source files, include dirs, etc.).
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
        Deterministic SHA-256 of the normalized invocation identity.
    """

    command: str = ""
    argv: List[str] = field(default_factory=list)
    input_files: List[str] = field(default_factory=list)
    raw_log: str = ""
    exit_code: Optional[int] = None
    outcome: str = "skipped"
    reason: str = ""
    invocation_id: str = ""

    def __post_init__(self) -> None:
        if not self.invocation_id:
            self.invocation_id = compute_invocation_id(
                self.command,
                self.argv,
                self.input_files,
                self.raw_log,
                self.exit_code,
                self.outcome,
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "command": self.command,
            "argv": self.argv,
            "input_files": self.input_files,
            "raw_log": self.raw_log,
            "exit_code": self.exit_code,
            "outcome": self.outcome,
            "reason": self.reason,
            "invocation_id": self.invocation_id,
        }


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

    def __post_init__(self) -> None:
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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "top_module": self.top_module,
            "top_file": self.top_file,
            "roles": self.roles,
            "heuristic_rank": self.heuristic_rank,
            "status": self.status,
            "files": self.files,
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
        }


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
        Canonical config schema version (e.g. ``"2.0"``).
    candidates : list[CandidateResult]
        All candidate configs explored during discovery, in order.
    successful_candidate : CandidateResult | None
        The candidate that produced a working config (if any).
    output_json : dict[str, Any] | None
        The final ``config/<repo_name>.json`` payload (same structure
        expected by existing downstream consumers).
    """

    repo_name: str = ""
    repository_url: str = ""
    report_schema_version: str = "1.0"
    schema_version: str = "2.0"
    candidates: List[CandidateResult] = field(default_factory=list)
    successful_candidate: Optional[CandidateResult] = None
    output_json: Optional[Dict[str, Any]] = None
    provenance: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "report_schema_version": self.report_schema_version,
            "repo_name": self.repo_name,
            "repository_url": self.repository_url,
            "schema_version": self.schema_version,
            "candidates": [c.to_dict() for c in self.candidates],
            "successful_candidate": (
                self.successful_candidate.to_dict()
                if self.successful_candidate
                else None
            ),
            "output_json": self.output_json,
            "provenance": self.provenance,
        }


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
    maximize_attempts: int = 6
    dry_run: bool = False
    seed: Optional[str] = None
    max_candidates: int = 3
    cache: Dict[str, Any] = field(default_factory=dict)

    # Accumulated candidate results from discovery (populated by callers).
    candidates: List[CandidateResult] = field(default_factory=list)

    def __post_init__(self) -> None:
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
            "dry_run": self.dry_run,
            "seed": self.seed,
            "candidates": [c.to_dict() for c in self.candidates],
        }


__all__ = [
    "CandidateInvocationRecord",
    "CandidateResult",
    "DiscoveryReport",
    "RunContext",
    "compute_candidate_id",
    "compute_invocation_id",
]
