"""Focused boundary checks for the preparation Bubblewrap command builder."""

import shutil
import subprocess

import pytest

from processor_discover.core.preparation_isolation import (
    IsolationUnavailable,
    build_preparation_sandbox_argv,
)


def _roots(tmp_path):
    roots = [tmp_path / name for name in ("repo", "config", "scratch")]
    for root in roots:
        root.mkdir()
    return roots


def test_scratch_writable_checkout_and_config_read_only(tmp_path):
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("Bubblewrap is unavailable")
    repo, config, scratch = _roots(tmp_path)
    (repo / "protected").write_text("repo")
    (config / "protected").write_text("config")
    inner = [
        "/bin/sh", "-c",
        f"echo ok > {scratch}/created; "
        f"echo bad > {repo}/created 2>/dev/null; "
        f"echo bad > {config}/created 2>/dev/null; "
        f"test ! -e {repo}/created && test ! -e {config}/created",
    ]
    argv = build_preparation_sandbox_argv(inner, repo, config, scratch)
    assert argv == [
        bwrap, "--die-with-parent", "--unshare-user", "--unshare-pid",
        "--unshare-net", "--ro-bind", "/", "/", "--bind",
        str(scratch.resolve()), str(scratch.resolve()), "--chdir",
        str(scratch.resolve()), "--", *inner,
    ]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if result.returncode != 0 and "Operation not permitted" in result.stderr:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 0, result.stderr
    assert (scratch / "created").read_text().strip() == "ok"
    assert (repo / "protected").read_text() == "repo"
    assert (config / "protected").read_text() == "config"
    assert not (repo / "created").exists()
    assert not (config / "created").exists()


def test_rejects_invalid_command_and_overlapping_scratch(tmp_path):
    repo, config, scratch = _roots(tmp_path)
    for bad_argv in ([], "/bin/true", ["/bin/echo", "bad\x00arg"]):
        with pytest.raises(ValueError):
            build_preparation_sandbox_argv(bad_argv, repo, config, scratch)
    nested = repo / "scratch"
    nested.mkdir()
    with pytest.raises(ValueError, match="scratch_root"):
        build_preparation_sandbox_argv(["/bin/true"], repo, config, nested)
    with pytest.raises(ValueError, match="scratch_root"):
        build_preparation_sandbox_argv(["/bin/true"], repo, config, tmp_path)
    config_nested = config / "scratch"
    config_nested.mkdir()
    with pytest.raises(ValueError, match="scratch_root"):
        build_preparation_sandbox_argv(["/bin/true"], repo, config, config_nested)


def test_missing_backend_fails_closed(tmp_path):
    repo, config, scratch = _roots(tmp_path)
    with pytest.raises(IsolationUnavailable):
        build_preparation_sandbox_argv(
            ["/bin/true"], repo, config, scratch,
            bwrap_path=str(tmp_path / "missing-bwrap"),
        )
