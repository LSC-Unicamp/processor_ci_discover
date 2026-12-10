"""Focused boundary checks for the preparation Bubblewrap command builder."""

import hashlib
import os
import shutil
import socket
import subprocess
import sys

import pytest

from processor_discover.generation.preparation_isolation import (
    IsolationUnavailable,
    build_preparation_sandbox_argv,
    require_preparation_sandbox_runtime,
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
        "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--bind",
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
    require_preparation_sandbox_runtime(repo, config, scratch)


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


def test_literal_source_owned_noop_home_reaches_isolated_generator(tmp_path):
    if shutil.which("bwrap") is None:
        pytest.skip("Bubblewrap is unavailable")
    repo, config, scratch = _roots(tmp_path)
    declaration = scratch / "env.sh"
    declaration.write_text("export NOOP_HOME=$(pwd)\n")
    argv = build_preparation_sandbox_argv(["/usr/bin/env"], repo, config, scratch)
    result = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if result.returncode != 0 and "Operation not permitted" in result.stderr:
        pytest.skip("Bubblewrap user namespaces are unavailable")
    assert result.returncode == 0, result.stderr
    assert f"NOOP_HOME={scratch.resolve()}" in result.stdout.splitlines()

    declaration.write_text("export NOOP_HOME=$(cat /etc/passwd)\n")
    argv = build_preparation_sandbox_argv(["/usr/bin/env"], repo, config, scratch)
    assert "NOOP_HOME" not in argv
    declaration.unlink()
    declaration.symlink_to(repo / "outside")
    argv = build_preparation_sandbox_argv(["/usr/bin/env"], repo, config, scratch)
    assert "NOOP_HOME" not in argv


def test_sbt_uses_disposable_java_home_and_tmp(tmp_path):
    repo, config, scratch = _roots(tmp_path)
    argv = build_preparation_sandbox_argv(["sbt", "runMain CpuMain"], repo, config, scratch)
    assert argv[argv.index("COURSIER_CACHE") + 1] == str(scratch.resolve() / "cache/coursier/v1")
    assert argv[argv.index("JAVA_TOOL_OPTIONS") + 1] == (
        f"-Duser.home={scratch.resolve()} -Djava.io.tmpdir={scratch.resolve()} "
        "-XX:ActiveProcessorCount=2 -XX:+UseSerialGC -Xmx1g -Xss1m "
        "-XX:CompressedClassSpaceSize=64m -XX:ReservedCodeCacheSize=64m"
    )
    assert argv[-3:] == ["--", "sbt", "runMain CpuMain"]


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


def test_digest_preparation_artifact(tmp_path):
    """Digest a nested regular file and reject unsafe paths / symlinks."""
    from processor_discover.generation.preparation_isolation import (
        ArtifactRejected,
        digest_preparation_artifact,
    )

    repo, config, scratch = _roots(tmp_path)

    # Create a nested regular file with known content.
    nested = scratch / "sub" / "dir"
    nested.mkdir(parents=True)
    test_file = nested / "output.txt"
    test_file.write_text("hello sandbox artifact\n", encoding="utf-8")

    # Digest matches hashlib.sha256 on the same file.
    expected = hashlib.sha256(test_file.read_bytes()).hexdigest()
    result = digest_preparation_artifact(scratch, test_file.relative_to(scratch), max_bytes=4096)
    assert result == expected
    assert digest_preparation_artifact(
        scratch, test_file.relative_to(scratch), max_bytes=test_file.stat().st_size
    ) == expected

    # Reject absolute path.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "/tmp/evil.txt", max_bytes=4096)

    # Reject ".." escape.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "../outside/evil.txt", max_bytes=4096)

    # Reject NUL in path.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "good\x00evil.txt", max_bytes=4096)

    # Reject empty and "." paths.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "", max_bytes=4096)
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, ".", max_bytes=4096)
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "./", max_bytes=4096)

    # Reject bool max_bytes.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "sub/dir/output.txt", max_bytes=True)

    # Reject non-string/non-Path artifact_path.
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, 123, max_bytes=4096)

    # Reject a leaf symlink pointing outside scratch.
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("leaked", encoding="utf-8")
    leaf_link = nested / "link_to_outside"
    leaf_link.symlink_to(outside / "secret.txt")
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, nested.relative_to(scratch) / "link_to_outside", max_bytes=4096)

    # Reject a parent symlink pointing outside scratch.
    parent_link = scratch / "escape_link"
    parent_link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "escape_link/secret.txt", max_bytes=4096)


def test_digest_rejects_overlarge_file_and_fifo(tmp_path):
    """Reject a file over max_bytes and a FIFO without hanging."""
    from processor_discover.generation.preparation_isolation import (
        ArtifactRejected,
        digest_preparation_artifact,
    )

    repo, config, scratch = _roots(tmp_path)

    # Create a file larger than max_bytes.
    big_file = scratch / "big.bin"
    big_file.write_bytes(b"A" * 500)
    with pytest.raises(ArtifactRejected, match="exceeds"):
        digest_preparation_artifact(scratch, "big.bin", max_bytes=100)

    # Create a FIFO and verify we do NOT hang.
    fifo_path = scratch / "test_fifo"
    os.mkfifo(str(fifo_path))
    with pytest.raises(ArtifactRejected):
        digest_preparation_artifact(scratch, "test_fifo", max_bytes=4096)


def test_require_preparation_sandbox_runtime_fails_on_exit_nonzero(tmp_path):
    """A backend that exists yet returns non-zero raises IsolationUnavailable."""
    fake = tmp_path / "failing-bwrap"
    fake.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")
    fake.chmod(0o755)
    repo, config, scratch = _roots(tmp_path)
    with pytest.raises(IsolationUnavailable, match=r"exit 42"):
        require_preparation_sandbox_runtime(
            repo, config, scratch, bwrap_path=str(fake)
        )
