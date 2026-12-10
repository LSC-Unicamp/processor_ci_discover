"""Publish a detached candidate after one matching VeeR EH1 Verilator gate."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import yaml
from processor_ci_configuration_contracts import (
    RepairProposal, load_core, load_repair_proposal, resolve_core_sources,
)

from ..repair_cli import _candidate, _source_bytes
from ..runners.verilator_runner import _run as run_verilator
from processor_discover.reporting.neutral_output import project_neutral_core
from processor_discover.repair.patch_workspace import source_tree_digest
from processor_discover.repair.agent_isolation import read_agent_artifact
from processor_discover.repair.patch_candidate import _MAX_PROPOSAL, _MAX_REPORT, _write_new
from processor_discover.repair.patch_publication_preflight import _parent_invocation, _validate_parent_report
from processor_discover.repair.publication_policy import PublicationDecision, evaluate_publication_policy
from processor_discover.repair.recipe_producer import (
    MAX_ARTIFACT_BYTES,
    MAX_SOURCE_BYTES,
    OUTPUTS,
    RecipeProductionReport,
    _evidenced_veer_argv,
    _selected_source,
    _verify_parent_source_digests,
)
from processor_discover.repair.veer_lint import _git

_TOP = "veer_wrapper"
_FLAGS = ("--no-timing", "-Wno-fatal")
_AUTHORED_INCLUDES = "design/include"
_GENERATED = "generated"
_HEADER = "generated/common_defines.vh"
_GENERATED_INCLUDES = {_HEADER, "generated/pic_map_auto.h"}
_RECIPE_ENV = {"RV_ROOT": "/source", "BUILD_PATH": "/scratch/generated"}
_MAX_ARTIFACT_TOTAL = 4 * 1024 * 1024
_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*")
# Consume comments and strings before recognizing a directive in HDL text.
_INCLUDE_TOKEN = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:[^"\\]|\\[\s\S])*"|(?P<include>`include\b)')
_INCLUDE_ARGUMENT = re.compile(r'[ \t]+"([^"\n]+)"')


@dataclass(frozen=True, slots=True)
class RecipeCandidatePublication:
    """Receipt for a publication or a refusal."""

    reason: str
    path: Path | None = None
    sha256: str | None = None
    policy: PublicationDecision | None = None

    @property
    def published(self) -> bool:
        return self.path is not None


def _read_document(payload: bytes) -> dict:
    def unique_pairs(pairs):
        document = dict(pairs)
        if len(document) != len(pairs):
            raise ValueError("duplicate keys in saved evidence")
        return document

    document = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(document, dict):
        raise ValueError("saved evidence must be a JSON object")
    return document


def _verify_checkout(root: Path, revision: str) -> None:
    if _git(root, "rev-parse", "--show-toplevel") != str(root):
        raise ValueError("source is not the selected Git repository root")
    if (_git(root, "rev-parse", "HEAD") != revision
            or _git(root, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")):
        raise ValueError("source revision changed or checkout is dirty")
    if os.path.lexists(root / _GENERATED):
        raise ValueError("checkout already has a generated input directory")


def _manifest_paths(payload: bytes) -> tuple[list[str], list[str]]:
    if not payload.startswith(b"CAPI=2:\n"):
        raise ValueError("unsupported VeeR manifest")
    manifest = yaml.safe_load(payload.split(b"\n", 1)[1])
    if not isinstance(manifest, dict):
        raise ValueError("unsupported VeeR manifest")
    targets = manifest.get("targets")
    filesets = manifest.get("filesets")
    if not isinstance(targets, dict) or not isinstance(filesets, dict):
        raise ValueError("unsupported VeeR manifest targets or filesets")
    target = targets.get("lint")
    rtl_set = filesets.get("rtl")
    header_set = filesets.get("includes")
    if (not isinstance(target, dict) or target.get("toplevel") != _TOP
            or target.get("filesets") != ["includes", "rtl"]
            or not isinstance(rtl_set, dict) or not isinstance(header_set, dict)):
        raise ValueError("unsupported VeeR lint target")
    rtl = rtl_set.get("files")
    records = header_set.get("files")
    if not isinstance(rtl, list) or not rtl or not isinstance(records, list) or not records:
        raise ValueError("unsupported VeeR lint source list")
    headers = []
    for record in records:
        if not isinstance(record, dict) or len(record) != 1:
            raise ValueError("unsupported VeeR include declaration")
        path, attributes = next(iter(record.items()))
        if (not isinstance(path, str) or Path(path).parent.as_posix() != _AUTHORED_INCLUDES
                or attributes != {"is_include_file": True}):
            raise ValueError("unsupported VeeR include declaration")
        headers.append(path)
    for path in [*rtl, *headers]:
        if (not isinstance(path, str) or len(path) > 256 or not _PATH.fullmatch(path)
                or not path.startswith("design/")):
            raise ValueError("unsafe VeeR lint input path")
    if (any(Path(path).suffix not in {".v", ".sv"} for path in rtl)
            or any(Path(path).suffix not in {".h", ".vh", ".svh"} for path in headers)
            or len(set([*rtl, *headers])) != len(rtl) + len(headers)):
        raise ValueError("unsupported or duplicate VeeR lint inputs")
    return rtl, headers


def _authored_inputs(root: Path, manifest: dict[str, str]) -> tuple[list[str], dict[str, bytes]]:
    closure = {}
    total_bytes = 0

    def pinned_file(relative: str, limit: int) -> bytes:
        nonlocal total_bytes
        if relative not in manifest:
            raise ValueError(f"parent lacks a digest for lint input {relative}")
        data = _source_bytes(root, relative, limit)
        if sha256(data).hexdigest() != manifest[relative]:
            raise ValueError(f"lint source digest changed for {relative}")
        total_bytes += len(data)
        if total_bytes > MAX_SOURCE_BYTES:
            raise ValueError("VeeR lint inputs exceed source byte limit")
        closure[relative] = data
        return data

    rtl, headers = _manifest_paths(pinned_file("veer.core", 1024 * 1024))
    for relative in [*rtl, *headers]:
        pinned_file(relative, MAX_SOURCE_BYTES)
    return rtl, closure


def _verify_production(
    root: Path, produced: RecipeProductionReport, proposal: RepairProposal,
) -> dict[str, bytes]:
    command = produced.command
    if (produced.outcome != "success" or produced.stage is None or command is None
            or command.sandbox_started is not True or command.outcome != "success"
            or type(command.exit_code) is not int or command.exit_code != 0):
        raise ValueError("successful isolated VeeR recipe production is required")
    stage = produced.stage.resolve(strict=True)
    if stage.is_relative_to(root) or root.is_relative_to(stage):
        raise ValueError("producer stage and source checkout overlap")
    selected, source_bytes = _selected_source(root)
    expected = _evidenced_veer_argv(source_bytes)
    action = proposal.action
    if (action["argv"] != list(expected) or action["workdir"] != "." or action["env"] != _RECIPE_ENV
            or produced.argv != expected or produced.workdir != "/source"
            or produced.environment != _RECIPE_ENV
            or command.argv[-(len(expected) + 1):] != ("--", *expected)):
        raise ValueError("proposal and isolated invocation differ from the source-backed recipe")
    if selected != produced.source_files or source_tree_digest(selected) != produced.source_digest:
        raise ValueError("producer source evidence differs from the pinned checkout")
    artifact_paths = {f"generated/{name}" for name in OUTPUTS}
    if set(produced.artifact_digests) != artifact_paths:
        raise ValueError("unsupported generated artifact closure")
    output = produced.stage / "output"
    artifacts = {}
    for relative in sorted(artifact_paths):
        data = read_agent_artifact(output, relative, max_bytes=MAX_ARTIFACT_BYTES)
        if not data or sha256(data).hexdigest() != produced.artifact_digests[relative]:
            raise ValueError(f"generated artifact digest mismatch for {relative}")
        artifacts[relative] = data
    if {path.name for path in (output / _GENERATED).iterdir()} != set(OUTPUTS):
        raise ValueError("unsupported extra entries in generated artifact closure")
    if sum(map(len, artifacts.values())) > _MAX_ARTIFACT_TOTAL:
        raise ValueError("generated artifact closure exceeds byte limit")
    return artifacts


def _lint_inputs(rtl: list[str], authored: dict[str, bytes],
                 artifacts: dict[str, bytes]) -> dict[str, bytes]:
    closure = {**authored, **{path: artifacts[path] for path in _GENERATED_INCLUDES}}
    pending = [*rtl, _HEADER]
    checked = set()
    while pending:
        relative = pending.pop()
        if relative in checked:
            continue
        checked.add(relative)
        text = closure[relative].decode("utf-8")
        if "\0" in text:
            raise ValueError(f"invalid HDL text in {relative}")
        for token in _INCLUDE_TOKEN.finditer(text):
            if token.lastgroup is None:
                continue
            argument = _INCLUDE_ARGUMENT.match(text, token.end())
            if argument is None or not _PATH.fullmatch(argument[1]):
                raise ValueError(f"unsupported include directive in {relative}")
            name = argument[1]
            choices = [path for path in (name, f"{_GENERATED}/{name}", f"{_AUTHORED_INCLUDES}/{name}")
                       if path in closure]
            if len(choices) != 1 or Path(choices[0]).suffix not in {".h", ".vh", ".svh"}:
                raise ValueError(f"unsupported or ambiguous include closure for {name} in {relative}")
            pending.extend(choices)
    return {path: data for path, data in closure.items() if path in checked}


def _matching_gate(parent: dict, proposal: RepairProposal, rtl: list[str]) -> tuple[dict, list[str]]:
    candidate = _candidate(parent, proposal.candidate_id)
    invocation = _parent_invocation(parent, proposal)
    flags = ["verilator", "--lint-only", *_FLAGS, "--top-module", _TOP]
    include = f"-I{_AUTHORED_INCLUDES}"
    if (proposal.gate["stage"] not in {"lint", "verilator_lint"}
            or candidate.get("top_module") != _TOP or candidate.get("parameters")
            or invocation.get("argv") != [*flags, include, *rtl]
            or invocation.get("input_files") != rtl or invocation.get("source_files") != rtl
            or invocation.get("include_dirs") != [_AUTHORED_INCLUDES]
            or invocation.get("cwd") not in (None, candidate.get("repo_root"))
            or type(invocation.get("exit_code")) is not int or invocation["exit_code"] <= 0):
        raise ValueError("parent has no matching source-only VeeR Verilator lint gate")
    # The retry introduces only the generated include directory and leading
    # config header. Tool options, top, and ordered authored inputs stay exact.
    return invocation, [*flags, f"-I{_GENERATED}", include, _HEADER, *rtl]


def publish_recipe_candidate(
    *, report_path: Path, parent_sha256: str, proposal_path: Path, proposal_digest: str,
    source_root: Path, produced: RecipeProductionReport, output_dir: Path,
    timeout_seconds: float = 60,
) -> RecipeCandidatePublication:
    """Verify a trusted saved parent, accepted proposal and host-owned producer result.

    The caller supplies the independently retained exact parent SHA-256 and
    canonical proposal digest. The producer stage remains caller-owned. The
    candidate carries verified generated bytes for materialization into a
    disposable checkout at the recorded revision. Only the matching lint job
    establishes validation.
    """
    decision = None
    try:
        report_path, proposal_path = Path(report_path).absolute(), Path(proposal_path).absolute()
        report_bytes = read_agent_artifact(report_path.parent, report_path.name, max_bytes=_MAX_REPORT)
        if sha256(report_bytes).hexdigest() != parent_sha256:
            raise ValueError("saved parent report digest mismatch")
        proposal_bytes = read_agent_artifact(proposal_path.parent, proposal_path.name, max_bytes=_MAX_PROPOSAL)
        parent = _read_document(report_bytes)
        proposal = load_repair_proposal(_read_document(proposal_bytes))
        if proposal.proposal_digest != proposal_digest:
            raise ValueError("canonical proposal digest mismatch")
        if proposal.action_type != "preparation_recipe":
            raise ValueError("expected a preparation_recipe proposal")
        _validate_parent_report(parent, proposal)
        if (parent.get("producer") != "processor_discover" or parent.get("report_kind") != "discovery"
                or parent.get("source_pin_reusable") is not True or parent.get("source_dirty") is not False
                or parent.get("core_input_digest") is not None or parent.get("successful_candidate") is not None
                or parent.get("generated_lineage") or parent.get("preparation_invocations")):
            raise ValueError("parent lacks a reusable source-only pin without input config or preparation")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 300:
            raise ValueError("invalid lint timeout")

        root = Path(source_root).resolve(strict=True)
        _verify_checkout(root, proposal.source_revision)
        manifest = _verify_parent_source_digests(parent["provenance"]["source_digests"], root)
        rtl, authored = _authored_inputs(root, manifest)
        invocation, argv = _matching_gate(parent, proposal, rtl)
        versions = parent.get("tool_versions")
        version = versions.get("verilator") if isinstance(versions, dict) else None
        if not isinstance(version, str) or not version.startswith("Verilator "):
            raise ValueError("parent lacks a pinned Verilator version")
        artifacts = _verify_production(root, produced, proposal)
        inputs = _lint_inputs(rtl, authored, artifacts)

        output = Path(output_dir).absolute()
        if output.is_symlink():
            raise ValueError("output directory must not be a symlink")
        output = output.resolve(strict=True)
        scratch_root = Path(tempfile.gettempdir()).resolve()
        if (output.is_relative_to(root) or output.is_relative_to(produced.stage.resolve(strict=True))
                or scratch_root.is_relative_to(root)):
            raise ValueError("candidate or scratch directory overlaps source or producer stage")
        filename = f"recipe-candidate-{proposal_digest}.json"
        if os.path.lexists(output / filename):
            raise FileExistsError(filename)

        executable = shutil.which("verilator")
        if executable is None:
            raise ValueError("Verilator is unavailable")
        tool = Path(executable).resolve(strict=True)
        if any(tool.is_relative_to(path) for path in (root, output, produced.stage.resolve(strict=True))):
            raise ValueError("Verilator executable must be a trusted host tool")
        exact_argv = [str(tool), *argv[1:]]
        with tempfile.TemporaryDirectory(prefix="discover-recipe-candidate-", dir=scratch_root) as work:
            scratch = Path(work)
            for relative, data in inputs.items():
                target = scratch / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            config = project_neutral_core({
                "name": parent.get("repo_name"), "folder": parent.get("repo_name"),
                "repository": parent.get("repository_url"), "top_module": _TOP,
                "sim_files": [_HEADER, *rtl], "include_dirs": [_GENERATED, _AUTHORED_INCLUDES],
            }, config_key=f"recipe-{proposal_digest}",
                tool_options={"simulation": {"flags": {"verilator": list(_FLAGS)}}})
            resolved = resolve_core_sources(load_core(config).raw, stage="validation", source_root=scratch)
            if (resolved["rtl_files"] != [_HEADER, *rtl]
                    or resolved["include_dirs"] != [_GENERATED, _AUTHORED_INCLUDES]):
                raise ValueError("neutral config does not reproduce the lint inputs")

            code, actual_version = run_verilator([exact_argv[0], "--version"], work, timeout=5)
            if code != 0 or actual_version.strip() != version:
                raise ValueError("Verilator version differs from the parent gate")
            invocations = []
            code, raw_log = run_verilator(exact_argv, work, timeout=timeout_seconds,
                                          invocations=invocations, source_files=[_HEADER, *rtl])
            if (len(invocations) != 1 or invocations[0].argv != exact_argv
                    or invocations[0].source_files != [_HEADER, *rtl]
                    or invocations[0].include_dirs != [_GENERATED, _AUTHORED_INCLUDES]
                    or invocations[0].exit_code != code):
                raise ValueError("lint lacks exact invocation evidence")
            replay = invocations[0]
            if code != 0 or replay.outcome != "success" or replay.output_truncated:
                raise ValueError(f"matching Verilator lint failed ({replay.outcome}, exit {code})")
            if any(_source_bytes(scratch, path, MAX_SOURCE_BYTES) != data for path, data in inputs.items()):
                raise ValueError("staged lint inputs changed during validation")
            _verify_checkout(root, proposal.source_revision)

        evidence = {
            "matching_parent_deterministic_gate": True, "source_backed_recipe": True,
            "isolated_generation": True, "verified_artifact_digests": True,
        }
        decision = evaluate_publication_policy(
            action_type="preparation_recipe", risk_class="unknown", evidence=evidence,
            validation_level="deterministic", validation_failed=False,
        )
        if (not decision.automatic_publish or decision.requires_review
                or decision.candidate_validation_level != "deterministic"):
            return RecipeCandidatePublication(decision.reason, policy=decision)

        document = {
            "kind": "phase6-recipe-candidate", "schema_version": "1.0.0",
            "risk_class": "unknown", "validation_level": decision.candidate_validation_level,
            "publication_policy": {"reason": decision.reason, "evidence": evidence},
            "references": {
                "parent": {"sha256": parent_sha256, "report_id": proposal.report_id,
                           "candidate_id": proposal.candidate_id},
                "proposal": {"sha256": sha256(proposal_bytes).hexdigest(),
                             "proposal_digest": proposal_digest},
            },
            "source": {"base_revision": proposal.source_revision,
                       "parent_input_digest": proposal.input_digests["source_input"],
                       "parent_source_digests": manifest},
            "production": {
                "action": proposal.action, "argv": produced.argv, "cwd": produced.workdir,
                "environment": produced.environment, "sandbox_argv": produced.command.argv,
                "sandbox_started": True, "outcome": produced.outcome, "exit_code": produced.command.exit_code,
                "source_tree_digest": produced.source_digest, "source_files": produced.source_files,
                "artifact_digests": {path: sha256(data).hexdigest() for path, data in artifacts.items()},
                "artifacts_base64": {path: base64.b64encode(data).decode("ascii")
                                     for path, data in artifacts.items()},
            },
            "validation": {
                "stage": "verilator_lint", "scope": "RTL-only", "top_module": _TOP,
                "unresolved": ["interface", "behavior", "ASIC synthesis and implementation"],
                "parent_invocation_id": invocation["invocation_id"], "parent_argv": invocation["argv"],
                "invocation_id": replay.invocation_id, "argv": exact_argv, "replay_argv": argv,
                "cwd": work, "tool_version": version, "outcome": replay.outcome, "exit_code": code,
                "source_files": replay.source_files, "include_dirs": replay.include_dirs,
                "input_digests": {path: sha256(data).hexdigest() for path, data in inputs.items()},
                "raw_log": raw_log,
            },
            "config": config,
        }
        payload = (json.dumps(document, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
        directory_fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _write_new(directory_fd, filename, payload)
        finally:
            os.close(directory_fd)
        return RecipeCandidatePublication(decision.reason, output / filename,
                                          sha256(payload).hexdigest(), decision)
    except FileExistsError:
        return RecipeCandidatePublication("the recipe candidate already exists", policy=decision)
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        return RecipeCandidatePublication(str(exc), policy=decision)
