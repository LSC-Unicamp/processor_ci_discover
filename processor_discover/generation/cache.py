"""Isolated, digest-verified cache primitives.

Callers must supply the selected job and re-run any current validation gates on
hits. This module never creates invocation records or publishes configurations.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from processor_discover.generation.preparation_isolation import ArtifactRejected, digest_preparation_artifact

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_SOURCE_BYTES = 16 * 1024 * 1024
_MAGIC = b"discover-cache-v1\n"


@dataclass(frozen=True)
class CacheDecision:
    key: str | None
    reason: str

    @property
    def reusable(self) -> bool:
        return self.key is not None


@dataclass(frozen=True)
class CacheHit:
    artifact: bytes
    key: str
    sha256: str

    @property
    def evidence(self) -> dict:
        return {"cache_key": self.key, "artifact_sha256": self.sha256,
                "artifact_bytes": len(self.artifact), "status": "verified_hit"}


def _known(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip()) and value.lower() not in {"unknown", "unavailable", "none", "dirty"}
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, (list, tuple)):
        return all(_known(item) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(isinstance(k, str) and _known(k) and _known(v)
                                   for k, v in value.items())
    return False


def _files(root: Path, files: Sequence[tuple[str, str]]) -> list[list[str]]:
    if not files:
        raise ValueError("file evidence is missing")
    result = []
    seen = set()
    for path, digest in files:
        if not isinstance(path, str) or not path or path in seen or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("missing, duplicate or invalid file digest")
        seen.add(path)
        actual = digest_preparation_artifact(root, path, max_bytes=_MAX_SOURCE_BYTES)
        if actual != digest:
            raise ValueError("file digest contradicts current bytes")
        result.append([path, digest])
    return result


def cache_identity(*, source_root: Path, source_files: Sequence[tuple[str, str]],
                   input_root: Path, input_files: Sequence[tuple[str, str]],
                   argv: Sequence[str], selections: Mapping[str, object],
                   tool_versions: Mapping[str, str], frontend_version: str,
                   container_version: str, environment_policy: Mapping[str, object],
                   repository_revision: str, repository_dirty: bool | None,
                   effective_inputs_status: str, lineage_status: str = "supported",
                   validation_gate_version: str = "unknown") -> CacheDecision:
    """Return a key only for complete, current and internally consistent evidence.

    File tuples preserve order. ``argv`` is the actual selected job argv, not
    a declared recipe. ``selections`` retains JSON scalar types. The caller
    should pass generated lineage files in ``input_files`` when applicable.
    """
    if repository_dirty is not False:
        return CacheDecision(None, "dirty or unknown repository state")
    if effective_inputs_status != "supported" or lineage_status != "supported":
        return CacheDecision(None, "unknown or contradictory effective inputs or lineage")
    if not isinstance(repository_revision, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", repository_revision):
        return CacheDecision(None, "repository revision unavailable")
    if not argv or not all(isinstance(arg, str) and _known(arg) and "\x00" not in arg for arg in argv):
        return CacheDecision(None, "actual argv unavailable")
    if not isinstance(selections, Mapping) or not isinstance(tool_versions, Mapping) or not isinstance(environment_policy, Mapping):
        return CacheDecision(None, "identity evidence unavailable")
    # An explicit empty selection is a known default choice. Tool and policy
    # identities still need concrete evidence before any hit is reusable.
    if not all(_known(x) for x in (dict(tool_versions), frontend_version,
                                   container_version, dict(environment_policy), repository_revision,
                                   validation_gate_version)):
        return CacheDecision(None, "identity evidence unknown")
    if not all(isinstance(name, str) and _known(name) and _known(value)
               for name, value in selections.items()):
        return CacheDecision(None, "selection evidence unknown")
    try:
        sources = _files(source_root, source_files)
        inputs = _files(input_root, input_files) if input_files else []
        payload = {"format": "discover-cache-identity-v1", "source_files": sources,
                   "input_files": inputs, "actual_argv": list(argv),
                   "selections": dict(selections), "tool_versions": dict(tool_versions),
                   "frontend_version": frontend_version, "container_version": container_version,
                   "environment_policy": dict(environment_policy),
                   "repository_revision": repository_revision,
                   "validation_gate_version": validation_gate_version}
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ArtifactRejected, ValueError, TypeError, OSError) as exc:
        return CacheDecision(None, f"unverified identity evidence: {exc}")
    return CacheDecision(hashlib.sha256(encoded).hexdigest(), "verified")


def _root_fd(root: Path) -> int:
    return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


def _entry_name(key: str) -> str:
    if not isinstance(key, str) or not _DIGEST.fullmatch(key):
        raise ValueError("cache key must be a lowercase SHA-256 digest")
    return key + ".entry"


def store_artifact(root: Path, key: str, artifact: bytes, *, max_bytes: int) -> str:
    """Atomically replace one cache entry and return its artifact digest."""
    name = _entry_name(key)
    if type(max_bytes) is not int or max_bytes <= 0 or not isinstance(artifact, bytes) or len(artifact) > max_bytes:
        raise ValueError("invalid or oversized artifact")
    digest = hashlib.sha256(artifact).hexdigest()
    header = json.dumps({"key": key, "sha256": digest, "size": len(artifact)},
                        sort_keys=True, separators=(",", ":")).encode()
    blob = _MAGIC + len(header).to_bytes(4, "big") + header + artifact
    dir_fd = _root_fd(root)
    temp = ".tmp-" + uuid.uuid4().hex
    fd = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=dir_fd)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(blob)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.fsync(dir_fd)
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        os.close(dir_fd)
    return digest


def read_artifact(root: Path, key: str, *, max_bytes: int) -> CacheHit | None:
    """Return verified bytes or None for absent, unsafe or corrupt entries."""
    name = _entry_name(key)
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive int")
    try:
        dir_fd = _root_fd(root)
    except OSError:
        return None
    try:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=dir_fd)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            # The format overhead is bounded independently of the artifact cap.
            blob = stream.read(max_bytes + 4097)
            if stream.read(1) or len(blob) < len(_MAGIC) + 4 or not blob.startswith(_MAGIC):
                return None
    except (OSError, ValueError):
        return None
    finally:
        os.close(dir_fd)
    offset = len(_MAGIC)
    length = int.from_bytes(blob[offset:offset + 4], "big")
    if length <= 0 or length > 4096 or offset + 4 + length > len(blob):
        return None
    try:
        header = json.loads(blob[offset + 4:offset + 4 + length])
    except (ValueError, UnicodeDecodeError):
        return None
    artifact = blob[offset + 4 + length:]
    digest = hashlib.sha256(artifact).hexdigest()
    if (type(header) is not dict or header.get("key") != key or
            header.get("sha256") != digest or header.get("size") != len(artifact) or
            len(artifact) > max_bytes):
        return None
    return CacheHit(artifact, key, digest)
