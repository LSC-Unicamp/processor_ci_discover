"""Bounded, disposable application of a pinned unified source patch.

This is an application primitive, not repair validation or publication. The
caller owns the returned workspace and must remove it when finished.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PatchResult:
    workspace: Path | None
    touched_paths: tuple[str, ...]
    applied_diff: str
    before_sha256: dict[str, str]
    after_sha256: dict[str, str]
    blocked_reason: str | None


class PatchBlocked(ValueError):
    """A patch or source violates the bounded application contract."""


_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def _git_env() -> dict[str, str]:
    """Keep Git's repository and configuration overrides out of subprocesses."""
    return {**{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            "GIT_OPTIONAL_LOCKS": "0"}


def _positive(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PatchBlocked(f"{name} must be a positive integer")
    return value


def _path(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise PatchBlocked("invalid patch path")
    parts = value.split("/")
    if value.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise PatchBlocked("patch path escapes source root")
    if any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise PatchBlocked("unsupported patch path encoding")
    if ".git" in parts:
        raise PatchBlocked("git metadata is out of scope")
    return value


def _diff_paths(diff: str, allowed: set[str], max_changed_files: int) -> tuple[str, ...]:
    if not isinstance(diff, str) or "\x00" in diff:
        raise PatchBlocked("binary or invalid diff")
    lines = diff.splitlines(keepends=True)
    paths: list[str] = []
    old = new = None
    stage = "start"
    hunk = False
    for line in lines:
        content = line.rstrip("\r\n")
        if content.startswith("diff --git "):
            if paths and (stage != "hunks" or not hunk):
                raise PatchBlocked("diff has incomplete file hunk")
            fields = content.split(" ")
            if len(fields) != 4 or not fields[2].startswith("a/") or not fields[3].startswith("b/"):
                raise PatchBlocked("unsupported diff header")
            a, b = _path(fields[2][2:]), _path(fields[3][2:])
            if a != b or a in paths:
                raise PatchBlocked("rename or duplicate patch path")
            paths.append(a)
            if len(paths) > max_changed_files:
                raise PatchBlocked("patch file-count cap exceeded")
            old = new = None
            stage = "metadata"
            hunk = False
        elif stage == "metadata" and content.startswith("index "):
            continue
        elif stage == "metadata" and content in ("new file mode 100644", "deleted file mode 100644"):
            continue
        elif stage == "metadata" and content.startswith("--- "):
            old = content[4:]
            if old != "/dev/null" and old != f"a/{paths[-1]}":
                raise PatchBlocked("diff old path mismatch")
            stage = "new"
        elif stage == "new" and content.startswith("+++ "):
            new = content[4:]
            if new != "/dev/null" and new != f"b/{paths[-1]}":
                raise PatchBlocked("diff new path mismatch")
            if old == new == "/dev/null":
                raise PatchBlocked("diff has no file")
            stage = "hunks"
        elif stage == "hunks" and content.startswith("@@ "):
            hunk = True
        elif stage == "hunks" and hunk and (content.startswith((" ", "+", "-")) or content == "\\ No newline at end of file"):
            continue
        else:
            raise PatchBlocked("unsupported or malformed unified diff")
    if not paths or stage != "hunks" or not hunk:
        raise PatchBlocked("diff has no complete text hunk")
    if not set(paths) <= allowed:
        raise PatchBlocked("patch touches out-of-scope file")
    return tuple(paths)


def _snapshot(root: Path, max_bytes: int, max_files: int) -> tuple[dict[str, str], dict[str, bytes]]:
    hashes: dict[str, str] = {}
    data: dict[str, bytes] = {}
    total = 0
    if (root / ".git").is_symlink():
        raise PatchBlocked("source contains symlink or special file")
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(base) == root and d == ".git"))
        if Path(base) == root and ".git" in files:
            if not (root / ".git").is_file():
                raise PatchBlocked("source contains symlink or special file")
            files.remove(".git")
        for name in dirs + sorted(files):
            entry = Path(base) / name
            _path(entry.relative_to(root).as_posix())
            mode = entry.lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise PatchBlocked("source contains symlink or special file")
        for name in sorted(files):
            entry = Path(base) / name
            rel = entry.relative_to(root).as_posix()
            _path(rel)
            if len(data) >= max_files:
                raise PatchBlocked("source file-count cap exceeded")
            size = entry.stat().st_size
            if size > max_bytes - total:
                raise PatchBlocked("source byte cap exceeded")
            payload = entry.read_bytes()
            total += len(payload)
            if total > max_bytes:
                raise PatchBlocked("source byte cap exceeded")
            data[rel] = payload
            hashes[rel] = hashlib.sha256(payload).hexdigest()
    return hashes, data


def source_tree_digest(manifest: dict[str, str]) -> str:
    """Digest sorted path and SHA-256 pairs, excluding the repository's .git."""
    h = hashlib.sha256()
    for path, digest in sorted(manifest.items()):
        h.update(path.encode("utf-8") + b"\x00" + digest.encode("ascii") + b"\n")
    return h.hexdigest()


def _require_text(payload: bytes) -> None:
    if b"\x00" in payload:
        raise PatchBlocked("binary file change rejected")
    try:
        payload.decode("utf-8")
    except UnicodeError as exc:
        raise PatchBlocked("non-UTF-8 file change rejected") from exc


def apply_pinned_patch(
    source: Path,
    source_pin: str,
    unified_diff: str,
    allowed_paths: set[str],
    scratch_root: Path,
    *,
    max_patch_bytes: int,
    max_source_bytes: int,
    max_source_files: int,
    max_changed_files: int,
) -> PatchResult:
    """Apply a text diff to a new workspace under scratch, or return a block.

    ``source_pin`` is ``sha256:<source_tree_digest>`` or ``git:<full HEAD>``.
    A git pin also requires a clean tracked and untracked working tree.
    """
    before: dict[str, str] = {}
    touched: tuple[str, ...] = ()
    workspace: Path | None = None
    try:
        for name, value in (("max_patch_bytes", max_patch_bytes), ("max_source_bytes", max_source_bytes),
                            ("max_source_files", max_source_files), ("max_changed_files", max_changed_files)):
            _positive(value, name)
        source = Path(source)
        scratch_root = Path(scratch_root)
        if source.is_symlink() or scratch_root.is_symlink() or not source.is_dir() or not scratch_root.is_dir():
            raise PatchBlocked("source or scratch root is invalid")
        source = source.resolve()
        scratch_root = scratch_root.resolve()
        if source == scratch_root or source in scratch_root.parents or scratch_root in source.parents:
            raise PatchBlocked("source and scratch roots overlap")
        if not isinstance(allowed_paths, set) or not allowed_paths:
            raise PatchBlocked("allowed paths must be a nonempty set")
        allowed = {_path(p) for p in allowed_paths}
        if not isinstance(unified_diff, str):
            raise PatchBlocked("diff must be text")
        try:
            diff_bytes = unified_diff.encode("utf-8")
        except UnicodeError as exc:
            raise PatchBlocked("diff is not UTF-8 text") from exc
        if len(diff_bytes) > max_patch_bytes:
            raise PatchBlocked("patch byte cap exceeded")
        touched = _diff_paths(unified_diff, allowed, max_changed_files)
        before, payloads = _snapshot(source, max_source_bytes, max_source_files)
        for path in touched:
            if path in payloads:
                _require_text(payloads[path])
        if not isinstance(source_pin, str):
            raise PatchBlocked("invalid source pin")
        if source_pin.startswith("sha256:") and _HEX64.fullmatch(source_pin[7:]):
            if source_tree_digest(before) != source_pin[7:]:
                raise PatchBlocked("source digest pin mismatch")
        elif source_pin.startswith("git:") and re.fullmatch(r"[0-9a-f]{40}", source_pin[4:]):
            if not (source / ".git").exists():
                raise PatchBlocked("git revision pin requires a repository")
            git_env = _git_env()
            top = subprocess.run(["git", "-C", str(source), "rev-parse", "--show-toplevel"], capture_output=True, timeout=10, env=git_env)
            head = subprocess.run(["git", "-C", str(source), "rev-parse", "HEAD"], capture_output=True, timeout=10, env=git_env)
            status = subprocess.run(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all"], capture_output=True, timeout=10, env=git_env)
            tracked = subprocess.run(["git", "-C", str(source), "ls-files", "-z", "--cached"], capture_output=True, timeout=10, env=git_env)
            if (top.returncode or head.returncode or status.returncode or tracked.returncode
                    or Path(os.fsdecode(top.stdout).strip()).resolve() != source
                    or head.stdout.decode().strip() != source_pin[4:] or status.stdout
                    or {os.fsdecode(p) for p in tracked.stdout.split(b"\x00") if p} != set(before)):
                raise PatchBlocked("git revision pin mismatch or dirty source")
        else:
            raise PatchBlocked("invalid source pin")
        workspace = Path(tempfile.mkdtemp(prefix="discover-patch-", dir=scratch_root))
        for rel, payload in payloads.items():
            target = workspace / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
        # Detect source changes during copying, including concurrent edits.
        if _snapshot(source, max_source_bytes, max_source_files)[0] != before:
            raise PatchBlocked("source changed during copy")
        for args in (["git", "apply", "--check", "--whitespace=nowarn", "-"],
                     ["git", "apply", "--whitespace=nowarn", "-"]):
            proc = subprocess.run(args, input=diff_bytes, cwd=workspace, capture_output=True, timeout=30,
                                  env=_git_env())
            if proc.returncode:
                raise PatchBlocked("git apply failed")
        after, after_payloads = _snapshot(workspace, max_source_bytes, max_source_files)
        for path in touched:
            if path in after_payloads:
                _require_text(after_payloads[path])
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        if changed != set(touched):
            raise PatchBlocked("applied files differ from declared paths")
        return PatchResult(workspace, touched, unified_diff, before, after, None)
    except (PatchBlocked, OSError, subprocess.SubprocessError, UnicodeError) as exc:
        if workspace is not None:
            shutil.rmtree(workspace, ignore_errors=True)
        return PatchResult(None, touched, unified_diff if isinstance(unified_diff, str) else "", before, {}, str(exc))
