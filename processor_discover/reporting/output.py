"""Output helpers for generated processor discovery configs."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from processor_discover.core.api import DiscoveryReport
from processor_discover.reporting.default_provenance import build_provenance_report, property_records_to_dict
from processor_discover.reporting.wrapper_handoff import build_handoff_reference, verify_handoff_reference

_CHUNK_SIZE = 1 << 20  # 1 MiB


def _compute_sha256(path: Path) -> str:
    """Return the lowercase hex SHA-256 digest of *path* using bounded chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def collect_provenance(repo_root: str, source_files: list[str] | None = None) -> dict:
    """Record the source revision, available tool versions, and discover version.

    When *source_files* is provided, also compute SHA-256 byte digests for
    each in-repository path and attach them under the ``source_digests`` key.
    """
    root_path = Path(repo_root).absolute()
    root = root_path.resolve()
    provenance: dict = {
        "repository_revision": None,
        "repository_dirty": None,
        "tool_versions": {},
    }

    # Discover version – try installed-package metadata, fall back to "dev".
    try:
        from importlib.metadata import version as _version

        provenance["discover_version"] = _version("processor_discover")
    except Exception:
        provenance["discover_version"] = "dev"

    try:
        git_root = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=root,
            capture_output=True, text=True, timeout=5,
        )
        if git_root.returncode != 0 or Path(git_root.stdout.strip()).resolve() != root.resolve():
            raise ValueError("The source directory is not a repository root")
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=5,
        )
        if revision.returncode == 0:
            provenance["repository_revision"] = revision.stdout.strip()
            dirty = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=root, capture_output=True, text=True, timeout=5,
            )
            provenance["repository_dirty"] = bool(dirty.stdout.strip()) if dirty.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    for tool in ("verilator", "ghdl"):
        provenance["tool_versions"][tool] = "unavailable"
        if not shutil.which(tool):
            continue
        try:
            result = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
                if not lines:
                    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
                if lines:
                    provenance["tool_versions"][tool] = lines[0]
        except (OSError, subprocess.TimeoutExpired):
            pass

    source_digests: dict[str, str] = {}
    for raw_path in source_files or []:
        if not raw_path:
            continue
        try:
            path = Path(raw_path)
            if path.is_absolute():
                try:
                    relative = path.relative_to(root_path)
                except ValueError:
                    relative = path.relative_to(root)
            else:
                relative = path
        except (TypeError, ValueError):
            # Never expose paths outside the checkout in the report.
            continue
        if not relative.parts or ".." in relative.parts:
            continue
        key = relative.as_posix()
        if key in source_digests:
            continue
        try:
            target = (root / relative).resolve()
            # Check every component, including symlinked parent directories.
            if target.is_relative_to(root) and target.is_file():
                source_digests[key] = _compute_sha256(target)
            else:
                source_digests[key] = "unavailable"
        except (OSError, RuntimeError):
            source_digests[key] = "unavailable"
    provenance["source_digests"] = dict(sorted(source_digests.items()))

    return provenance


def create_output_json(
    repo_name,
    url,
    filtered_files,
    include_dirs,
    top_module,
    language_version,
    is_simulable=False,
):
    """
    Creates the output JSON structure for the processor configuration.
    Schema version 2.0 – uses ``sim_files`` for the candidate file list.
    """
    return {
        "schema_version": "2.0",
        "name": repo_name,
        "folder": repo_name,
        "sim_files": filtered_files,
        "include_dirs": list(include_dirs),
        "repository": url,
        "top_module": top_module,
        "extra_flags": [],
        "language_version": language_version,
        "march": "rv32i",
        "two_memory": False,
        "is_simulable": is_simulable,
    }


def build_discovery_report(
    repo_name: str,
    repository_url: str,
    candidates: list,
    successful_candidate=None,
    output_json: dict | None = None,
    repo_root: str | None = None,
    preparation_invocations: list["CandidateInvocationRecord"] | None = None,
    core_input_path: str | None = None,
    provenance_records: list[dict] | None = None,
) -> DiscoveryReport:
    """Build a ``DiscoveryReport`` from the collected candidate results.

    Parameters
    ----------
    repo_name : str
        Processor repository name.
    repository_url : str
        The original Git URL.
    candidates : list[CandidateResult]
        All candidates explored during discovery.
    successful_candidate : CandidateResult or None
        The candidate that produced a working config.
    output_json : dict or None
        The final JSON that was written to disk.
    repo_root : str or None
        Absolute path of the repository root.  Used to populate
        provenance information; individual ``CandidateResult`` objects must
        carry their own ``repo_root`` for ``candidate_id`` normalisation.
    preparation_invocations : list[CandidateInvocationRecord] or None
        Ordered preparation commands run before candidate selection.
    core_input_path : str or None
        Optional path to a core input file for digest computation.
    provenance_records : list[dict] or None
        Optional pre-built provenance records (from
        ``property_records_to_dict(build_provenance_report(...))``).
        When omitted and ``output_json`` is present the adapter builds
        them automatically; when ``output_json`` is absent the field is
        left ``None`` so that failed/no-config reports do not fabricate
        effective-config facts.
    """
    provenance: dict
    if repo_root:
        # Gather paths in candidate order: each CandidateResult.files,
        # then each invocation's source_files in invocation order.
        source_files: list[str] = []
        for candidate in candidates:
            for f in candidate.files:
                source_files.append(f)
            for invocation in candidate.invocations:
                for f in invocation.source_files:
                    source_files.append(f)
        # Include preparation source_files after candidate sources.
        for inv in preparation_invocations or []:
            for f in inv.source_files:
                source_files.append(f)
        provenance = collect_provenance(repo_root, source_files=source_files)
        # Preparation tools may execute repository code even for --version.
        # Record an explicit unavailable version unless an already captured
        # bounded version invocation supplies one; never probe them on host.
        preparation_tools = {"bender", "fusesoc", "bsc", "sbt", "mill"}
        records = list(preparation_invocations or []) + [
            inv for candidate in candidates for inv in candidate.invocations
        ]
        for inv in records:
            tool = inv.command.split(" ", 1)[0]
            if tool not in preparation_tools:
                continue
            provenance["tool_versions"].setdefault(tool, "unavailable")
            if inv.argv == [tool, "--version"] and inv.outcome == "success":
                version_line = next((line.strip() for line in inv.raw_log.splitlines() if line.strip()), "")
                if version_line:
                    provenance["tool_versions"][tool] = version_line
    else:
        provenance = {}

    report = DiscoveryReport(
        repo_name=repo_name,
        repository_url=repository_url,
        candidates=candidates,
        successful_candidate=successful_candidate,
        output_json=output_json,
        provenance=provenance,
        preparation_invocations=list(preparation_invocations or []),
        repo_root=str(Path(repo_root).resolve()) if repo_root else None,
    )

    # Wire additive provenance records: build from output_json flat config
    # when no explicit records were supplied by the caller.  When
    # output_json is absent (failed / no-config report) leave the field
    # None so that no effective-config facts are fabricated.
    usable_output = bool(
        output_json is not None
        and successful_candidate is not None
        and output_json.get("is_simulable", True)
    )
    if provenance_records is None and usable_output:
        config_values = dict(output_json)
        default_labels = output_json.get("discovery", {}).get("defaults", {})
        for property_name in ("march", "two_memory"):
            if default_labels.get(property_name) == "default":
                config_values.pop(property_name, None)
        raw = build_provenance_report(
            config=config_values,
        )
        report.provenance_records = property_records_to_dict(raw)
    else:
        report.provenance_records = provenance_records
    if core_input_path and repo_root:
        root = Path(repo_root).resolve()
        core_path = Path(core_input_path)
        target = (root / core_path).resolve() if not core_path.is_absolute() else core_path.resolve()
        if target.is_relative_to(root) and target.is_file():
            report.core_input_digest = _compute_sha256(target)
        else:
            report.core_input_digest = "unavailable"
    elif core_input_path:
        report.core_input_digest = "unavailable"
    return report


def save_discovery_report(
    report: DiscoveryReport,
    output_dir: str,
    repo_name: str,
) -> str:
    """Write the full ``DiscoveryReport`` to ``<output_dir>/report.json``.

    Validates the report dict against the canonical JSON schema before writing.
    Raises ``ValueError`` if validation fails.

    Returns the path to the written report file.
    """
    try:
        import jsonschema
    except ImportError:
        jsonschema = None  # optional – only needed for validation

    data = report.to_dict()
    if report.successful_candidate is not None and report.canonical_config_path is not None:
        canonical_path = Path(report.canonical_config_path)
        if canonical_path.is_symlink() or not canonical_path.is_file():
            raise ValueError("Could not save discovery report: canonical config file is unavailable")
        data["canonical_config_artifact"] = {
            "path": str(canonical_path),
            "sha256": _compute_sha256(canonical_path),
        }
    # The report identity is computed before this additive reference is attached.
    handoff = build_handoff_reference(data).to_dict()
    if not verify_handoff_reference(handoff):
        raise ValueError("Could not save discovery report: invalid handoff digest")
    handoff_name = f"handoff-{handoff['digest']}.json"
    data["wrapper_handoff"] = {"path": handoff_name, "digest": handoff["digest"]}

    if jsonschema is not None:
        schema_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "schemas",
            "report-schema-v1.json",
        )
        try:
            with open(schema_path, encoding="utf-8") as fh:
                schema = json.load(fh)
            jsonschema.validate(data, schema)
        except Exception as exc:
            raise ValueError(f"Could not save discovery report: {exc}") from exc

    os.makedirs(output_dir, exist_ok=True)
    report_path = os.path.join(output_dir, "report.json")

    def publish(path: str, value: dict) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".discover-", suffix=".json", dir=output_dir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(value, fh, indent=4, default=str)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    handoff_path = os.path.join(output_dir, handoff_name)
    if os.path.islink(handoff_path):
        raise ValueError("Could not save discovery report: handoff path is a symlink")
    if os.path.exists(handoff_path):
        with open(handoff_path, encoding="utf-8") as fh:
            existing = json.load(fh)
        if existing != handoff or not verify_handoff_reference(existing):
            raise ValueError("Could not save discovery report: existing handoff differs")
    else:
        publish(handoff_path, handoff)
    publish(report_path, data)
    return report_path


__all__ = [
    "create_output_json",
    "build_discovery_report",
    "save_discovery_report",
]
