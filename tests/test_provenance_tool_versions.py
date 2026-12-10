"""Report provenance retains explicit HDL tool availability."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from processor_discover.core.api import DiscoveryReport
from processor_discover.reporting.output import collect_provenance, save_discovery_report


def test_missing_tools_are_explicit_without_version_probes(tmp_path):
    calls = []

    def run(argv, **_kwargs):
        calls.append(argv)
        assert argv[0] == "git"
        return subprocess.CompletedProcess(argv, 1, "", "")

    with patch("processor_discover.reporting.output.shutil.which", return_value=None), patch(
        "processor_discover.reporting.output.subprocess.run", side_effect=run
    ):
        provenance = collect_provenance(str(tmp_path))

    assert provenance["tool_versions"] == {
        "verilator": "unavailable", "ghdl": "unavailable"
    }
    assert all("--version" not in argv for argv in calls)


def test_version_probe_result_and_schema_valid_report(tmp_path):
    calls = []

    def run(argv, **_kwargs):
        calls.append(argv)
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 1, "", "")
        if argv[0] == "verilator":
            return subprocess.CompletedProcess(argv, 0, "\n  Verilator 5.054\n", "")
        if argv[0] == "ghdl":
            return subprocess.CompletedProcess(argv, 1, "", "probe failed")
        raise AssertionError(argv)

    with patch("processor_discover.reporting.output.shutil.which", return_value="/usr/bin/tool"), patch(
        "processor_discover.reporting.output.subprocess.run", side_effect=run
    ):
        provenance = collect_provenance(str(tmp_path))

    assert [argv for argv in calls if "--version" in argv] == [
        ["verilator", "--version"], ["ghdl", "--version"]
    ]
    assert provenance["tool_versions"] == {
        "verilator": "Verilator 5.054", "ghdl": "unavailable"
    }
    report = DiscoveryReport(repo_name="demo", provenance=provenance)
    path = save_discovery_report(report, str(tmp_path / "report"), "demo")
    assert json.loads(Path(path).read_text())["provenance"]["tool_versions"] == provenance["tool_versions"]


def test_version_uses_stderr_when_stdout_is_only_whitespace(tmp_path):
    def run(argv, **_kwargs):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, "  \n", f"{argv[0]} version on stderr\n")

    with patch("processor_discover.reporting.output.shutil.which", return_value="/usr/bin/tool"), patch(
        "processor_discover.reporting.output.subprocess.run", side_effect=run
    ):
        provenance = collect_provenance(str(tmp_path))

    assert provenance["tool_versions"] == {
        "verilator": "verilator version on stderr",
        "ghdl": "ghdl version on stderr",
    }
