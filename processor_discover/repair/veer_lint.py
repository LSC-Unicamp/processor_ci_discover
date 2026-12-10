"""Bounded RTL check for a source-backed VeeR EH1 configuration run.

This check consumes a successful isolated producer result. It never publishes
a configuration or attributes simulation behavior to Verilator lint.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..runners.verilator_runner import _run as run_verilator
from processor_discover.repair.recipe_producer import EVIDENCE, OUTPUTS, RecipeProductionReport, _selected_source


@dataclass(frozen=True)
class VeeRLintEvidence:
    outcome: str
    reason: str
    source_revision: str
    source_files: dict[str, str]
    artifact_digests: dict[str, str]
    argv: tuple[str, ...]
    cwd: str
    tool_version: str
    invocation_id: str | None
    raw_log: str
    validation_id: str

    def to_dict(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


def _safe_file(root: Path, relative: str, max_bytes: int) -> bytes:
    if (not isinstance(relative, str) or not relative or relative.startswith("/")
            or "\\" in relative or any(part in ("", ".", "..") for part in relative.split("/"))):
        raise ValueError("unsafe VeeR source path")
    target = root / relative
    if any((root / Path(*Path(relative).parts[:index])).is_symlink()
           for index in range(1, len(Path(relative).parts) + 1)):
        raise ValueError("symlinked VeeR source path")
    if not target.is_file() or not target.resolve().is_relative_to(root):
        raise ValueError("missing VeeR source path")
    with target.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("VeeR source exceeds byte limit")
    return data


def _git(root: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(("git", *args), cwd=root, env=env, capture_output=True,
                          text=True, timeout=5, check=True).stdout.strip()


def validate_veer_eh1_generated(
    source_root: Path, source_revision: str, produced: RecipeProductionReport,
    *, timeout_seconds: float = 60,
) -> VeeRLintEvidence:
    """Replay the repository's ordered lint source set with verified output.

    The caller must hold a successful isolated producer result. The verifier
    checks the clean source revision and all selected bytes again before lint.
    """
    root = Path(source_root).resolve(strict=True)
    if not 0 < timeout_seconds <= 300:
        raise ValueError("invalid lint timeout")
    if (produced.outcome != "success" or produced.stage is None
            or produced.command is None or not produced.command.sandbox_started
            or produced.command.outcome != "success"
            or set(produced.artifact_digests) != {f"generated/{name}" for name in OUTPUTS}):
        raise ValueError("successful verified producer evidence required")
    if _git(root, "rev-parse", "--show-toplevel") != str(root):
        raise ValueError("source is not the selected repository root")
    if _git(root, "rev-parse", "HEAD") != source_revision or _git(root, "status", "--porcelain"):
        raise ValueError("VeeR source revision changed or is dirty")
    selected, _ = _selected_source(root)
    if selected != produced.source_files or set(selected) != set(EVIDENCE):
        raise ValueError("producer source evidence changed")
    stage = produced.stage.resolve(strict=True)
    generated = stage / "output" / "generated"
    for relative, expected in produced.artifact_digests.items():
        if not relative.startswith("generated/"):
            raise ValueError("unexpected generated artifact path")
        data = _safe_file(stage / "output", relative, 4 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("generated artifact changed")
    manifest_bytes = _safe_file(root, "veer.core", 1024 * 1024)
    manifest_text = manifest_bytes.decode("utf-8")
    if not manifest_text.startswith("CAPI=2:\n"):
        raise ValueError("unsupported VeeR manifest")
    manifest = yaml.safe_load(manifest_text.split("\n", 1)[1])
    if (not isinstance(manifest, dict) or manifest.get("targets", {}).get("lint", {}).get("toplevel") != "veer_wrapper"):
        raise ValueError("VeeR lint target unavailable")
    rtl = manifest.get("filesets", {}).get("rtl", {}).get("files")
    if not isinstance(rtl, list) or not rtl or any(not isinstance(item, str) for item in rtl):
        raise ValueError("unsupported VeeR RTL fileset")
    source_digests = {"veer.core": hashlib.sha256(manifest_bytes).hexdigest()}
    for relative in rtl:
        source_digests[relative] = hashlib.sha256(_safe_file(root, relative, 4 * 1024 * 1024)).hexdigest()
    header = generated / "common_defines.vh"
    if "generated/common_defines.vh" not in produced.artifact_digests:
        raise ValueError("generated common definitions missing")
    argv = ("verilator", "--lint-only", "--no-timing", "-Wno-fatal", "--top-module",
            "veer_wrapper", "-I" + str(generated), "-I" + str(root / "design/include"),
            str(header), *(str(root / relative) for relative in rtl))
    version = subprocess.run(("verilator", "--version"), capture_output=True, text=True,
                             timeout=5, check=True).stdout.strip()
    records = []
    code, raw_log = run_verilator(list(argv), str(root), timeout=timeout_seconds,
                                  invocations=records,
                                  source_files=["generated/common_defines.vh", *rtl])
    if len(records) != 1:
        raise ValueError("lint did not record exactly one invocation")
    outcome = "success" if code == 0 and records[0].outcome == "success" else records[0].outcome
    identity = {"source_revision": source_revision, "source_files": source_digests,
                "artifact_digests": produced.artifact_digests,
                "tool_version": version, "outcome": outcome, "exit_code": code}
    validation_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return VeeRLintEvidence(outcome, "RTL lint only; behavior and interface qualification unavailable",
                            source_revision, source_digests, dict(produced.artifact_digests),
                            argv, str(root), version, records[0].invocation_id, raw_log, validation_id)
