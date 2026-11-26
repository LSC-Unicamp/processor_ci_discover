"""Tests for invocation evidence capture in _try_compile_with_iterations."""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from processor_discover.lang.bluespec_manager import _try_compile_with_iterations


def _make_rel(tmp_path, names):
    """Create BSV files and return repo-relative paths."""
    rel = []
    for name in names:
        p = tmp_path / name
        p.write_text(f"module {name}() ; endmodule\n")
        rel.append(str(p.relative_to(tmp_path)))
    return rel


# ---------------------------------------------------------------------------
# 1. Success / retry — exact ordered records, legacy return compatibility
# ---------------------------------------------------------------------------

def test_success_populates_evidence_record(tmp_path):
    """One subprocess.run → one evidence dict; return tuple unchanged."""
    files = _make_rel(tmp_path, ["Top.bsv"])
    mock = MagicMock(returncode=0, stdout="ok\n", stderr="")

    evidence = []
    with patch("subprocess.run", return_value=mock):
        result = _try_compile_with_iterations(
            str(tmp_path), "Top", files[0], files, timeout=30,
            invocation_evidence=evidence,
        )

    assert isinstance(result, tuple) and len(result) == 7
    assert result[0] is True
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["outcome"] == "success"
    assert rec["exit_code"] == 0
    assert rec["input_files"] == files
    assert rec["argv"] and rec["argv"][0] == "bsc"


def test_ordered_success_then_failure_records(tmp_path):
    """Two subprocess.run calls → two evidence dicts in call order."""
    call_num = [0]

    def side(*args, **kwargs):
        call_num[0] += 1
        m = MagicMock()
        if call_num[0] == 1:
            m.returncode = 1
            m.stdout = ""; m.stderr = "error: missing P\n"
        else:
            m.returncode = 0
            m.stdout = "ok\n"; m.stderr = ""
        return m

    evidence = []
    with (
        patch("subprocess.run", side_effect=side),
        patch(
            "processor_discover.lang.bluespec_manager.parse_bsc_errors",
            return_value={
                "packages": ["P"], "types": [], "variables": [],
                "macros": [], "includes": [],
            },
        ),
        patch(
            "processor_discover.lang.bluespec_manager.find_bsv_package_file",
            side_effect=lambda d, p, f: "pkg_dir",
        ),
    ):
        _try_compile_with_iterations(
            str(tmp_path), "Top", "Top.bsv", ["Top.bsv"], timeout=30,
            invocation_evidence=evidence,
        )

    assert len(evidence) == 2
    assert evidence[0]["outcome"] == "failure"
    assert evidence[1]["outcome"] == "success"


# ---------------------------------------------------------------------------
# 2. Failed no-resolution — single failure record
# ---------------------------------------------------------------------------

def test_failed_no_resolution_records_evidence(tmp_path):
    """Non-zero exit with no resolvable deps → failure evidence."""
    mock = MagicMock(returncode=1, stdout="", stderr="error: missing Foo\n")

    evidence = []
    with patch("subprocess.run", return_value=mock):
        ok, *_ = _try_compile_with_iterations(
            str(tmp_path), "Top", "Top.bsv", ["Top.bsv"], timeout=30,
            invocation_evidence=evidence,
        )

    assert ok is False
    assert len(evidence) == 1
    rec = evidence[0]
    assert rec["outcome"] == "failure"
    assert "resolvable" in rec["reason"].lower()


# ---------------------------------------------------------------------------
# 3. Byte-valued timeout partials — safe decode
# ---------------------------------------------------------------------------

def test_timeout_byte_valued_partial_output(tmp_path):
    """TimeoutExpired stdout/stderr may be bytes; must decode safely."""
    err = subprocess.TimeoutExpired(cmd="bsc", timeout=30)
    err.stdout = b"out-\xc3\xb0\n"  # valid UTF-8 unicode
    err.stderr = b"err-\xff\xfe\n"  # invalid UTF-8 → replacement

    evidence = []
    with patch("subprocess.run", side_effect=err):
        _try_compile_with_iterations(
            str(tmp_path), "Top", "Top.bsv", ["Top.bsv"], timeout=30,
            invocation_evidence=evidence,
        )

    rec = evidence[0]
    assert rec["outcome"] == "timeout"
    assert rec["exit_code"] is None
    assert "out-" in rec["raw_log"]
    assert "err-" in rec["raw_log"]
    assert "\ufffd" in rec["raw_log"]  # replacement for invalid bytes


# ---------------------------------------------------------------------------
# 4. Unavailable — absolute-to-relative normalised ordered inputs
# ---------------------------------------------------------------------------

def test_unavailable_absolute_to_relative_ordered(tmp_path):
    """FileNotFoundError evidence carries ordered, normalised relative paths."""
    files = _make_rel(tmp_path, ["A.bsv", "B.bsv", "C.bsv"])
    abs_files = [str(tmp_path / f) for f in files]

    evidence = []

    def raise_not_found(*a, **kw):
        raise FileNotFoundError("bsc: not found")

    with patch("subprocess.run", side_effect=raise_not_found):
        _try_compile_with_iterations(
            str(tmp_path), "Top", abs_files[0], abs_files, timeout=30,
            invocation_evidence=evidence,
        )

    rec = evidence[0]
    assert rec["outcome"] == "unavailable"
    assert rec["input_files"] == files
    for f in files:
        assert not os.path.isabs(f)
    assert "bsc not found" in rec["reason"]


# ---------------------------------------------------------------------------
# 5. Legacy no-sink — return compatibility when no evidence list provided
# ---------------------------------------------------------------------------

def test_legacy_no_sink_return_compatibility(tmp_path):
    """Omitting invocation_evidence must return same 7-tuple, no errors."""
    mock = MagicMock(returncode=0, stdout="", stderr="")

    with patch("subprocess.run", return_value=mock):
        result = _try_compile_with_iterations(
            str(tmp_path), "Top", "Top.bsv", ["Top.bsv"], timeout=30,
        )
        assert isinstance(result, tuple) and len(result) == 7 and result[0] is True

        result = _try_compile_with_iterations(
            str(tmp_path), "Top", "Top.bsv", ["Top.bsv"], timeout=30,
            invocation_evidence=None,
        )
        assert isinstance(result, tuple) and len(result) == 7 and result[0] is True
