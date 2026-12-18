"""One reviewed external patch recipe from a clean upstream checkout."""

import copy
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_discover.repair.patch_config import materialize_patch_config


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path: Path) -> tuple[dict, Path, Path]:
    root = tmp_path / "core"
    (root / "rtl").mkdir(parents=True)
    (root / "rtl/top.v").write_text('`include "common.vh"\nmodule top; endmodule\n')
    (root / "rtl/common.vh").write_text("// pinned header\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "base")
    revision = _git(root, "rev-parse", "HEAD").decode().strip()
    before = {"rtl/top.v": _sha(root / "rtl/top.v")}
    (root / "rtl/top.v").write_text('`include "common.vh"\nmodule top; asic_provider p(); endmodule\n')
    (root / "rtl/asic.v").write_text("module asic_provider; endmodule\n")
    _git(root, "add", "-N", "rtl/asic.v")
    diff = _git(root, "diff", "--binary", "HEAD").decode()
    touched = ["rtl/asic.v", "rtl/top.v"]
    after = {name: _sha(root / name) for name in touched}
    selected = {name: _sha(root / name) for name in [*touched, "rtl/common.vh"]}
    _git(root, "reset", "--hard", "HEAD")
    (root / "rtl/asic.v").unlink(missing_ok=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    config = {"kind": "core-config", "schema_version": "1.1.0",
              "config_key": "top", "name": "top", "folder": "top",
              "repository": "https://example.invalid/top", "source_revision": revision,
              "source_sets": {"files": ["rtl/top.v"], "include_dirs": ["rtl"],
                              "stages": {"asic": {"include": ["rtl/asic.v"],
                                                  "exclude": []}}},
              "elaboration": {"top": "top"},
              "preparation": {"reviewed_patches": [{
                  "kind": "reviewed_external_patch", "review_status": "approved",
                  "base_revision": revision, "diff": diff,
                  "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
                  "allowed_paths": touched, "touched_paths": touched,
                  "before_sha256": before, "after_sha256": after,
                  "selected_source_sha256": selected,
                  "consumed_headers": ["rtl/common.vh"],
                  "source_budget": {"max_bytes": 1024 * 1024, "max_files": 10},
              }]}}
    return config, root, scratch


def test_reviewed_external_patch_materializes_exact_selected_closure(tmp_path: Path) -> None:
    config, root, scratch = _fixture(tmp_path)
    work = materialize_patch_config(config, root, scratch)
    try:
        assert _sha(work / "rtl/top.v") == config["preparation"]["reviewed_patches"][0]["after_sha256"]["rtl/top.v"]
        assert (work / "rtl/asic.v").is_file()
        assert not (root / "rtl/asic.v").exists()
    finally:
        shutil.rmtree(work)

    for field, mutation in (
        ("diff", lambda value: value + "\n"),
        ("after_sha256", lambda value: {**value, "rtl/top.v": "0" * 64}),
        ("selected_source_sha256", lambda value: {k: v for k, v in value.items()
                                                    if k != "rtl/common.vh"}),
        ("base_revision", lambda value: "0" * 40),
    ):
        damaged = copy.deepcopy(config)
        record = damaged["preparation"]["reviewed_patches"][0]
        record[field] = mutation(record[field])
        with pytest.raises(ValueError):
            materialize_patch_config(damaged, root, scratch)
    assert not list(scratch.iterdir())
