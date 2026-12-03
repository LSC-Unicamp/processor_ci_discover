"""Focused cache identity and storage boundary tests."""

import hashlib

import pytest

from processor_discover.core.phase7_cache import cache_identity, read_artifact, store_artifact


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _identity(tmp_path):
    for name, data in (("a.sv", b"module a; endmodule"), ("b.sv", b"module b; endmodule"),
                       ("manifest", b"sources=a,b")):
        (tmp_path / name).write_bytes(data)
    return dict(source_root=tmp_path,
                source_files=[("a.sv", _digest((tmp_path / "a.sv").read_bytes())),
                              ("b.sv", _digest((tmp_path / "b.sv").read_bytes()))],
                input_root=tmp_path, input_files=[("manifest", _digest((tmp_path / "manifest").read_bytes()))],
                argv=["verilator", "-DFIRST=1", "a.sv", "b.sv"],
                selections={"mode": "lint", "parameter": 1, "enabled": True},
                tool_versions={"verilator": "5.4"}, frontend_version="discover-1",
                container_version="image@sha256:abc", environment_policy={"id": "isolated-v1", "network": False},
                repository_revision="a" * 40, repository_dirty=False,
                effective_inputs_status="supported", lineage_status="supported",
                validation_gate_version="generated-verilator-lint-v1")


def test_order_define_selection_tool_and_input_content_miss(tmp_path):
    kwargs = _identity(tmp_path)
    first = cache_identity(**kwargs)
    assert first.reusable
    for change in ({"source_files": list(reversed(kwargs["source_files"]))},
                   {"argv": ["verilator", "-DFIRST=2", "a.sv", "b.sv"]},
                   {"selections": {"mode": "lint", "parameter": "1", "enabled": True}},
                   {"tool_versions": {"verilator": "5.5"}},
                   {"container_version": "image@sha256:def"},
                   {"validation_gate_version": "generated-verilator-lint-v2"},
                   {"environment_policy": {"id": "isolated-v2", "network": False}},
                   {"input_files": []}):
        assert cache_identity(**(kwargs | change)).key != first.key
    (tmp_path / "a.sv").write_bytes(b"changed")
    assert not cache_identity(**kwargs).reusable


def test_explicit_empty_selection_is_known_default(tmp_path):
    kwargs = _identity(tmp_path)
    default = cache_identity(**(kwargs | {"selections": {}}))
    selected = cache_identity(**kwargs)
    assert default.reusable
    assert default.key != selected.key
    assert not cache_identity(**(kwargs | {"selections": {"mode": "unknown"}})).reusable


@pytest.mark.parametrize("change", [
    {"repository_dirty": True}, {"repository_dirty": None},
    {"effective_inputs_status": "unknown"}, {"effective_inputs_status": "unsupported"},
    {"lineage_status": "unavailable"}, {"tool_versions": {"verilator": "unavailable"}},
    {"argv": []}, {"container_version": "unknown"},
])
def test_uncertain_evidence_bypasses(tmp_path, change):
    assert not cache_identity(**(_identity(tmp_path) | change)).reusable


def test_missing_symlink_and_contradictory_source_bypass(tmp_path):
    kwargs = _identity(tmp_path)
    (tmp_path / "a.sv").unlink()
    assert not cache_identity(**kwargs).reusable
    (tmp_path / "a.sv").symlink_to(tmp_path / "b.sv")
    assert not cache_identity(**kwargs).reusable
    (tmp_path / "a.sv").unlink()
    (tmp_path / "a.sv").write_bytes(b"different")
    assert not cache_identity(**kwargs).reusable


def test_atomic_storage_verified_hit_and_corruption(tmp_path):
    key = "f" * 64
    assert read_artifact(tmp_path, key, max_bytes=100) is None
    digest = store_artifact(tmp_path, key, b"verified output", max_bytes=100)
    hit = read_artifact(tmp_path, key, max_bytes=100)
    assert hit.artifact == b"verified output" and hit.sha256 == digest
    assert hit.evidence == {"cache_key": key, "artifact_sha256": digest,
                            "artifact_bytes": 15, "status": "verified_hit"}
    assert read_artifact(tmp_path, key, max_bytes=5) is None
    entry = tmp_path / (key + ".entry")
    entry.write_bytes(entry.read_bytes()[:-1] + b"!")
    assert read_artifact(tmp_path, key, max_bytes=100) is None
    store_artifact(tmp_path, key, b"rebuilt", max_bytes=100)
    assert read_artifact(tmp_path, key, max_bytes=100).artifact == b"rebuilt"


def test_storage_rejects_symlink_and_nonregular_entry(tmp_path):
    key = "e" * 64
    outside = tmp_path.parent / "outside-cache-artifact"
    outside.write_bytes(b"outside")
    entry = tmp_path / (key + ".entry")
    entry.symlink_to(outside)
    assert read_artifact(tmp_path, key, max_bytes=100) is None
    assert outside.read_bytes() == b"outside"
    entry.unlink()
    entry.mkdir()
    assert read_artifact(tmp_path, key, max_bytes=100) is None
    with pytest.raises(OSError):
        store_artifact(tmp_path, key, b"data", max_bytes=100)
    assert not any(p.name.startswith(".tmp-") for p in tmp_path.iterdir())


def test_storage_root_and_key_constraints(tmp_path):
    root_link = tmp_path / "link"
    root_link.symlink_to(tmp_path)
    with pytest.raises(OSError):
        store_artifact(root_link, "a" * 64, b"x", max_bytes=1)
    assert read_artifact(root_link, "a" * 64, max_bytes=1) is None
    with pytest.raises(ValueError):
        store_artifact(tmp_path, "../escape", b"x", max_bytes=1)
    with pytest.raises(ValueError):
        store_artifact(tmp_path, "a" * 64, b"too long", max_bytes=1)
