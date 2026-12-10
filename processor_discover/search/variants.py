"""opt-in variant identity and publication primitives.

Wiring contract: call ``parse_variant_request`` before any discovery/tool work;
run each returned choice independently; call ``publish_variant`` only for an
unambiguous validated candidate. Report entries in ``untried`` without running
them. This module never touches the legacy ``<core>.json`` publication path.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit, urlunsplit

from processor_discover.core.api import CandidateResult
from processor_discover.reporting.neutral_output import project_neutral_core


_FIELDS = frozenset({"dependency_target", "top_module", "top_file", "family", "catalog", "preset_id", "selected_values"})


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def normalize_source_identity(source: str) -> str:
    """Normalize repository origin, excluding credentials, query and fragment."""
    if not isinstance(source, str) or not source.strip():
        raise ValueError("repository source is required")
    source = source.strip()
    parsed = urlsplit(source)
    if parsed.scheme and parsed.netloc:
        host = parsed.hostname
        if not host:
            raise ValueError("repository host is required")
        port = f":{parsed.port}" if parsed.port is not None else ""
        path = unquote(parsed.path).rstrip("/")
        if path.endswith(".git"):
            path = path[:-4]
        if not path or any(part in {".", ".."} for part in path.split("/")):
            raise ValueError("invalid repository path")
        return urlunsplit((parsed.scheme.lower(), host.lower() + port, path, "", ""))
    if parsed.scheme or parsed.netloc or "?" in source or "#" in source:
        raise ValueError("unsupported repository source")
    return Path(source).expanduser().resolve().as_posix()


def repository_key(source: str) -> str:
    identity = normalize_source_identity(source)
    label = identity.rstrip("/").split("/")[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40] or "repository"
    return f"{slug}-{sha256(identity.encode('utf-8')).hexdigest()[:16]}"


def variant_id(choice: Mapping[str, Any]) -> str:
    """Logical selection ID; source revision deliberately has no role here."""
    if not isinstance(choice, Mapping):
        raise ValueError("variant choice must be an object")
    if set(choice) - _FIELDS:
        raise ValueError("unknown variant choice field")
    top_file = choice.get("top_file")
    if top_file is not None:
        if (not isinstance(top_file, str) or not top_file or "\\" in top_file
                or any(ord(character) < 32 for character in top_file)):
            raise ValueError("top_file must be a repository-relative path")
        parsed = PurePosixPath(top_file)
        if parsed.is_absolute() or ".." in parsed.parts or str(parsed) == ".":
            raise ValueError("top_file must be a repository-relative path")
        top_file = parsed.as_posix()
    payload = {key: choice.get(key) for key in ("dependency_target", "top_module", "preset_id")}
    payload["top_file"] = top_file
    payload["selected_values"] = choice.get("selected_values") or {}
    # Family identifies the typed selection context. Catalog content is
    # evidence and may evolve without changing this logical selection.
    payload["family"] = choice.get("family")
    return sha256(_canonical(payload)).hexdigest()


@dataclass(frozen=True)
class VariantRequest:
    variants: tuple[dict[str, Any], ...]
    untried: tuple[dict[str, Any], ...]
    duplicate_indices: tuple[int, ...] = ()


def parse_assembled_sweep_request(raw: Mapping[str, Any], *, max_variants: int = 1) -> VariantRequest:
    """Plan authored selections before any discovery work, then use 7A variants."""
    if not isinstance(raw, Mapping) or set(raw) != {"schema_version", "sweep"}:
        raise ValueError("sweep request requires exactly schema_version and sweep")
    if raw["schema_version"] != "1.0":
        raise ValueError("unsupported sweep request schema_version")
    sweep = raw["sweep"]
    fields = {"family", "catalog", "top_module", "top_file", "dependency_target", "selections"}
    if not isinstance(sweep, dict) or set(sweep) - fields or not fields.difference({"top_file", "dependency_target"}) <= set(sweep):
        raise ValueError("sweep requires family, catalog, top_module and selections")
    for key in ("family", "top_module", "top_file", "dependency_target"):
        if key in sweep and (not isinstance(sweep[key], str) or not sweep[key].strip()):
            raise ValueError(f"sweep {key} must be nonempty text")
    if not isinstance(sweep["catalog"], dict):
        raise ValueError("sweep catalog must be an object")
    # The accepted planner validates every entry, including entries beyond
    # the cap, and rejects unsupported/conflicting bindings before tools run.
    from processor_discover.search.parameter_sweeps import plan_parameter_sweep

    plan = plan_parameter_sweep(
        sweep["selections"], family=sweep["family"], catalog=sweep["catalog"],
        original_top=sweep["top_module"], max_attempts=max_variants,
    )
    selectors = {key: sweep[key] for key in ("top_file", "dependency_target") if key in sweep}
    choices = [{**item.variant, **selectors} for item in (*plan.scheduled, *plan.untried)]
    # Validate 7A selectors and identities as well, without imposing a second
    # cap or rejecting planner-deduplicated entries.
    request = parse_variant_request({"schema_version": "1.0", "variants": choices},
                                    max_variants=max_variants)
    return VariantRequest(request.variants, request.untried, plan.duplicate_indices)


def select_variant_candidate(choice: Mapping[str, Any], candidates: list[CandidateResult]) -> CandidateResult:
    """Select one successful result from this variant's independent attempt group.

    The caller supplies only attempts made for this choice. A missing selector
    with multiple successful tops, or a duplicate name at multiple files,
    remains ambiguous and cannot be published as an automatic default.
    """
    successful = [candidate for candidate in candidates
                  if candidate.status == "compilation_success"
                  and (not choice.get("top_module") or candidate.top_module == choice["top_module"])
                  and (not choice.get("top_file") or candidate.top_file == choice["top_file"])]
    identities = {(item.top_module, item.top_file) for item in successful}
    if len(identities) != 1:
        raise ValueError("variant requires one unambiguous validated candidate")
    return min(successful, key=lambda item: item.candidate_id)


def parse_variant_request(raw: Mapping[str, Any], *, max_variants: int = 1) -> VariantRequest:
    """Validate the entire versioned request, including entries beyond the cap.

    Nonempty selected values are checked with the accepted configuration
    contracts resolver. Call this function before cloning or invoking tools.
    """
    if type(max_variants) is not int or max_variants < 1:
        raise ValueError("max_variants must be a positive integer")
    if not isinstance(raw, Mapping) or set(raw) != {"schema_version", "variants"}:
        raise ValueError("request requires exactly schema_version and variants")
    if raw["schema_version"] != "1.0":
        raise ValueError("unsupported variant request schema_version")
    entries = raw["variants"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("variants must be a nonempty ordered array")
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) - _FIELDS:
            raise ValueError(f"variant {index}: unknown field or non-object")
        choice = dict(entry)
        for key in ("dependency_target", "top_module", "top_file", "family", "preset_id"):
            if key in choice and (not isinstance(choice[key], str) or not choice[key].strip()):
                raise ValueError(f"variant {index}: {key} must be nonempty text")
        selections = choice.get("selected_values", {})
        if not isinstance(selections, dict) or any(not isinstance(k, str) or not k for k in selections):
            raise ValueError(f"variant {index}: selected_values must be a named object")
        if any(type(v) not in (str, int, float, bool) for v in selections.values()):
            raise ValueError(f"variant {index}: selected values must be typed scalars")
        _canonical(selections)  # Reject NaN and Infinity before tool use.
        if "catalog" in choice and not isinstance(choice["catalog"], dict):
            raise ValueError(f"variant {index}: catalog must be an object")
        if selections:
            if not choice.get("family") or not choice.get("catalog") or not choice.get("top_module"):
                raise ValueError(f"variant {index}: selected values require family, catalog and top_module")
            try:
                from processor_ci_configuration_contracts import project_selected_values
            except ImportError as exc:
                raise ValueError("neutral_contract_unavailable for selected values") from exc
            project_selected_values(family=choice["family"], catalog=choice["catalog"],
                                    selected_values=selections, original_top=choice["top_module"])
        identity = variant_id(choice)
        if identity in seen:
            raise ValueError(f"variant {index}: duplicate logical variant")
        seen.add(identity)
        parsed.append(choice)
    return VariantRequest(tuple(parsed[:max_variants]), tuple(parsed[max_variants:]))


@dataclass(frozen=True)
class VariantPublication:
    repository_key: str
    variant_id: str
    config_key: str
    path: Path
    sha256: str


def publish_variant(config_path: str | Path, source: str, choice: Mapping[str, Any],
                    flat: dict[str, Any], *, validated: bool, ambiguous: bool = False,
                    source_revision: str | None = None,
                    vhdl: dict[str, Any] | None = None,
                    tool_options: dict[str, Any] | None = None,
                    identity: str | None = None) -> VariantPublication:
    """Atomically publish one validated neutral v1 document at its own path.

    A failed/ambiguous sibling raises before any filesystem mutation. Existing
    successful siblings are never cleaned up by this helper.
    """
    if not validated or ambiguous:
        raise ValueError("variant publication requires one unambiguous validated candidate")
    repo = repository_key(source)
    ident = variant_id(choice)
    if identity is not None:
        if (not isinstance(identity, str) or len(identity) != 64
                or any(character not in "0123456789abcdef" for character in identity)):
            raise ValueError("identity must be a lowercase SHA-256 hex digest")
        ident = identity
    key = f"{repo}-{ident[:16]}"
    document = project_neutral_core(flat, config_key=key,
                                    family=choice.get("family"),
                                    selected_values=choice.get("selected_values"),
                                    vhdl=vhdl, tool_options=tool_options)
    if choice.get("top_module") and document["elaboration"]["top"] != choice["top_module"]:
        raise ValueError("validated top does not match requested variant")
    if source_revision is not None:
        if not isinstance(source_revision, str) or not source_revision.strip():
            raise ValueError("source_revision must be nonempty text")
        document["source_revision"] = source_revision
    # The neutral projector validates its own output; revision is a neutral v1
    # field whose type was validated immediately above.
    payload = json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    destination = Path(config_path) / "variants" / repo / f"{ident}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent, prefix=".variant-",
                                         suffix=".tmp", delete=False) as handle:
            temporary = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return VariantPublication(repo, ident, key, destination, sha256(payload).hexdigest())
