"""Pure parser for the frozen Phase 8F ``search`` request shape.

This module validates and parses the opt-in ``search`` request that is used
later by ``--variant-request``.  It performs **no** tool call, **no**
repository access, and **no** publication.

Top-level contract
------------------
``{"schema_version": "1.0", "search": {...}}``

Required ``search`` fields
--------------------------
* ``family`` – nonempty string
* ``catalog`` – object containing a ``parameters`` array
* ``top_module`` – nonempty string
* ``parameter_names`` – nonempty ordered array of distinct nonempty strings

Optional ``search`` fields
--------------------------
* ``top_file`` – safe repository-relative POSIX path
* ``dependency_target`` – nonempty string
* ``seed`` – one of two documented shapes (see below)

Seed shapes
-----------
* ``{"kind": "explicit", "selected_values": {...}}`` – empty ``selected_values``
  is allowed and distinct from absent.
* ``{"kind": "reviewed_preset", "preset_id": "...", "selected_values": {...},
  "evidence_ref": "..."}`` – all three sub-fields required.

Validation rules
----------------
* Unknown fields at any level are rejected.
* Each ``selected_values`` entry value must be ``bool``, ``int`` or ``str``;
  ``float``, ``None`` (null) and ``NaN`` are rejected.
* Duplicate names in ``parameter_names`` are rejected.
* Every name in ``parameter_names`` must appear in ``catalog.parameters``.
* ``top_file`` must be a POSIX-safe repository-relative path (no ``..``, no
  leading ``/``, no backslashes, no control characters).
* A ``reviewed_preset`` seed requires a nonempty ``evidence_ref``.

Return value
------------
A frozen detached dataclass carrying the parsed request, ordered parameter
names, optional selectors, the exact seed variant, and a stable
SHA-256 ``request_id`` derived from canonical JSON of the parsed request.
"""

from __future__ import annotations

import hashlib
import json
import math
import copy
from dataclasses import dataclass
from typing import Any, Mapping


# ---------------------------------------------------------------------------
# Internal constants
# ---------------------------------------------------------------------------

_ALLOWED_TOP_FIELDS: frozenset[str] = frozenset({
    "schema_version", "search",
})

_ALLOWED_SEARCH_FIELDS: frozenset[str] = frozenset({
    "family", "catalog", "top_module", "parameter_names",
    "top_file", "dependency_target", "seed",
})

_ALLOWED_EXPLICIT_SEED_FIELDS: frozenset[str] = frozenset({
    "kind", "selected_values",
})

_ALLOWED_PRESET_SEED_FIELDS: frozenset[str] = frozenset({
    "kind", "preset_id", "selected_values", "evidence_ref",
})

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _reject_unknown_fields(name: str, keys: set[str], allowed: frozenset[str]) -> None:
    """Raise ``ValueError`` when *keys* contains anything outside *allowed*."""
    unknown = keys - allowed
    if unknown:
        raise ValueError(f"unknown field(s) in {name}: {', '.join(sorted(unknown))}")


def _nonempty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value.strip()


def _safe_posix_path(value: object, field: str) -> str:
    """Return a canonicalised repository-relative POSIX path."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a nonempty string")
    # Reject backslashes and control characters early.
    if "\\" in value or any(ord(c) < 32 for c in value):
        raise ValueError(f"{field} must be a POSIX path without backslashes or control characters")
    # Must not be absolute and must not escape the repository root.
    if value.startswith("/"):
        raise ValueError(f"{field} must be a repository-relative path")
    parts = value.replace("\\", "/").split("/")
    if ".." in parts or parts == ["."]:
        raise ValueError(f"{field} must be a repository-relative path")
    # Normalise: collapse repeated slashes, trailing slash, and leading dot.
    normalised = "/".join(p for p in parts if p and p != ".")
    return normalised if normalised else value


def _catalog_parameter_names(catalog: Mapping[str, Any]) -> frozenset[str]:
    """Return the set of parameter names declared in the catalog."""
    params = catalog.get("parameters")
    if params is None:
        return frozenset()
    if not isinstance(params, list):
        raise ValueError("catalog.parameters must be an array")
    names: list[str] = []
    for idx, entry in enumerate(params):
        if not isinstance(entry, Mapping):
            raise ValueError(f"catalog.parameters[{idx}] must be an object")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"catalog.parameters[{idx}].name must be a nonempty string")
        names.append(name)
    return frozenset(names)


def _validate_selected_values(
    values: Mapping[str, Any],
    context: str,
) -> dict[str, object]:
    """Validate a selected_values mapping.

    Values must be bool, int or str.  Float, None and NaN are rejected.
    Returns a copy so callers cannot mutate the original.
    """
    result: dict[str, object] = {}
    for name, value in values.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"{context} must have string keys")
        # Reject float (including NaN / Inf) and None.
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value):
                raise ValueError(f"{context}.{name} must not be NaN or Infinity")
            raise ValueError(f"{context}.{name} must be bool, int or str (not float)")
        if value is None:
            raise ValueError(f"{context}.{name} must not be null")
        if type(value) not in (bool, int, str):
            raise ValueError(f"{context}.{name} must be bool, int or str")
        result[name] = value
    return result


# ---------------------------------------------------------------------------
# Seed dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExplicitSeed:
    """A caller-supplied explicit typed seed."""
    selected_values: dict[str, object]


@dataclass(frozen=True)
class ReviewedPresetSeed:
    """A reviewed-preset seed with evidence reference."""
    preset_id: str
    selected_values: dict[str, object]
    evidence_ref: str


@dataclass(frozen=True)
class SearchRequest:
    """A validated, detached search request.

    Attributes
    ----------
    family : str
        The processor family.
    catalog : dict[str, Any]
        The full catalog object.
    top_module : str
        The target top module name.
    parameter_names : tuple[str, ...]
        Ordered, distinct, nonempty parameter names.
    top_file : str | None
        Safe repository-relative POSIX path, or ``None``.
    dependency_target : str | None
        Nonempty string, or ``None``.
    seed : ExplicitSeed | ReviewedPresetSeed | None
        The parsed seed variant, or ``None`` when absent.
    request_id : str
        Stable SHA-256 hex digest of canonical JSON of the parsed request.
    """
    family: str
    catalog: dict[str, Any]
    top_module: str
    parameter_names: tuple[str, ...]
    top_file: str | None = None
    dependency_target: str | None = None
    seed: ExplicitSeed | ReviewedPresetSeed | None = None
    request_id: str = ""

    def __post_init__(self) -> None:
        # Compute request_id from canonical JSON of the parsed request.
        payload = {
            "family": self.family,
            "catalog": self.catalog,
            "top_module": self.top_module,
            "parameter_names": list(self.parameter_names),
            **({"top_file": self.top_file} if self.top_file is not None else {}),
            **({"dependency_target": self.dependency_target}
               if self.dependency_target is not None else {}),
            **({"seed": self._seed_to_dict()} if self.seed is not None else {}),
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False).encode("utf-8")
        object.__setattr__(self, "request_id", hashlib.sha256(canonical).hexdigest())

    def _seed_to_dict(self) -> dict[str, Any]:
        if isinstance(self.seed, ExplicitSeed):
            return {"kind": "explicit", "selected_values": dict(self.seed.selected_values)}
        if isinstance(self.seed, ReviewedPresetSeed):
            return {
                "kind": "reviewed_preset",
                "preset_id": self.seed.preset_id,
                "selected_values": dict(self.seed.selected_values),
                "evidence_ref": self.seed.evidence_ref,
            }
        raise RuntimeError("unreachable")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_search_request(raw: Mapping[str, Any]) -> SearchRequest:
    """Validate and parse a Phase 8F ``search`` request.

    Parameters
    ----------
    raw : Mapping[str, Any]
        The raw JSON-like request object.

    Returns
    -------
    SearchRequest
        A frozen, detached dataclass with parsed and validated fields.

    Raises
    ------
    ValueError
        On any validation failure (unknown fields, bad types, unsafe path,
        duplicate names, missing evidence, etc.).
    """
    if not isinstance(raw, Mapping):
        raise ValueError("request must be a JSON object")

    _reject_unknown_fields("top-level", set(raw), _ALLOWED_TOP_FIELDS)

    if raw.get("schema_version") != "1.0":
        raise ValueError("schema_version must be '1.0'")

    search = raw.get("search")
    if not isinstance(search, Mapping):
        raise ValueError("search must be an object")

    _reject_unknown_fields("search", set(search), _ALLOWED_SEARCH_FIELDS)

    # --- Required fields ---
    family_raw = search.get("family")
    if family_raw is None:
        raise ValueError("family is required")
    family = _nonempty_string(family_raw, "family")

    top_module_raw = search.get("top_module")
    if top_module_raw is None:
        raise ValueError("top_module is required")
    top_module = _nonempty_string(top_module_raw, "top_module")

    catalog_raw = search.get("catalog")
    if catalog_raw is None:
        raise ValueError("catalog is required")
    if not isinstance(catalog_raw, Mapping):
        raise ValueError("catalog must be an object")
    _catalog_parameter_names(catalog_raw)  # Validate structure early.

    parameter_names_raw = search.get("parameter_names")
    if parameter_names_raw is None or not isinstance(parameter_names_raw, list) or not parameter_names_raw:
        raise ValueError("parameter_names must be a nonempty ordered array")

    # Validate each name, reject duplicates.
    seen: set[str] = set()
    parameter_names: list[str] = []
    for idx, name in enumerate(parameter_names_raw):
        if not isinstance(name, str) or not name:
            raise ValueError(f"parameter_names[{idx}] must be a nonempty string")
        if name in seen:
            raise ValueError(f"parameter_names contains duplicate: {name}")
        seen.add(name)
        parameter_names.append(name)

    # Check that every parameter_name exists in the catalog.
    catalog_names = _catalog_parameter_names(catalog_raw)
    for name in parameter_names:
        if name not in catalog_names:
            raise ValueError(
                f"parameter_name '{name}' is not declared in catalog.parameters"
            )

    # --- Optional fields ---
    top_file: str | None = None
    if "top_file" in search:
        top_file = _safe_posix_path(search["top_file"], "top_file")

    dependency_target: str | None = None
    if "dependency_target" in search:
        dependency_target = _nonempty_string(
            search["dependency_target"], "dependency_target"
        )

    # --- Seed ---
    seed: ExplicitSeed | ReviewedPresetSeed | None = None
    if "seed" in search:
        seed_raw = search["seed"]
        if not isinstance(seed_raw, Mapping):
            raise ValueError("seed must be an object")

        kind = seed_raw.get("kind")
        if kind not in ("explicit", "reviewed_preset"):
            raise ValueError("seed.kind must be 'explicit' or 'reviewed_preset'")

        if kind == "explicit":
            _reject_unknown_fields(
                "seed (explicit)", set(seed_raw), _ALLOWED_EXPLICIT_SEED_FIELDS
            )
            selected_raw = seed_raw.get("selected_values", {})
            if not isinstance(selected_raw, Mapping):
                raise ValueError("seed.selected_values must be an object")
            selected = _validate_selected_values(
                selected_raw,
                "seed.selected_values",
            )
            seed = ExplicitSeed(selected_values=dict(selected))

        elif kind == "reviewed_preset":
            _reject_unknown_fields(
                "seed (reviewed_preset)", set(seed_raw), _ALLOWED_PRESET_SEED_FIELDS
            )
            preset_id = _nonempty_string(
                seed_raw.get("preset_id", ""), "seed.preset_id"
            )
            evidence_ref = _nonempty_string(
                seed_raw.get("evidence_ref", ""), "seed.evidence_ref"
            )
            selected_raw = seed_raw.get("selected_values", {})
            if not isinstance(selected_raw, Mapping):
                raise ValueError("seed.selected_values must be an object")
            selected = _validate_selected_values(
                selected_raw,
                "seed.selected_values",
            )
            seed = ReviewedPresetSeed(
                preset_id=preset_id,
                selected_values=dict(selected),
                evidence_ref=evidence_ref,
            )

    return SearchRequest(
        family=family,
        catalog=copy.deepcopy(catalog_raw),
        top_module=top_module,
        parameter_names=tuple(parameter_names),
        top_file=top_file,
        dependency_target=dependency_target,
        seed=seed,
    )
