"""Host-selected, digest-pinned tools for offline Scala generation.

This is an opt-in execution input. Repository content cannot choose host tools.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlsplit


def validate_generator_tools(value: dict) -> dict:
    if not isinstance(value, dict) or set(value) != {"executables", "java_home", "maven_repository", "sbt_repositories"}:
        raise ValueError("generator tools require executables, java_home, maven_repository, sbt_repositories")
    executables = value["executables"]
    if not isinstance(executables, dict) or not executables or set(executables) - {"sbt", "mill", "make", "firtool", "java"}:
        raise ValueError("unsupported generator executable selection")
    checked = {}
    for name, pin in executables.items():
        if not isinstance(pin, dict) or set(pin) != {"path", "sha256"}:
            raise ValueError(f"{name} requires a path and SHA-256 pin")
        path, digest = pin["path"], pin["sha256"]
        if not isinstance(path, str) or not Path(path).is_absolute() or not isinstance(digest, str) or len(digest) != 64:
            raise ValueError(f"invalid {name} executable pin")
        item = Path(path).resolve(strict=True)
        if not item.is_file() or hashlib.sha256(item.read_bytes()).hexdigest() != digest:
            raise ValueError(f"{name} executable SHA-256 mismatch")
        checked[name] = str(item)
    java_home = Path(value["java_home"]).resolve(strict=True)
    if "java" not in checked or checked["java"] != str(java_home / "bin/java"):
        raise ValueError("pinned Java executable must match java_home")
    repo = value["maven_repository"]
    if not isinstance(repo, str) or urlsplit(repo).scheme != "file":
        raise ValueError("offline Maven repository must be a file URI")
    mirror = Path(urlsplit(repo).path).resolve(strict=True)
    if not mirror.is_dir():
        raise ValueError("offline Maven repository is missing")
    sbt_repo = value["sbt_repositories"]
    if sbt_repo is not None:
        sbt_repo = Path(sbt_repo).resolve(strict=True)
        if not sbt_repo.is_file():
            raise ValueError("SBT repository config is missing")
    return {"executables": checked, "java_home": str(java_home),
            "maven_repository": mirror.as_uri(),
            "sbt_repositories": str(sbt_repo) if sbt_repo else None,
            "pins": {name: pin["sha256"] for name, pin in executables.items()}}
