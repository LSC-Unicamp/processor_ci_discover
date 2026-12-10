"""Validate one pinned VeeR MCP recipe in a disposable prepared source tree.

Only the exact source-evidenced VeeR profile accepted by the recipe producer is
executable here. The agent never supplies host mounts, a shell, or output paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from processor_ci_configuration_contracts import (
    RepairProposal, load_core, make_repair_result, resolve_core_sources,
)

from ..repair_cli import _source_bytes
from ..runners.verilator_runner import _run as run_verilator
from processor_discover.reporting.neutral_output import project_neutral_core
from processor_discover.repair.agent_isolation import read_agent_artifact
from processor_discover.repair.recipe_candidate import _lint_inputs, _manifest_paths, _verify_checkout
from processor_discover.repair.recipe_producer import (
    MAX_ARTIFACT_BYTES, MAX_SOURCE_BYTES, OUTPUTS, produce_veer_eh1_recipe,
)

_HOST_EXECUTABLES = (Path("/usr/bin/perl"), Path("/bin/sh"),
                     Path("/usr/bin/mkdir"), Path("/usr/bin/date"))
_PERL_DIRS = (Path("/usr/lib/perl5"), Path("/usr/share/perl5"))
_ALLOWED_LIB_ROOTS = (Path("/lib"), Path("/lib64"), Path("/usr/lib"),
                      Path("/usr/lib64"))


def _host_runtime() -> tuple[list[Path], list[Path]]:
    """Select bounded host-owned Perl dependencies; never read proposal paths."""
    files = {Path("/bin/sh"), Path("/usr/bin/mkdir"), Path("/usr/bin/date")}
    # The ELF interpreter path is embedded in the executable. On this host
    # ldd resolves it to /usr/lib64, but the kernel still opens /lib64.
    interpreter = Path("/lib64/ld-linux-x86-64.so.2")
    if interpreter.is_file():
        files.add(interpreter)
    for executable in _HOST_EXECUTABLES:
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"reviewed runtime unavailable: {executable}")
        result = subprocess.run(("ldd", str(executable)), capture_output=True,
                                text=True, timeout=5, check=True)
        if len(result.stdout) > 16384:
            raise ValueError("reviewed runtime dependency list exceeds bound")
        for line in result.stdout.splitlines():
            token = line.split(" (", 1)[0].split("=>")[-1].strip()
            if not token.startswith("/"):
                continue
            dependency = Path(token)
            resolved = dependency.resolve(strict=True)
            if not resolved.is_file() or not any(
                dependency.is_relative_to(root) or resolved.is_relative_to(root)
                for root in _ALLOWED_LIB_ROOTS
            ):
                raise ValueError("reviewed runtime dependency escapes library roots")
            files.add(dependency)
    directories = [path for path in _PERL_DIRS if path.is_dir()]
    if not directories:
        raise ValueError("reviewed Perl library directories unavailable")
    return sorted(files), directories


def _canonical(payload: object) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def run_veer_mcp_recipe(
    *, parent: dict, proposal: RepairProposal, source_root: Path,
    scratch_root: Path, state_dir: Path, timeout_seconds: float = 60,
) -> dict[str, object]:
    """Produce, lint and save a neutral config with its exact prepared bytes.

    The caller has already validated the failed report, submitted proposal and
    clean Git pin. This function rechecks the checkout and selected source bytes.
    It does not publish a production core or claim behavioral qualification.
    """
    if proposal.action_type != "preparation_recipe" or parent.get("repo_name") != "Cores-VeeR-EH1":
        raise ValueError("unsupported preparation recipe profile")
    if proposal.gate.get("stage") != "lint":
        raise ValueError("unsupported VeeR repair gate")
    if not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 300:
        raise ValueError("invalid VeeR lint timeout")
    root = Path(source_root).resolve(strict=True)
    scratch = Path(scratch_root).resolve(strict=True)
    state = Path(state_dir).resolve(strict=True)
    if (scratch == root or scratch.is_relative_to(root) or root.is_relative_to(scratch)
            or state == root or state.is_relative_to(root)
            or scratch == state or scratch.is_relative_to(state) or state.is_relative_to(scratch)):
        raise ValueError("repair roots overlap")
    _verify_checkout(root, proposal.source_revision)
    if parent.get("source_revision") != proposal.source_revision:
        raise ValueError("parent revision differs from proposal")
    digests = parent.get("provenance", {}).get("source_digests")
    if not isinstance(digests, dict) or not digests:
        raise ValueError("parent source digests unavailable")
    final = state / (proposal.proposal_digest + "-recipe")
    if os.path.lexists(final):
        raise FileExistsError("VeeR recipe result already exists")

    runtime_files, runtime_dirs = _host_runtime()
    produced = produce_veer_eh1_recipe(
        proposal.raw, root, scratch, runtime_files=runtime_files,
        runtime_dirs=runtime_dirs, parent_source_digests=digests,
    )
    if produced.outcome != "success" or produced.stage is None:
        raise ValueError(f"trusted recipe did not produce verified artifacts: {produced.reason}")
    temporary = Path(tempfile.mkdtemp(prefix="veer-recipe-result-", dir=state))
    try:
        manifest = _source_bytes(root, "veer.core", 1024 * 1024)
        rtl, headers = _manifest_paths(manifest)
        authored = {}
        total = 0
        for relative in [*rtl, *headers]:
            data = _source_bytes(root, relative, MAX_SOURCE_BYTES)
            total += len(data)
            if total > MAX_SOURCE_BYTES:
                raise ValueError("authored VeeR source closure exceeds bound")
            authored[relative] = data
        artifacts = {}
        for name in OUTPUTS:
            relative = f"generated/{name}"
            data = read_agent_artifact(produced.stage / "output", relative,
                                       max_bytes=MAX_ARTIFACT_BYTES)
            if hashlib.sha256(data).hexdigest() != produced.artifact_digests.get(relative):
                raise ValueError("generated artifact digest changed")
            artifacts[relative] = data
        if {path.name for path in (produced.stage / "output/generated").iterdir()} != set(OUTPUTS):
            raise ValueError("generated artifact closure changed")
        closure = _lint_inputs(rtl, authored, artifacts)
        prepared = temporary / "prepared"
        for relative, data in closure.items():
            target = prepared / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        config = project_neutral_core({
            "name": parent["repo_name"], "folder": parent["repo_name"],
            "repository": parent.get("repository_url"),
            "top_module": "veer_wrapper",
            "sim_files": ["generated/common_defines.vh", *rtl],
            "include_dirs": ["generated", "design/include"],
        }, config_key=f"mcp-veer-{proposal.proposal_digest[:16]}",
            family="VeeR-EH1",
            selected_values={"iccm_enable": "-set" in produced.argv},
            tool_options={"simulation": {"flags": {"verilator": ["--no-timing", "-Wno-fatal"]}}})
        resolved = resolve_core_sources(load_core(config).raw, stage="validation",
                                        source_root=prepared)
        if (resolved["rtl_files"] != ["generated/common_defines.vh", *rtl]
                or resolved["include_dirs"] != ["generated", "design/include"]):
            raise ValueError("neutral config does not resolve to the validated source plan")
        version = subprocess.run(("verilator", "--version"), capture_output=True,
                                 text=True, timeout=5, check=True).stdout.strip()
        if version != parent.get("tool_versions", {}).get("verilator"):
            raise ValueError("Verilator version differs from parent report")
        argv = ["verilator", "--lint-only", "--no-timing", "-Wno-fatal",
                "--top-module", "veer_wrapper", "-Igenerated", "-Idesign/include",
                *resolved["rtl_files"]]
        invocations = []
        code, log = run_verilator(argv, str(prepared), timeout=timeout_seconds,
                                  invocations=invocations, source_files=resolved["rtl_files"])
        if (len(invocations) != 1 or code != 0 or invocations[0].outcome != "success"
                or invocations[0].output_truncated
                or invocations[0].source_files != resolved["rtl_files"]
                or invocations[0].include_dirs != resolved["include_dirs"]):
            raise ValueError("prepared neutral config failed exact Verilator lint")
        _verify_checkout(root, proposal.source_revision)
        for relative, data in closure.items():
            if _source_bytes(prepared, relative, MAX_SOURCE_BYTES) != data:
                raise ValueError("prepared lint input changed")

        config_bytes = json.dumps(config, sort_keys=True, indent=2,
                                  allow_nan=False).encode("utf-8") + b"\n"
        (temporary / "config.json").write_bytes(config_bytes)
        identity = {
            "parent_report_id": proposal.report_id,
            "parent_candidate_id": proposal.candidate_id,
            "proposal_digest": proposal.proposal_digest,
            "source_revision": proposal.source_revision,
            "config_input_digest": proposal.input_digests.get("config"),
            "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
            "prepared_source_digests": {p: hashlib.sha256(b).hexdigest()
                                        for p, b in closure.items()},
            "artifact_digests": produced.artifact_digests,
            "invocation_id": invocations[0].invocation_id,
        }
        report_id = hashlib.sha256(_canonical(identity)).hexdigest()
        repair_result = make_repair_result(
            proposal, outcome="validated", risk_class="unknown",
            validation_level="deterministic", new_report_id=report_id,
            new_candidate_id=hashlib.sha256(_canonical(config)).hexdigest(),
        )
        record = {
            "kind": "phase6-veer-recipe-validation", "schema_version": "1.0.0",
            "report_id": report_id, "stable_identity": identity,
            "repair_result": repair_result.raw,
            "production": {"argv": list(produced.argv), "environment": produced.environment,
                           "sandbox_started": produced.command.sandbox_started,
                           "artifact_digests": produced.artifact_digests},
            "validation": {"top_module": "veer_wrapper", "stage": "RTL lint",
                           "outcome": "success", "exit_code": code,
                           "argv": argv, "source_files": resolved["rtl_files"],
                           "include_dirs": resolved["include_dirs"],
                           "tool_version": version,
                           "invocation_id": invocations[0].invocation_id,
                           "log_sha256": hashlib.sha256(log.encode()).hexdigest(),
                           "log_excerpt": log[-4096:]},
            "limits": ["behavior not qualified", "interface not qualified",
                       "separate prepared source tree; no production publication"],
        }
        (temporary / "result.json").write_bytes(
            json.dumps(record, sort_keys=True, indent=2, allow_nan=False).encode() + b"\n")
        os.rename(temporary, final)
        return {"status": "validated", "proposal_digest": proposal.proposal_digest,
                "report_id": report_id, "result_path": str(final / "result.json"),
                "config_path": str(final / "config.json"),
                "prepared_root": str(final / "prepared")}
    finally:
        if produced.stage is not None:
            shutil.rmtree(produced.stage, ignore_errors=True)
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def read_veer_mcp_result(state_dir: Path, proposal: RepairProposal) -> dict[str, object] | None:
    """Read a saved recipe result only after checking its pinned private files."""
    from ..repair_cli import _read_private_json, MAX_REPORT

    final = Path(state_dir) / (proposal.proposal_digest + "-recipe")
    if not final.is_dir() or final.is_symlink():
        return None
    report = _read_private_json(final / "result.json", MAX_REPORT)
    identity = report.get("stable_identity")
    result = report.get("repair_result")
    if (report.get("kind") != "phase6-veer-recipe-validation"
            or report.get("schema_version") != "1.0.0"
            or not isinstance(identity, dict) or not isinstance(result, dict)
            or hashlib.sha256(_canonical(identity)).hexdigest() != report.get("report_id")
            or identity.get("parent_report_id") != proposal.report_id
            or identity.get("parent_candidate_id") != proposal.candidate_id
            or identity.get("proposal_digest") != proposal.proposal_digest
            or identity.get("source_revision") != proposal.source_revision
            or result.get("proposal_digest") != proposal.proposal_digest
            or result.get("new_report_id") != report.get("report_id")
            or result.get("outcome") != "validated"):
        raise ValueError("saved VeeR recipe result differs from proposal")
    config = _read_private_json(final / "config.json", MAX_REPORT)
    config_bytes = (final / "config.json").read_bytes()
    if hashlib.sha256(config_bytes).hexdigest() != identity.get("config_sha256"):
        raise ValueError("saved VeeR neutral config changed")
    prepared = final / "prepared"
    if prepared.is_symlink() or not prepared.is_dir():
        raise ValueError("saved VeeR prepared root changed")
    for relative, expected in identity.get("prepared_source_digests", {}).items():
        data = _source_bytes(prepared, relative, MAX_SOURCE_BYTES)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("saved VeeR prepared input changed")
    resolved = resolve_core_sources(load_core(config).raw, stage="validation",
                                    source_root=prepared)
    if (resolved["rtl_files"] != report.get("validation", {}).get("source_files")
            or resolved["include_dirs"] != report.get("validation", {}).get("include_dirs")):
        raise ValueError("saved VeeR config source plan changed")
    return {"status": "validated", "proposal_digest": proposal.proposal_digest,
            "report_id": report["report_id"], "result_path": str(final / "result.json"),
            "config_path": str(final / "config.json"),
            "prepared_root": str(prepared)}
