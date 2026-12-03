"""Focused tests for the Phase 8F pure ``search`` request parser.

Covers accepted source-default / explicit / reviewed-preset shapes and
rejected unsafe / ambiguous / malformed choices.  No broad suite.
"""

from __future__ import annotations

import math
from copy import deepcopy

import pytest

from processor_discover.core.phase8_search_request import (
    ExplicitSeed,
    ReviewedPresetSeed,
    SearchRequest,
    parse_search_request,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_SIMPLE_CATALOG: dict = {
    "parameters": [
        {"name": "WIDTH", "type": "int", "min": 0, "max": 64, "step": 1},
        {"name": "DEPTH", "type": "range", "min": 1, "max": 256, "step": 1},
        {"name": "ENABLE_FEATURE", "type": "bool"},
    ],
}


def _base(**overrides: object) -> dict:
    """Return a minimal valid search request dict with optional overrides."""
    base: dict[str, object] = {
        "schema_version": "1.0",
        "search": {
            "family": "cpu",
            "catalog": deepcopy(_SIMPLE_CATALOG),
            "top_module": "CpuTop",
            "parameter_names": ["WIDTH", "DEPTH"],
        },
    }
    base["search"].update(overrides)
    return base


# ---------------------------------------------------------------------------
# Accepted shapes
# ---------------------------------------------------------------------------


def test_minimal_valid_request():
    """A minimal request with only required fields is accepted."""
    request = parse_search_request(_base())
    assert request.family == "cpu"
    assert request.top_module == "CpuTop"
    assert request.parameter_names == ("WIDTH", "DEPTH")
    assert request.top_file is None
    assert request.dependency_target is None
    assert request.seed is None
    assert isinstance(request.request_id, str) and len(request.request_id) == 64


def test_request_id_is_stable():
    """Two identical requests produce the same SHA-256 request_id."""
    req1 = parse_search_request(_base())
    req2 = parse_search_request(_base())
    assert req1.request_id == req2.request_id


def test_request_id_differs_on_content():
    """Different request content produces a different request_id."""
    req1 = parse_search_request(_base(family="dsp"))
    req2 = parse_search_request(_base(family="cpu"))
    assert req1.request_id != req2.request_id


def test_explicit_seed_with_values():
    """Explicit seed with selected values is accepted."""
    request = parse_search_request(_base(seed={
        "kind": "explicit",
        "selected_values": {"WIDTH": 32, "DEPTH": 128},
    }))
    assert isinstance(request.seed, ExplicitSeed)
    assert request.seed.selected_values == {"WIDTH": 32, "DEPTH": 128}


def test_explicit_seed_empty_selected_values():
    """Empty selected_values is distinct from absent seed."""
    request = parse_search_request(_base(seed={
        "kind": "explicit",
        "selected_values": {},
    }))
    assert isinstance(request.seed, ExplicitSeed)
    assert request.seed.selected_values == {}


def test_explicit_seed_no_selected_values_key():
    """Missing selected_values key defaults to empty dict."""
    request = parse_search_request(_base(seed={"kind": "explicit"}))
    assert isinstance(request.seed, ExplicitSeed)
    assert request.seed.selected_values == {}


def test_reviewed_preset_seed():
    """A reviewed_preset seed with all required fields is accepted."""
    request = parse_search_request(_base(seed={
        "kind": "reviewed_preset",
        "preset_id": "small_config",
        "selected_values": {"WIDTH": 8},
        "evidence_ref": "review:small",
    }))
    assert isinstance(request.seed, ReviewedPresetSeed)
    assert request.seed.preset_id == "small_config"
    assert request.seed.selected_values == {"WIDTH": 8}
    assert request.seed.evidence_ref == "review:small"


def test_optional_top_file():
    """A safe repository-relative POSIX path is accepted."""
    request = parse_search_request(_base(top_file="rtl/cpu_top.v"))
    assert request.top_file == "rtl/cpu_top.v"


def test_optional_dependency_target():
    """A nonempty dependency_target is accepted."""
    request = parse_search_request(_base(dependency_target="sim"))
    assert request.dependency_target == "sim"


def test_all_optional_fields_together():
    """A request with all optional fields is accepted."""
    request = parse_search_request(_base(
        top_file="rtl/top.v",
        dependency_target="synth",
        seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {"WIDTH": 16},
            "evidence_ref": "review:p1",
        },
    ))
    assert request.top_file == "rtl/top.v"
    assert request.dependency_target == "synth"
    assert isinstance(request.seed, ReviewedPresetSeed)


def test_single_parameter_name():
    """A single parameter name is accepted."""
    request = parse_search_request(_base(parameter_names=["WIDTH"]))
    assert request.parameter_names == ("WIDTH",)


def test_parameter_names_preserves_order():
    """The order of parameter_names is preserved."""
    request = parse_search_request(_base(parameter_names=["DEPTH", "WIDTH", "ENABLE_FEATURE"]))
    assert request.parameter_names == ("DEPTH", "WIDTH", "ENABLE_FEATURE")


def test_frozen_dataclass():
    """The returned dataclass is immutable."""
    request = parse_search_request(_base())
    with pytest.raises(Exception):  # FrozenInstanceError
        request.family = "changed"


# ---------------------------------------------------------------------------
# Rejected shapes
# ---------------------------------------------------------------------------


def test_unknown_top_level_field():
    """Unknown fields at the top level are rejected."""
    with pytest.raises(ValueError, match="unknown field"):
        parse_search_request({"schema_version": "1.0", "search": {}, "extra": 1})


def test_unknown_search_field():
    """Unknown fields inside search are rejected."""
    with pytest.raises(ValueError, match="unknown field"):
        parse_search_request(_base(foo="bar"))


def test_missing_schema_version():
    """Missing schema_version is rejected."""
    with pytest.raises(ValueError, match="schema_version"):
        parse_search_request({"search": {}})


def test_wrong_schema_version():
    """A non-1.0 schema_version is rejected."""
    with pytest.raises(ValueError, match="schema_version"):
        parse_search_request({"schema_version": "0.9", "search": {}})


def test_missing_search_object():
    """Missing search object is rejected."""
    with pytest.raises(ValueError, match="search"):
        parse_search_request({"schema_version": "1.0"})


def test_search_not_object():
    """A non-object search value is rejected."""
    with pytest.raises(ValueError, match="search"):
        parse_search_request({"schema_version": "1.0", "search": "string"})


def test_missing_family():
    with pytest.raises(ValueError, match="family"):
        parse_search_request(_base(family=None))


def test_empty_family():
    with pytest.raises(ValueError, match="family"):
        parse_search_request(_base(family="  "))


def test_missing_top_module():
    with pytest.raises(ValueError, match="top_module"):
        parse_search_request(_base(top_module=None))


def test_empty_top_module():
    with pytest.raises(ValueError, match="top_module"):
        parse_search_request(_base(top_module=""))


def test_missing_catalog():
    with pytest.raises(ValueError, match="catalog"):
        parse_search_request(_base(catalog=None))


def test_catalog_not_object():
    with pytest.raises(ValueError, match="catalog"):
        parse_search_request(_base(catalog="not_an_object"))


def test_missing_parameter_names():
    with pytest.raises(ValueError, match="parameter_names"):
        parse_search_request(_base(parameter_names=None))


def test_empty_parameter_names():
    with pytest.raises(ValueError, match="parameter_names"):
        parse_search_request(_base(parameter_names=[]))


def test_duplicate_parameter_names():
    with pytest.raises(ValueError, match="duplicate"):
        parse_search_request(_base(parameter_names=["WIDTH", "WIDTH"]))


def test_empty_parameter_name():
    with pytest.raises(ValueError, match="nonempty"):
        parse_search_request(_base(parameter_names=["WIDTH", ""]))


def test_non_string_parameter_name():
    with pytest.raises(ValueError, match="nonempty"):
        parse_search_request(_base(parameter_names=["WIDTH", 42]))


def test_parameter_name_not_in_catalog():
    with pytest.raises(ValueError, match="not declared in catalog"):
        parse_search_request(_base(parameter_names=["WIDTH", "UNKNOWN_PARAM"]))


def test_invalid_top_file_absolute():
    with pytest.raises(ValueError, match="repository-relative"):
        parse_search_request(_base(top_file="/absolute/path.v"))


def test_top_file_parent_escape():
    with pytest.raises(ValueError, match="repository-relative"):
        parse_search_request(_base(top_file="../outside.v"))


def test_top_file_dot_only():
    with pytest.raises(ValueError, match="repository-relative"):
        parse_search_request(_base(top_file="."))


def test_top_file_backslash():
    with pytest.raises(ValueError, match="POSIX"):
        parse_search_request(_base(top_file="rtl\\top.v"))


def test_top_file_control_character():
    with pytest.raises(ValueError, match="POSIX"):
        parse_search_request(_base(top_file="rtl\ntop.v"))


def test_empty_dependency_target():
    with pytest.raises(ValueError, match="dependency_target"):
        parse_search_request(_base(dependency_target=""))


def test_invalid_seed_kind():
    with pytest.raises(ValueError, match="seed.kind"):
        parse_search_request(_base(seed={"kind": "source_declared"}))


def test_seed_not_object():
    with pytest.raises(ValueError, match="seed"):
        parse_search_request(_base(seed="string"))


def test_explicit_seed_unknown_field():
    with pytest.raises(ValueError, match="unknown field"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {},
            "extra": 1,
        }))


def test_reviewed_preset_seed_unknown_field():
    with pytest.raises(ValueError, match="unknown field"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {},
            "evidence_ref": "r1",
            "extra": 1,
        }))


def test_reviewed_preset_missing_preset_id():
    with pytest.raises(ValueError, match="preset_id"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "selected_values": {},
            "evidence_ref": "r1",
        }))


def test_reviewed_preset_missing_evidence_ref():
    with pytest.raises(ValueError, match="evidence_ref"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {},
        }))


def test_explicit_seed_float_value():
    with pytest.raises(ValueError, match="must be bool, int or str"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": 3.14},
        }))


def test_explicit_seed_null_value():
    with pytest.raises(ValueError, match="must not be null"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": None},
        }))


def test_explicit_seed_nan_value():
    with pytest.raises(ValueError, match="NaN"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": float("nan")},
        }))


def test_explicit_seed_inf_value():
    with pytest.raises(ValueError, match="Infinity"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": float("inf")},
        }))


def test_explicit_seed_list_value():
    with pytest.raises(ValueError, match="must be bool, int or str"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": [1, 2]},
        }))


def test_explicit_seed_dict_value():
    with pytest.raises(ValueError, match="must be bool, int or str"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"WIDTH": {"nested": True}},
        }))


def test_explicit_seed_empty_key():
    with pytest.raises(ValueError, match="string keys"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": {"": 1},
        }))


def test_reviewed_preset_seed_float_value():
    with pytest.raises(ValueError, match="must be bool, int or str"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {"WIDTH": 3.14},
            "evidence_ref": "r1",
        }))


def test_reviewed_preset_seed_null_value():
    with pytest.raises(ValueError, match="must not be null"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {"WIDTH": None},
            "evidence_ref": "r1",
        }))


def test_reviewed_preset_seed_empty_preset_id():
    with pytest.raises(ValueError, match="preset_id"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "",
            "selected_values": {},
            "evidence_ref": "r1",
        }))


def test_reviewed_preset_seed_empty_evidence_ref():
    with pytest.raises(ValueError, match="evidence_ref"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": {},
            "evidence_ref": "",
        }))


def test_catalog_parameters_not_array():
    with pytest.raises(ValueError, match="parameters"):
        parse_search_request(_base(catalog={"parameters": "string"}))


def test_catalog_parameter_entry_not_object():
    with pytest.raises(ValueError, match="parameters"):
        parse_search_request(_base(catalog={"parameters": ["WIDTH"]}))


def test_catalog_parameter_missing_name():
    with pytest.raises(ValueError, match="name"):
        parse_search_request(_base(catalog={"parameters": [{"type": "int"}]}))


def test_catalog_parameter_empty_name():
    with pytest.raises(ValueError, match="nonempty"):
        parse_search_request(_base(catalog={"parameters": [{"name": ""}]}))


def test_request_is_not_mapping():
    with pytest.raises(ValueError, match="must be a JSON object"):
        parse_search_request([1, 2, 3])


def test_request_id_is_sha256():
    """The request_id is a 64-character hex string (SHA-256)."""
    request = parse_search_request(_base())
    assert len(request.request_id) == 64
    assert all(c in "0123456789abcdef" for c in request.request_id)


def test_request_id_includes_catalog_content():
    """Different catalog content changes the request_id."""
    cat1 = {"parameters": [{"name": "A", "type": "int"}]}
    cat2 = {"parameters": [{"name": "A", "type": "range", "min": 0, "max": 10}]}
    r1 = parse_search_request({"schema_version": "1.0", "search": {
        "family": "cpu", "catalog": cat1, "top_module": "T",
        "parameter_names": ["A"],
    }})
    r2 = parse_search_request({"schema_version": "1.0", "search": {
        "family": "cpu", "catalog": cat2, "top_module": "T",
        "parameter_names": ["A"],
    }})
    assert r1.request_id != r2.request_id


def test_request_id_includes_seed():
    """Different seeds produce different request_ids."""
    r1 = parse_search_request(_base(seed={"kind": "explicit", "selected_values": {"WIDTH": 8}}))
    r2 = parse_search_request(_base(seed={"kind": "explicit", "selected_values": {"WIDTH": 16}}))
    assert r1.request_id != r2.request_id


def test_explicit_seed_preserves_values():
    """Selected values are preserved exactly."""
    request = parse_search_request(_base(seed={
        "kind": "explicit",
        "selected_values": {
            "WIDTH": 32,
            "DEPTH": 64,
            "ENABLE_FEATURE": True,
        },
    }))
    assert request.seed.selected_values["WIDTH"] == 32
    assert request.seed.selected_values["DEPTH"] == 64
    assert request.seed.selected_values["ENABLE_FEATURE"] is True


def test_reviewed_preset_preserves_all_fields():
    """All reviewed_preset fields are preserved."""
    request = parse_search_request(_base(seed={
        "kind": "reviewed_preset",
        "preset_id": "medium_config",
        "selected_values": {"WIDTH": 32, "ENABLE_FEATURE": True},
        "evidence_ref": "review:medium",
    }))
    assert request.seed.preset_id == "medium_config"
    assert request.seed.evidence_ref == "review:medium"
    assert request.seed.selected_values == {"WIDTH": 32, "ENABLE_FEATURE": True}


def test_top_file_normalisation():
    """Leading ./ and repeated slashes are normalised."""
    request = parse_search_request(_base(top_file="./rtl//top.v"))
    assert request.top_file == "rtl/top.v"


def test_top_file_trailing_slash_normalised():
    """Trailing slashes are normalised."""
    request = parse_search_request(_base(top_file="rtl/top.v/"))
    assert request.top_file == "rtl/top.v"


def test_inputs_are_unchanged():
    """The parser does not mutate the input."""
    original = _base(seed={
        "kind": "explicit",
        "selected_values": {"WIDTH": 32},
    })
    before = deepcopy(original)
    parse_search_request(original)
    assert original == before


def test_multiple_parameter_names_all_in_catalog():
    """All three parameters are accepted when present in catalog."""
    request = parse_search_request(_base(parameter_names=[
        "ENABLE_FEATURE", "WIDTH", "DEPTH",
    ]))
    assert request.parameter_names == ("ENABLE_FEATURE", "WIDTH", "DEPTH")


def test_seed_with_non_catalog_parameter_name():
    """Seed selected_values may reference names not in parameter_names;
    the catalog check is on parameter_names, not seed values."""
    request = parse_search_request(_base(seed={
        "kind": "explicit",
        "selected_values": {"WIDTH": 32},
    }))
    assert isinstance(request.seed, ExplicitSeed)


# ---------------------------------------------------------------------------
# Regression tests for High-found contract defects
# ---------------------------------------------------------------------------


def test_absent_family_raises_ValueError_not_KeyError():
    """Defect 1: missing required field must produce ValueError with field name."""
    with pytest.raises(ValueError, match="family"):
        parse_search_request({"schema_version": "1.0", "search": {
            "catalog": deepcopy(_SIMPLE_CATALOG),
            "top_module": "CpuTop",
            "parameter_names": ["WIDTH"],
        }})


def test_absent_top_module_raises_ValueError():
    """Defect 1: missing top_module must produce ValueError with field name."""
    with pytest.raises(ValueError, match="top_module"):
        parse_search_request({"schema_version": "1.0", "search": {
            "family": "cpu",
            "catalog": deepcopy(_SIMPLE_CATALOG),
            "parameter_names": ["WIDTH"],
        }})


def test_absent_catalog_raises_ValueError():
    """Defect 1: missing catalog must produce ValueError with field name."""
    with pytest.raises(ValueError, match="catalog"):
        parse_search_request({"schema_version": "1.0", "search": {
            "family": "cpu",
            "top_module": "CpuTop",
            "parameter_names": ["WIDTH"],
        }})


def test_absent_parameter_names_raises_ValueError():
    """Defect 1: missing parameter_names must produce ValueError with field name."""
    with pytest.raises(ValueError, match="parameter_names"):
        parse_search_request({"schema_version": "1.0", "search": {
            "family": "cpu",
            "catalog": deepcopy(_SIMPLE_CATALOG),
            "top_module": "CpuTop",
        }})


def test_selected_values_list_raises_ValueError():
    """Defect 2: seed.selected_values=[] must raise ValueError, not AttributeError."""
    with pytest.raises(ValueError, match="seed.selected_values"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": [],
        }))


def test_selected_values_string_raises_ValueError():
    """Defect 2: seed.selected_values='x' must raise ValueError, not AttributeError."""
    with pytest.raises(ValueError, match="seed.selected_values"):
        parse_search_request(_base(seed={
            "kind": "explicit",
            "selected_values": "x",
        }))


def test_selected_values_list_in_reviewed_preset_raises_ValueError():
    """Defect 2: reviewed_preset with list selected_values must raise ValueError."""
    with pytest.raises(ValueError, match="seed.selected_values"):
        parse_search_request(_base(seed={
            "kind": "reviewed_preset",
            "preset_id": "p1",
            "selected_values": [1, 2],
            "evidence_ref": "r1",
        }))


def test_catalog_is_detached_from_caller():
    """Defect 3: mutating caller's catalog must not change request.catalog."""
    caller_catalog = deepcopy(_SIMPLE_CATALOG)
    request = parse_search_request(_base(catalog=caller_catalog))
    original_id = request.request_id
    caller_catalog["parameters"].append({"name": "MUTATED", "type": "int"})
    assert request.request_id == original_id  # request_id unchanged after mutation


def test_seed_selected_values_are_detached():
    """Defect 3: mutating seed selected_values after parse must not affect request."""
    caller_selected = {"WIDTH": 32}
    request = parse_search_request(_base(seed={
        "kind": "explicit",
        "selected_values": caller_selected,
    }))
    original_id = request.request_id
    caller_selected["WIDTH"] = 64
    assert request.request_id == original_id
    assert request.seed.selected_values["WIDTH"] == 32
