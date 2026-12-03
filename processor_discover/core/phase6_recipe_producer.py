"""Source-only VeeR preparation in a disposable, minimally mounted sandbox.

This produces verified artifact evidence for a later candidate decision. It does
not validate RTL, classify risk, or publish a configuration.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from processor_discover.core.patch_workspace import source_tree_digest
from processor_discover.core.preparation_recipes import EvidenceReader, EvidenceRejected
from processor_discover.core.phase6_agent_isolation import (
    AgentArtifactRejected, AgentCommandResult, AgentIsolationUnavailable,
    read_agent_artifact, run_agent_proposal,
)


OUTPUTS = ("common_defines.vh", "defines.h", "pd_defines.vh", "whisper.json",
           "pic_map_auto.h", "pic_ctrl_verilator_unroll.sv", "perl_configs.pl", "link.ld")
EVIDENCE = ("README.md", "tools/Makefile", "configs/veer.config", "tools/JSON.pm",
            "tools/picmap", "tools/unrollforverilator")
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class RecipeProductionReport:
    outcome: str  # success, failure, timeout, output_limit, blocked
    reason: str
    source_digest: str | None
    source_files: dict[str, str]
    artifact_digests: dict[str, str]
    argv: tuple[str, ...]
    workdir: str
    environment: dict[str, str]
    command: AgentCommandResult | None
    stage: Path | None = None

    def to_dict(self) -> dict[str, object]:
        command = self.command
        return {
            "outcome": self.outcome, "reason": self.reason,
            "source_digest": self.source_digest, "source_files": dict(self.source_files),
            "artifact_digests": dict(self.artifact_digests), "argv": list(self.argv),
            "workdir": self.workdir, "environment": dict(self.environment),
            "stage": str(self.stage) if self.stage is not None else None,
            "command": None if command is None else {
                "outcome": command.outcome, "exit_code": command.exit_code,
                "output": command.output.decode("utf-8", errors="replace"),
                "output_bytes_seen": command.output_bytes_seen,
                "elapsed_seconds": command.elapsed_seconds,
                "sandbox_started": command.sandbox_started,
                "outer_argv": list(command.argv),
            },
        }


def _blocked(reason: str, argv: tuple[str, ...] = (), digest: str | None = None,
             files: dict[str, str] | None = None) -> RecipeProductionReport:
    return RecipeProductionReport("blocked", reason, digest, files or {}, {}, argv,
                                  "/source", {}, None)


def _evidenced_veer_argv(payloads: Mapping[str, bytes]) -> tuple[str, ...]:
    """Require three independent repository clues for one literal EH1 default run."""
    readme = payloads["README.md"].decode("utf-8")
    makefile = payloads["tools/Makefile"].decode("utf-8")
    script = payloads["configs/veer.config"].decode("utf-8")
    if not ("$RV_ROOT/configs/veer.config" in readme
            and "-target=name" in readme and "`default`" in readme
            and re.search(r"^VEER_CONFIG\s*=\s*\$\{RV_ROOT\}/configs/veer\.config", makefile, re.M)
            and re.search(r"^target\s*=\s*default\s*$", makefile, re.M)
            and re.search(r'"target=s"\s*=>', script)
            and re.search(r'my \$target\s*=\s*"default"', script)):
        raise ValueError("README, Makefile and script do not prove the default VeeR recipe")
    return ("/usr/bin/perl", "/source/configs/veer.config", "-target=default")


def _selected_source(source_root: Path) -> tuple[dict[str, str], dict[str, bytes]]:
    reader = EvidenceReader(source_root, max_bytes=MAX_SOURCE_BYTES)
    payloads = {name: reader.read(name) for name in EVIDENCE}
    if sum(map(len, payloads.values())) > MAX_SOURCE_BYTES:
        raise ValueError("selected source byte cap exceeded")
    return ({name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}, payloads)


def produce_veer_eh1_recipe(
    proposal: Mapping[str, object], source_root: Path, scratch_root: Path,
    *, runtime_files: Sequence[Path], runtime_dirs: Sequence[Path],
    bwrap_path: str | None = None, timeout_seconds: float = 30,
    output_limit_bytes: int = 1_048_576,
) -> RecipeProductionReport:
    """Run exactly one evidenced recipe with trusted host toolchain mounts.

    ``proposal`` is a repair-proposal/v1 JSON object validated by the caller. The caller must
    supply only toolchain paths from trusted runner policy; proposal content is
    never used to select a mount. ``source_input`` pins the complete source tree.
    """
    stage: Path | None = None
    keep_stage = False
    try:
        action = proposal["action"]
        pins = proposal["input_digests"]
        if not isinstance(action, dict) or action.get("type") != "preparation_recipe" or not isinstance(pins, dict):
            raise ValueError("expected structured preparation_recipe action and input pins")
        source_root = Path(source_root).resolve(strict=True)
        scratch_root = Path(scratch_root).resolve(strict=True)
        if source_root == scratch_root or source_root in scratch_root.parents or scratch_root in source_root.parents:
            raise ValueError("source and scratch roots overlap")
        perl_library_roots = (Path("/usr/lib/perl5"), Path("/usr/share/perl5"))
        for item in runtime_dirs:
            path = Path(item).resolve(strict=True)
            if not any(path.is_relative_to(base) for base in perl_library_roots):
                raise ValueError("runtime directory is not a reviewed Perl library path")
        manifest, payloads = _selected_source(source_root)
        from processor_ci_configuration_contracts import compute_input_digest

        digest = source_tree_digest(manifest)
        if pins.get("source_input") != compute_input_digest(manifest):
            raise ValueError("source_input digest does not match pinned source tree")
        expected = _evidenced_veer_argv(payloads)
        expected_env = {"RV_ROOT": "/source", "BUILD_PATH": "/scratch/generated"}
        if action.get("argv") != list(expected) or action.get("workdir") != "." or action.get("env") != expected_env:
            raise ValueError("proposal argv, workdir or environment differs from repository-backed recipe")
        stage = Path(tempfile.mkdtemp(prefix="discover-veer-stage-", dir=scratch_root))
        source_stage = stage / "source"
        output_stage = stage / "output"
        source_stage.mkdir()
        output_stage.mkdir()
        (output_stage / "generated").mkdir()
        for name, data in payloads.items():
            target = source_stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod((source_root / name).stat().st_mode & 0o777)
        if _selected_source(source_root)[0] != manifest:
            raise ValueError("source changed during staging")
        command = run_agent_proposal(
            expected, source_stage, output_stage, allowed_executable=Path("/usr/bin/perl"),
            runtime_files=runtime_files, runtime_dirs=runtime_dirs,
            trusted_env={**expected_env, "PWD": "/source", "USER": "discover"},
            timeout_seconds=timeout_seconds, output_limit_bytes=output_limit_bytes,
            memory_limit_bytes=2 * 1024 * 1024 * 1024, work_dir="", bwrap_path=bwrap_path,
        )
        if command.outcome != "success" or not command.sandbox_started:
            return RecipeProductionReport(command.outcome, "sandbox command did not complete successfully",
                                          digest, {n: manifest[n] for n in EVIDENCE}, {}, expected,
                                          "/source", expected_env, command)
        artifacts = {}
        try:
            for name in OUTPUTS:
                data = read_agent_artifact(output_stage, f"generated/{name}", max_bytes=MAX_ARTIFACT_BYTES)
                if not data:
                    raise AgentArtifactRejected(f"generated/{name} is empty")
                artifacts[f"generated/{name}"] = hashlib.sha256(data).hexdigest()
        except AgentArtifactRejected as exc:
            return RecipeProductionReport("failure", f"generated artifact rejected: {exc}",
                                          digest, {n: manifest[n] for n in EVIDENCE}, {},
                                          expected, "/source", expected_env, command)
        keep_stage = True
        return RecipeProductionReport("success", "generated regular artifacts verified; HDL not validated",
                                      digest, {n: manifest[n] for n in EVIDENCE}, artifacts,
                                      expected, "/source", expected_env, command, stage)
    except (ValueError, KeyError, UnicodeError, OSError, EvidenceRejected,
            AgentArtifactRejected, AgentIsolationUnavailable) as exc:
        return _blocked(str(exc))
    finally:
        if stage is not None and not keep_stage:
            shutil.rmtree(stage, ignore_errors=True)
