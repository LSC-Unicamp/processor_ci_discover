"""Pure catalog-domain correlation helper.

Correlates a single frozen CatalogParameter row with an optional reviewed
neutral catalog specification and optional source-declaration evidence from
another adapter.  Produces a DomainEvidence proposal or an explicit
unknown/unsupported disposition with catalog_id and exact audit references.

Rules enforced:
- Authored bool/enum values and documented int/range min/max/step are
  preserved exactly.
- Catalog defaults alone remain proposals; they never become a seed without
  corroborating source or reviewed preset evidence.
- Source-corroborated bools produce both values as candidates.
- Source-corroborated integers without a reviewed finite bound produce only
  a labelled trial window centred on the source seed.
- Declared/legal range (from a reviewed neutral spec) is distinguished from
  sampled candidates (trial-window or catalog-only).
- Four unknown-null defaults stay unknown.
- Family/name/type conflicts are rejected rather than silently picking one
  source.
- Unbound rows are not promoted to searchable without an actual reviewed
  binding.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from processor_discover.search.catalog_parameters import CatalogParameter
from processor_discover.search.domain import DomainEvidence, Scalar

# ---------------------------------------------------------------------------
# Accepted neutral catalog types (mirrors domain._TYPES)
# ---------------------------------------------------------------------------

_ACCEPTED_TYPES = frozenset({"bool", "int", "range", "enum", "unknown"})
_DEFAULT_CANDIDATE_CAP = 128


def _integer_bounds(spec: Mapping[str, Any] | None, family: str, name: str) -> tuple[int, int, int] | None:
    """Validate a documented finite range before constructing candidates."""
    if spec is None or not any(key in spec for key in ("min", "max", "step")):
        return None
    minimum, maximum, step = spec.get("min"), spec.get("max"), spec.get("step", 1)
    if type(minimum) is not int or type(maximum) is not int or type(step) is not int:
        raise ValueError(f"neutral spec bounds and step must be integers for {family}.{name}")
    if minimum > maximum:
        raise ValueError(f"neutral spec minimum exceeds maximum for {family}.{name}")
    if step < 1:
        raise ValueError(f"neutral spec step must be a positive integer for {family}.{name}")
    return minimum, maximum, step


def _sample_range(minimum: int, maximum: int, step: int, cap: int) -> list[int]:
    """Sample legal range indices evenly without materializing the range."""
    count = (maximum - minimum) // step + 1
    if count <= cap:
        return [minimum + index * step for index in range(count)]
    if cap == 1:
        return [minimum]
    return [minimum + (index * (count - 1) // (cap - 1)) * step
            for index in range(cap)]


def _trial_window(seed: int, cap: int) -> list[int]:
    """Offer nearby trials, starting at the source-backed seed."""
    window = max(1, abs(seed) // 10)
    candidates = [seed]
    for distance in range(1, min(window, (cap + 1) // 2) + 1):
        if len(candidates) < cap:
            candidates.append(seed - distance)
        if len(candidates) < cap:
            candidates.append(seed + distance)
    return candidates

# ---------------------------------------------------------------------------
# Internal result type
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CorrelationResult:
    """Result of correlating one CatalogParameter with external evidence."""
    family: str
    name: str
    value_type: str
    domain_kind: str
    disposition: str
    evidence_refs: tuple[str, ...]
    candidates: tuple[Scalar, ...] = ()
    catalog_id: str | None = None
    source_sha256: str | None = None
    binding: Mapping[str, object] | None = None
    seed: Scalar | None = None
    seed_evidence_ref: str | None = None
    range_min: int | None = None
    range_max: int | None = None
    range_step: int | None = None
    reason: str | None = None

    def to_domain_evidence(self) -> DomainEvidence:
        """Convert to a validated DomainEvidence."""
        return DomainEvidence(
            family=self.family,
            name=self.name,
            value_type=self.value_type,
            domain_kind=self.domain_kind,
            disposition=self.disposition,
            evidence_refs=self.evidence_refs,
            candidates=self.candidates,
            catalog_id=self.catalog_id,
            source_sha256=self.source_sha256,
            binding=self.binding,
            seed=self.seed,
            seed_evidence_ref=self.seed_evidence_ref,
            range_min=self.range_min,
            range_max=self.range_max,
            range_step=self.range_step,
            reason=self.reason,
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _validate_type(catalog_type: str) -> None:
    """Raise on an unsupported catalog type."""
    if catalog_type not in _ACCEPTED_TYPES:
        raise ValueError(
            f"unsupported catalog type {catalog_type!r}; "
            f"accepted types: {_ACCEPTED_TYPES}"
        )


def _validate_catalog_spec(catalog_spec: Any) -> dict[str, Any]:
    """Ensure the neutral catalog spec is a mapping."""
    if not isinstance(catalog_spec, Mapping):
        raise ValueError("neutral catalog spec must be a mapping")
    return dict(catalog_spec)


def _validate_source_evidence(
    source_evidence: Any, family: str, name: str, catalog_type: str
) -> dict[str, Any]:
    """Ensure source declaration evidence is a mapping with required fields.

    Source-backed value evidence must carry its own nonempty source reference
    and a valid SHA-256 digest.  The evidence must reference the same
    family/name as the catalog parameter being correlated; otherwise it is
    a cross-family conflict.
    """
    if not isinstance(source_evidence, Mapping):
        raise ValueError("source declaration evidence must be a mapping")
    src = dict(source_evidence)
    # --- Evidence ref required for value evidence ---
    src_ref = src.get("evidence_ref")
    if src_ref is not None and not isinstance(src_ref, str):
        raise ValueError("source evidence evidence_ref must be a string")
    # --- SHA-256 required when a value is present ---
    src_val = src.get("value")
    if src_val is not None:
        declared_type = src.get("type")
        if declared_type is not None and declared_type != catalog_type:
            raise ValueError(f"source type conflict for {family}.{name}")
        valid_value = (type(src_val) is bool if catalog_type == "bool" else
                       type(src_val) is int if catalog_type in ("int", "range") else
                       type(src_val) in (bool, int, str) if catalog_type == "enum" else False)
        if not valid_value:
            raise ValueError(f"source value type conflict for {family}.{name}")
        src_sha = src.get("source_sha256")
        if src_sha is None or not isinstance(src_sha, str):
            raise ValueError(
                f"source evidence for {family}.{name} must include a "
                "source_sha256 when a value is present"
            )
        if len(src_sha) != 64 or not all(
            c in "0123456789abcdef" for c in src_sha
        ):
            raise ValueError("source evidence source_sha256 must be a valid 64-char hex digest")
        if not src_ref:
            raise ValueError(
                f"source evidence for {family}.{name} must include a "
                "nonempty evidence_ref when a value is present"
            )
    # --- Cross-family/name conflict detection ---
    src_family = src.get("family")
    src_name = src.get("name")
    if src_family is not None and src_family != family:
        raise ValueError(
            f"family conflict: source evidence family {src_family!r} "
            f"does not match catalog parameter family {family!r} "
            f"for {family}.{name}"
        )
    if src_name is not None and src_name != name:
        raise ValueError(
            f"name conflict: source evidence name {src_name!r} "
            f"does not match catalog parameter name {name!r} "
            f"for {family}.{name}"
        )
    return src


def correlate_catalog_parameter(
    parameter: CatalogParameter,
    catalog_spec: Mapping[str, Any] | None = None,
    source_evidence: Mapping[str, Any] | None = None,
    *,
    candidate_cap: int = _DEFAULT_CANDIDATE_CAP,
) -> DomainEvidence:
    """Correlate one CatalogParameter with optional external evidence.

    Parameters
    ----------
    parameter:
        A frozen CatalogParameter row from the Phase 7 field ledger.
    catalog_spec:
        Optional reviewed neutral catalog specification for the same
        family/name.  Accepted keys include ``type``, ``values`` (enum),
        ``default``, ``min``, ``max``, ``step``, and ``application``.
    source_evidence:
        Optional source-declaration evidence from another adapter.  Accepted
        keys include ``value`` (observed scalar), ``evidence_ref`` (file:line
        of the declaration), and ``source_sha256``.
    candidate_cap:
        Positive maximum number of integer candidates to materialize.

    Returns
    -------
    DomainEvidence
        A proposal or an explicit unknown/unsupported disposition with
        catalog_id and exact audit references.

    Raises
    ------
    ValueError
        On unsupported types, family/name/type conflicts, or missing
        evidence references.
    """
    if type(candidate_cap) is not int or candidate_cap < 1:
        raise ValueError("candidate_cap must be a positive integer")
    _validate_type(parameter.catalog_type)
    if catalog_spec is not None:
        catalog_spec = _validate_catalog_spec(catalog_spec)
    # --- Type conflict detection ---
    if (catalog_spec is not None
            and "type" in catalog_spec
            and catalog_spec["type"] != parameter.catalog_type):
        raise ValueError(
            f"type conflict: catalog parameter type {parameter.catalog_type!r} "
            f"vs neutral catalog spec type {catalog_spec['type']!r} "
            f"for {parameter.family}.{parameter.parameter}"
        )

    # --- Extract fields (needed for source validation) ---
    catalog_id = parameter.id
    family = parameter.family
    name = parameter.parameter
    catalog_type = parameter.catalog_type
    catalog_default = parameter.catalog_default
    default_status = parameter.default_status
    binding_kind = parameter.binding_kind
    bounds = _integer_bounds(catalog_spec, family, name) if catalog_type in ("int", "range") else None

    # --- Validate source evidence (family/name required) ---
    if source_evidence is not None:
        source_evidence = _validate_source_evidence(
            source_evidence, family, name, catalog_type
        )

    # --- Gather evidence references ---
    evidence_refs: list[str] = list(parameter.disposition_evidence)
    if parameter.catalog_source_ref:
        evidence_refs.append(parameter.catalog_source_ref)
    if parameter.audit_evidence_references:
        evidence_refs.append(parameter.audit_evidence_references)
    if source_evidence is not None:
        src_ref = source_evidence.get("evidence_ref")
        if src_ref:
            evidence_refs.append(src_ref)
    # Deduplicate while preserving order
    seen: set[str] = set()
    evidence_refs = [
        ref for ref in evidence_refs
        if not (ref in seen or seen.add(ref))
    ]
    if not evidence_refs:
        raise ValueError(
            f"{parameter.family}.{parameter.parameter}: "
            "no evidence references available"
        )

    # Source value from adapter evidence
    source_value: Scalar | None = None
    source_sha256: str | None = None
    source_ref: str | None = None
    if source_evidence is not None:
        source_value = source_evidence.get("value")
        source_sha256 = source_evidence.get("source_sha256")
        source_ref = source_evidence.get("evidence_ref")

    # --- Unknown-null defaults stay unknown ---
    if parameter.is_unknown_default:
        return DomainEvidence(
            family=family,
            name=name,
            value_type=catalog_type,
            domain_kind="unknown",
            disposition="unknown",
            evidence_refs=tuple(evidence_refs),
            catalog_id=catalog_id,
            source_sha256=source_sha256,
            reason="unknown_null_default: catalog default is unknown and preserved",
        )

    # --- Unbound: only searchable with an actual reviewed binding ---
    if parameter.is_unbound:
        binding: Mapping[str, object] | None = None
        if catalog_spec is not None:
            app = catalog_spec.get("application")
            if isinstance(app, Mapping) and app.get("kind") in (
                "verilog_top_param", "vhdl_generic", "top_module"
            ):
                binding = dict(app)
        if source_evidence is not None:
            src_binding = source_evidence.get("binding")
            if isinstance(src_binding, Mapping) and src_binding.get("kind") in (
                "verilog_top_param", "vhdl_generic", "top_module"
            ):
                binding = dict(src_binding)
        if binding is None:
            return DomainEvidence(
                family=family,
                name=name,
                value_type=catalog_type,
                domain_kind="catalog_correlated",
                disposition="unsupported",
                evidence_refs=tuple(evidence_refs),
                catalog_id=catalog_id,
                source_sha256=source_sha256,
                reason="unbound: no reviewed binding available to promote to searchable",
            )
        return DomainEvidence(
            family=family,
            name=name,
            value_type=catalog_type,
            domain_kind="catalog_correlated",
            disposition="searchable",
            evidence_refs=tuple(evidence_refs),
            catalog_id=catalog_id,
            source_sha256=source_sha256,
            binding=binding,
        )

    # --- Build binding for non-unbound rows ---
    binding: Mapping[str, object] | None = None
    if binding_kind in ("verilog_top_param", "vhdl_generic", "top_module"):
        binding = {"kind": binding_kind, "target": parameter.binding_target_or_recipe}
    elif binding_kind == "private_recipe":
        binding = {"kind": "private_recipe", "recipe": parameter.binding_target_or_recipe}

    # --- Determine domain kind ---
    has_catalog_default = parameter.is_proposal_default
    has_neutral_spec = catalog_spec is not None
    has_source = source_value is not None

    if has_neutral_spec:
        domain_kind = "catalog_correlated"
    elif has_source:
        domain_kind = "catalog_correlated"
    else:
        domain_kind = "declared"

    # --- Build candidates ---
    candidates: list[Scalar] = []

    if catalog_type == "bool":
        # Catalog default alone: proposal only, no seed.
        if has_catalog_default and not has_source and not has_neutral_spec:
            candidates = []
        else:
            # Source-corroborated bool: both values are candidates.
            candidates = [True, False]

    elif catalog_type == "int":
        if bounds is not None:
            candidates = _sample_range(*bounds, candidate_cap)
        elif has_source and type(source_value) is int:
            # Source-corroborated integer with no reviewed finite bound:
            # only a labelled trial window around the source seed.
            domain_kind = "trial_window"
            candidates = _trial_window(source_value, candidate_cap)
        else:
            candidates = []

    elif catalog_type == "enum":
        neutral_values = catalog_spec.get("values", []) if has_neutral_spec else []
        if has_catalog_default and catalog_default is not None:
            candidates.append(catalog_default)
        for val in neutral_values:
            if val not in candidates:
                candidates.append(val)

    elif catalog_type == "range":
        if bounds is not None:
            candidates = _sample_range(*bounds, candidate_cap)
        elif has_source and type(source_value) is int:
            domain_kind = "trial_window"
            candidates = _trial_window(source_value, candidate_cap)

    # --- Determine disposition ---
    # Catalog default alone (no source, no neutral spec) is a proposal only:
    # unsupported even when a binding target exists.
    catalog_only = not has_source and not has_neutral_spec
    if binding is not None and not catalog_only:
        disposition = "searchable"
    else:
        disposition = "unsupported"

    # --- Seed: only a source declaration can seed this catalog adapter.
    # Reviewed presets are handled explicitly by Phase 8D preflight; a
    # neutral catalog default alone is still a proposal. ---
    seed: Scalar | None = None
    seed_evidence_ref: str | None = None

    if has_source and source_value is not None:
        # Only use source value as seed if its type matches the catalog type
        type_ok = (catalog_type == "bool" and isinstance(source_value, bool)) or \
                  (catalog_type in ("int", "range") and isinstance(source_value, int) and not isinstance(source_value, bool)) or \
                  (catalog_type == "enum" and isinstance(source_value, str)) or \
                  (catalog_type == "unknown")
        if type_ok:
            seed = source_value
            # Never fall back to catalog refs for source-derived seeds
            seed_evidence_ref = source_ref
    # Catalog and neutral defaults alone never become a seed.

    # --- Integer bounds (preserve documented min/max/step) ---
    rng_min, rng_max, rng_step = bounds if bounds is not None else (None, None, None)

    # --- Reason for unsupported ---
    reason: str | None = None
    if disposition == "unsupported":
        if catalog_only:
            reason = (
                f"catalog_default_proposal: {family}.{name} has a catalog "
                f"default but no corroborating source or reviewed preset "
                f"evidence; default remains a proposal only"
            )
        elif binding is None:
            reason = (
                f"no_binding: {family}.{name} has no binding target "
                f"and cannot be promoted to searchable"
            )

    # --- Build DomainEvidence (all fields set at construction) ---
    evidence: DomainEvidence = DomainEvidence(
        family=family,
        name=name,
        value_type=catalog_type,
        domain_kind=domain_kind,
        disposition=disposition,
        evidence_refs=tuple(evidence_refs),
        candidates=tuple(candidates),
        catalog_id=catalog_id,
        source_sha256=source_sha256,
        binding=binding,
        seed=seed,
        seed_evidence_ref=seed_evidence_ref,
        range_min=rng_min,
        range_max=rng_max,
        range_step=rng_step,
        reason=reason,
    )

    return evidence


def correlate_batch(
    parameters: tuple[CatalogParameter, ...],
    catalog_specs: Mapping[str, Mapping[str, Any]] | None = None,
    source_evidences: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    candidate_cap: int = _DEFAULT_CANDIDATE_CAP,
) -> tuple[DomainEvidence, ...]:
    """Correlate multiple CatalogParameter rows.

    Parameters
    ----------
    parameters:
        Tuple of CatalogParameter rows.
    catalog_specs:
        Optional mapping from ``family.name`` keys to neutral catalog specs.
    source_evidences:
        Optional mapping from ``family.name`` keys to source-declaration
        evidence dicts.

    Returns
    -------
    tuple[DomainEvidence, ...]
        One DomainEvidence per parameter, in the same order.
    """
    catalog_specs = catalog_specs or {}
    source_evidences = source_evidences or {}
    results: list[DomainEvidence] = []
    for param in parameters:
        key = f"{param.family}.{param.parameter}"
        spec = catalog_specs.get(key)
        src = source_evidences.get(key)
        results.append(correlate_catalog_parameter(param, spec, src, candidate_cap=candidate_cap))
    return tuple(results)
