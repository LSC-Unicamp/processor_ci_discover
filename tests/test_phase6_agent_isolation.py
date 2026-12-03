"""Focused checks for the separate agent proposal sandbox."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from processor_discover.core.phase6_agent_isolation import (
    AgentArtifactRejected,
    AgentIsolationUnavailable,
    build_agent_sandbox_argv,
    read_agent_artifact,
    run_agent_proposal,
)


def _roots(tmp_path):
    source = tmp_path / "source"
    scratch = tmp_path / "scratch"
    source.mkdir()
    scratch.mkdir()
    return source, scratch


def _perl_deps():
    # These are trusted test policy inputs. The production caller must pin its
    # own toolchain dependency list for the host that executes proposals.
    listing = subprocess.check_output(["ldd", "/usr/bin/perl"], text=True)
    return [Path(p) for p in re.findall(r"(/[^\s()]+)\s*\(", listing)] + [
        Path("/lib64/ld-linux-x86-64.so.2")
    ]


def test_real_perl_can_only_write_scratch_and_cannot_read_unrelated_host(tmp_path):
    if shutil.which("bwrap") is None or not Path("/usr/bin/perl").exists():
        pytest.skip("Bubblewrap or Perl unavailable")
    source, scratch = _roots(tmp_path)
    outside = tmp_path / "host_secret"
    outside.write_text("private")
    script = source / "generate.pl"
    script.write_text(
        'open my $out, ">", "/scratch/generated.txt" or die $!;\n'
        'print $out "generated\\n"; close $out;\n'
        'my $write_denied = !open(my $bad, ">", "/source/forbidden.txt");\n'
        'my $read_denied = !open(my $secret, "<", $ARGV[0]);\n'
        'print "write=$write_denied read=$read_denied\\n";\n'
        'exit(($write_denied && $read_denied) ? 0 : 3);\n'
    )
    result = run_agent_proposal(
        ["/usr/bin/perl", "/source/generate.pl", str(outside)], source, scratch,
        allowed_executable=Path("/usr/bin/perl"), runtime_files=_perl_deps(),
        timeout_seconds=5, output_limit_bytes=4096, memory_limit_bytes=512 * 1024 * 1024,
    )
    if result.outcome == "blocked" and b"Operation not permitted" in result.output:
        pytest.skip("Bubblewrap user namespaces unavailable")
    assert result.outcome == "success", result.output
    assert result.sandbox_started
    assert result.output == b"write=1 read=1\n"
    assert read_agent_artifact(scratch, "generated.txt", max_bytes=100) == b"generated\n"
    assert not (source / "forbidden.txt").exists()
    assert outside.read_text() == "private"
    assert ["--ro-bind", "/", "/"] != list(result.argv)


def test_rejects_escape_and_unallowlisted_executable(tmp_path):
    source, scratch = _roots(tmp_path)
    (source / "sub").mkdir()
    (source / "escape").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symlink"):
        build_agent_sandbox_argv(["/usr/bin/perl"], source, scratch,
                                 allowed_executable=Path("/usr/bin/perl"), runtime_files=[])
    (source / "escape").unlink()
    with pytest.raises(ValueError, match="exactly match"):
        build_agent_sandbox_argv(["/bin/sh"], source, scratch,
                                 allowed_executable=Path("/usr/bin/perl"), runtime_files=[])
    for bad in ("../escape", "sub/../escape", "/tmp"):
        with pytest.raises(ValueError):
            build_agent_sandbox_argv(["/usr/bin/perl"], source, scratch,
                                     allowed_executable=Path("/usr/bin/perl"), runtime_files=[],
                                     work_dir=bad)
    with pytest.raises(AgentArtifactRejected):
        read_agent_artifact(scratch, "../host_secret", max_bytes=100)
    (scratch / "link").symlink_to(tmp_path / "host_secret")
    with pytest.raises(AgentArtifactRejected):
        read_agent_artifact(scratch, "link", max_bytes=100)


def test_missing_or_fake_backend_fails_closed(tmp_path):
    source, scratch = _roots(tmp_path)
    with pytest.raises(AgentIsolationUnavailable):
        build_agent_sandbox_argv(["/usr/bin/perl"], source, scratch,
                                 allowed_executable=Path("/usr/bin/perl"), runtime_files=[],
                                 bwrap_path=str(tmp_path / "missing"))
    fake = tmp_path / "fake-bwrap"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    result = run_agent_proposal(["/usr/bin/perl", "-e", "print qq(host execution)"] ,
                                source, scratch, allowed_executable=Path("/usr/bin/perl"),
                                runtime_files=[], timeout_seconds=2, output_limit_bytes=100,
                                memory_limit_bytes=512 * 1024 * 1024, bwrap_path=str(fake))
    assert result.outcome == "blocked"
    assert not result.sandbox_started
    assert result.output == b""


def test_output_bound_in_real_sandbox(tmp_path):
    if shutil.which("bwrap") is None or not Path("/usr/bin/perl").exists():
        pytest.skip("Bubblewrap or Perl unavailable")
    source, scratch = _roots(tmp_path)
    result = run_agent_proposal(["/usr/bin/perl", "-e", 'print "x" x 1000000'],
                                source, scratch, allowed_executable=Path("/usr/bin/perl"),
                                runtime_files=_perl_deps(), timeout_seconds=5,
                                output_limit_bytes=100, memory_limit_bytes=512 * 1024 * 1024)
    if result.outcome == "blocked" and b"Operation not permitted" in result.output:
        pytest.skip("Bubblewrap user namespaces unavailable")
    assert result.outcome == "output_limit"
    assert result.sandbox_started
    assert len(result.output) == 100
    assert result.output_bytes_seen > 100


def test_timeout_stops_real_sandbox(tmp_path):
    if shutil.which("bwrap") is None or not Path("/usr/bin/perl").exists():
        pytest.skip("Bubblewrap or Perl unavailable")
    source, scratch = _roots(tmp_path)
    result = run_agent_proposal(["/usr/bin/perl", "-e", "sleep 30"], source, scratch,
                                allowed_executable=Path("/usr/bin/perl"),
                                runtime_files=_perl_deps(), timeout_seconds=0.2,
                                output_limit_bytes=100, memory_limit_bytes=512 * 1024 * 1024)
    if result.outcome == "blocked" and b"Operation not permitted" in result.output:
        pytest.skip("Bubblewrap user namespaces unavailable")
    assert result.outcome == "timeout"
    assert result.sandbox_started
    assert result.elapsed_seconds < 2
