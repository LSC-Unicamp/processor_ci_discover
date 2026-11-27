"""Focused boundary checks for the preparation Bubblewrap command builder."""

import shutil
import socket
import subprocess
import sys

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
        str(scratch.resolve()), "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "HOME", str(scratch.resolve()),
        "--setenv", "TMPDIR", str(scratch.resolve()),
        "--setenv", "XDG_CACHE_HOME", str(scratch.resolve() / "cache"),
        "--", *inner,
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


def test_sandbox_drops_inherited_environment(tmp_path, monkeypatch):
    if shutil.which("bwrap") is None:
        pytest.skip("Bubblewrap is unavailable")
    repo, config, scratch = _roots(tmp_path)
    monkeypatch.setenv("DISCOVER_SECRET_SENTINEL", "must-not-leak")
    argv = build_preparation_sandbox_argv(["/usr/bin/env"], repo, config, scratch)
    result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if result.returncode != 0 and "Operation not permitted" in result.stderr:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 0, result.stderr
    observed = dict(line.split("=", 1) for line in result.stdout.splitlines())
    assert "DISCOVER_SECRET_SENTINEL" not in observed
    assert observed["PATH"] == "/usr/bin:/bin"
    assert observed["HOME"] == str(scratch.resolve())
    assert observed["TMPDIR"] == str(scratch.resolve())
    assert observed["XDG_CACHE_HOME"] == str(scratch.resolve() / "cache")
    assert set(observed) <= {"PATH", "HOME", "TMPDIR", "XDG_CACHE_HOME", "PWD"}


def test_sandbox_cannot_connect_to_host_loopback(tmp_path):
    if shutil.which("bwrap") is None:
        pytest.skip("Bubblewrap is unavailable")
    repo, config, scratch = _roots(tmp_path)
    script = (
        "import socket, sys\n"
        "try:\n"
        "    socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=2)\n"
        "    print('connected')\n"
        "    sys.exit(0)\n"
        "except OSError:\n"
        "    print('network denied')\n"
        "    sys.exit(7)\n"
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        port = listener.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
        inner = [sys.executable, "-c", script, str(port)]
        argv = build_preparation_sandbox_argv(inner, repo, config, scratch)
        result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if result.returncode != 0 and "Operation not permitted" in result.stderr:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 7, result.stderr
    assert result.stdout.strip() == "network denied"


def test_sandbox_cannot_write_through_scratch_symlink(tmp_path):
    if shutil.which("bwrap") is None:
        pytest.skip("Bubblewrap is unavailable")
    repo, config, scratch = _roots(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = scratch / "escape"
    link.symlink_to(outside, target_is_directory=True)
    # Prove the symlink target is host-writable before sandboxing.
    probe = link / "host_probe"
    probe.write_text("probe-data")
    assert (outside / "host_probe").read_text() == "probe-data"
    probe.unlink()
    script = (
        "from pathlib import Path\n"
        "import sys\n"
        "try:\n"
        "    Path(sys.argv[1]).write_text('escaped')\n"
        "    print('write succeeded')\n"
        "    sys.exit(0)\n"
        "except OSError:\n"
        "    print('write denied')\n"
        "    sys.exit(7)\n"
    )
    inner = [sys.executable, "-c", script, str(link / "created")]
    argv = build_preparation_sandbox_argv(inner, repo, config, scratch)
    result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if result.returncode != 0 and "Operation not permitted" in result.stderr:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 7, result.stderr
    assert result.stdout.strip() == "write denied"
    assert not (outside / "created").exists()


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
