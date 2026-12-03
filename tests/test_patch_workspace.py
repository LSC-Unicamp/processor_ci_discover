"""D6-B disposable patch application boundary."""

import hashlib
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from processor_discover.core.patch_workspace import apply_pinned_patch, source_tree_digest


DIFF = """diff --git a/rtl/top.sv b/rtl/top.sv
--- a/rtl/top.sv
+++ b/rtl/top.sv
@@ -1 +1 @@
-module old; endmodule
+module new; endmodule
"""


def setup(tmp_path):
    source = tmp_path / "source"
    scratch = tmp_path / "scratch"
    source.mkdir()
    scratch.mkdir()
    (source / "rtl").mkdir()
    original = b"module old; endmodule\n"
    (source / "rtl/top.sv").write_bytes(original)
    (source / "config.json").write_bytes(b'{"canonical": true}\n')
    manifest = {
        "rtl/top.sv": hashlib.sha256(original).hexdigest(),
        "config.json": hashlib.sha256((source / "config.json").read_bytes()).hexdigest(),
    }
    return source, scratch, "sha256:" + source_tree_digest(manifest)


def apply(source, scratch, pin, diff=DIFF, allowed=None, **caps):
    return apply_pinned_patch(
        source, pin, diff, {"rtl/top.sv"} if allowed is None else allowed, scratch,
        max_patch_bytes=caps.get("max_patch_bytes", 4096),
        max_source_bytes=caps.get("max_source_bytes", 4096),
        max_source_files=caps.get("max_source_files", 4),
        max_changed_files=caps.get("max_changed_files", 2),
    )


def test_valid_patch_isolated_and_manifested(tmp_path):
    source, scratch, pin = setup(tmp_path)
    result = apply(source, scratch, pin)
    assert result.blocked_reason is None
    assert result.workspace is not None and result.workspace.parent == scratch
    assert result.touched_paths == ("rtl/top.sv",)
    assert result.applied_diff == DIFF
    assert result.before_sha256["rtl/top.sv"] == hashlib.sha256(b"module old; endmodule\n").hexdigest()
    assert result.after_sha256["rtl/top.sv"] == hashlib.sha256(b"module new; endmodule\n").hexdigest()
    assert result.before_sha256["config.json"] == result.after_sha256["config.json"]
    assert (source / "rtl/top.sv").read_bytes() == b"module old; endmodule\n"
    assert (source / "config.json").read_bytes() == b'{"canonical": true}\n'
    shutil.rmtree(result.workspace)


def test_stale_pin_and_failed_application_leave_no_candidate(tmp_path):
    source, scratch, pin = setup(tmp_path)
    (source / "rtl/top.sv").write_bytes(b"changed\n")
    stale = apply(source, scratch, pin)
    assert stale.workspace is None and "pin mismatch" in stale.blocked_reason
    assert stale.before_sha256 and stale.after_sha256 == {}
    (source / "rtl/top.sv").write_bytes(b"module old; endmodule\n")
    bad = apply(source, scratch, pin, DIFF.replace("module old", "module absent"))
    assert bad.workspace is None and bad.blocked_reason == "git apply failed"
    assert not list(scratch.iterdir())


def test_rejects_binary_escape_scope_and_caps(tmp_path):
    source, scratch, pin = setup(tmp_path)
    cases = [
        (DIFF.replace("--- a/rtl/top.sv", "GIT binary patch\n--- a/rtl/top.sv"), {}, "unsupported"),
        (DIFF.replace("rtl/top.sv", "../outside.sv"), {"allowed": {"../outside.sv"}}, "escapes"),
        (DIFF, {"allowed": {"config.json"}}, "out-of-scope"),
        (DIFF, {"max_patch_bytes": 10}, "patch byte cap"),
        (DIFF, {"max_source_bytes": 2}, "source byte cap"),
        (DIFF, {"max_source_files": 1}, "source file-count cap"),
    ]
    for diff, kwargs, reason in cases:
        result = apply(source, scratch, pin, diff, **kwargs)
        assert result.workspace is None and reason in result.blocked_reason
    assert not list(scratch.iterdir())


def test_rejects_symlink_traversal_and_subprocess_failure(tmp_path):
    source, scratch, pin = setup(tmp_path)
    (source / "rtl/top.sv").unlink()
    (source / "rtl/top.sv").symlink_to(tmp_path / "outside")
    result = apply(source, scratch, pin)
    assert result.workspace is None and "symlink" in result.blocked_reason
    (source / "rtl/top.sv").unlink()
    (source / "rtl/top.sv").write_bytes(b"module old; endmodule\n")
    with patch("processor_discover.core.patch_workspace.subprocess.run", side_effect=OSError("git unavailable")):
        result = apply(source, scratch, pin)
    assert result.workspace is None and "git unavailable" in result.blocked_reason
    assert not list(scratch.iterdir())


def test_git_revision_pin_rejects_dirty_and_ignored_source(tmp_path):
    source, scratch, _ = setup(tmp_path)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "rtl/top.sv", "config.json"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "pin"], check=True)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    result = apply(source, scratch, "git:" + revision)
    assert result.blocked_reason is None
    shutil.rmtree(result.workspace)
    (source / ".gitignore").write_text("ignored.txt\n")
    subprocess.run(["git", "-C", str(source), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "ignore"], check=True)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    (source / "ignored.txt").write_text("unbound\n")
    blocked = apply(source, scratch, "git:" + revision)
    assert blocked.workspace is None and "pin mismatch" in blocked.blocked_reason
    (source / "ignored.txt").unlink()
    (source / "config.json").write_text("dirty\n")
    blocked = apply(source, scratch, "git:" + revision)
    assert blocked.workspace is None and "pin mismatch" in blocked.blocked_reason


def test_binary_source_is_blocked_without_workspace(tmp_path):
    source, scratch, _ = setup(tmp_path)
    (source / "rtl/top.sv").write_bytes(b"module old; endmodule\n\x00")
    manifest = {
        "rtl/top.sv": hashlib.sha256((source / "rtl/top.sv").read_bytes()).hexdigest(),
        "config.json": hashlib.sha256((source / "config.json").read_bytes()).hexdigest(),
    }
    result = apply(source, scratch, "sha256:" + source_tree_digest(manifest))
    assert result.workspace is None and "binary" in result.blocked_reason
    assert not list(scratch.iterdir())
