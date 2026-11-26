"""Real FuseSoC 2.4.6 setup replay / effective-input comparison fixture."""

import json
import os
import shutil
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

import pytest
import yaml
import jsonschema

from processor_discover.core.config_generator import generate_processor_config

# ---------------------------------------------------------------------------
# Fixture constants
# ---------------------------------------------------------------------------

_CAPI2_CORE = (
    "CAPI=2:\n"
    "---\n"
    "name: demo:demo:0\n"
    "targets:\n"
    "  default:\n"
    "    toplevel: Top\n"
    "    default_tool: verilator\n"
    "    filesets:\n"
    "      - sources\n"
    "filesets:\n"
    "  sources:\n"
    "    file_type: systemVerilogSource\n"
    "    files:\n"
    "      - Top.sv:\n"
    "          file_type: systemVerilogSource\n"
)

# Failing Top.sv: references a child that does not exist.
_TOP_SV = "module Top; Missing child(); endmodule\n"


def _fusesoc_bin():
    """Locate the FuseSoC binary via shutil.which (respects PATH)."""
    return shutil.which("fusesoc")


def _has_fusesoc_246() -> bool:
    """Return True when a FuseSoC binary is on PATH and --version == 2.4.6."""
    path = _fusesoc_bin()
    if path is None:
        return False
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0 and result.stdout.strip() == "2.4.6"
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _has_fusesoc_246(),
    reason="FuseSoC 2.4.6 not on PATH (shutil.which) or --version != 2.4.6",
)


def test_fusesoc_real_replay_across_two_roots():
    """Two identical demo.core + failing Top.sv repos produce matching
    reports; replaying the second report's normalised argv against a live
    FuseSoC 2.4.6 binary yields an EDAM whose HDL sources match the
    original .fusesoc_flist."""

    with tempfile.TemporaryDirectory() as tmp_root:
        repo_a = Path(tmp_root) / "repo_alpha"
        repo_b = Path(tmp_root) / "repo_beta"
        for repo in (repo_a, repo_b):
            repo.mkdir(parents=True)
            (repo / "demo.core").write_text(_CAPI2_CORE, encoding="utf-8")
            (repo / "Top.sv").write_text(_TOP_SV, encoding="utf-8")

        out_a = Path(tmp_root) / "out_alpha"
        out_b = Path(tmp_root) / "out_beta"
        out_a.mkdir(parents=True)
        out_b.mkdir(parents=True)

        generate_processor_config(
            "https://example.invalid/demo", str(out_a),
            local_repo=str(repo_a), core_name="demo",
            top_module_override="Top", add_to_config=False, max_candidates=2,
        )
        generate_processor_config(
            "https://example.invalid/demo", str(out_b),
            local_repo=str(repo_b), core_name="demo",
            top_module_override="Top", add_to_config=False, max_candidates=2,
        )

        report_path_a = out_a / "discovery" / "demo" / "report.json"
        report_path_b = out_b / "discovery" / "demo" / "report.json"
        assert report_path_a.exists()
        assert report_path_b.exists()

        with open(report_path_a, encoding="utf-8") as fh:
            data_a = json.load(fh)
        with open(report_path_b, encoding="utf-8") as fh:
            data_b = json.load(fh)
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "report-schema-v1.json"
        jsonschema.validate(data_b, json.loads(schema_path.read_text()))

        # No canonical demo.json (failing Top produces no usable config).
        assert not (out_a / "demo.json").exists()
        assert not (out_b / "demo.json").exists()

        # One successful FuseSoC prep invocation per root.
        prep_a = data_a["preparation_invocations"]
        prep_b = data_b["preparation_invocations"]
        assert len(prep_a) == 1 and len(prep_b) == 1
        assert prep_a[0]["outcome"] == "success"
        assert prep_b[0]["outcome"] == "success"

        # Exact argv differs; replay_argv identical.
        argv_a, argv_b = prep_a[0]["argv"], prep_b[0]["argv"]
        assert len(argv_a) == 11 and len(argv_b) == 11
        assert argv_a[argv_a.index("--cores-root") + 1] != argv_b[argv_b.index("--cores-root") + 1]
        assert argv_a[argv_a.index("--work-root") + 1] != argv_b[argv_b.index("--work-root") + 1]
        assert prep_a[0]["replay_argv"] == prep_b[0]["replay_argv"]
        assert prep_b[0]["replay_argv"] == [
            "fusesoc", "--cores-root", ".", "run", "--setup", "--no-export",
            "--work-root", "__WORKDIR__", "--target", "default", "demo:demo:0",
        ]
        assert prep_a[0]["replay_fingerprint"] == prep_b[0]["replay_fingerprint"]
        assert prep_a[0]["invocation_id"] == prep_b[0]["invocation_id"]

        # Provenance includes both files with matching SHA-256.
        src_a = data_a["provenance"]["source_digests"]
        src_b = data_b["provenance"]["source_digests"]
        assert "demo.core" in src_a and "Top.sv" in src_a
        assert src_a == src_b
        expected_sha = sha256(_TOP_SV.encode("utf-8")).hexdigest()
        assert src_a["Top.sv"] == expected_sha

        # .fusesoc_flist exists and resolves to Top.sv.
        flist_b = repo_b / ".fusesoc_flist"
        assert flist_b.exists()
        flist_lines = [l for l in flist_b.read_text().strip().splitlines() if l.strip()]
        assert prep_b[0]["artifact_digests"][".fusesoc_flist"] == sha256(flist_b.read_bytes()).hexdigest()

        assert data_a["candidates"] and data_b["candidates"]
        assert [c["candidate_id"] for c in data_a["candidates"]] == [
            c["candidate_id"] for c in data_b["candidates"]
        ]
        assert [c["files"] for c in data_a["candidates"]] == [
            c["files"] for c in data_b["candidates"]
        ]

        # ---- Replay against live FuseSoC ----
        fresh_work = str(Path(tmp_root) / "replay_work")
        Path(fresh_work).mkdir()
        replay_argv = list(prep_b[0]["replay_argv"])
        replay_argv[replay_argv.index("__WORKDIR__")] = fresh_work

        result = subprocess.run(
            replay_argv, cwd=str(repo_b), capture_output=True,
            text=True, timeout=30,
            env={**os.environ, "XDG_CACHE_HOME": os.path.join(fresh_work, "cache")},
        )
        assert result.returncode == 0, f"Replay failed: {result.stderr[:500]}"

        eda_file = list(Path(fresh_work).glob("*.eda.yml"))
        assert len(eda_file) == 1
        with open(eda_file[0]) as fh:
            edam = yaml.safe_load(fh)

        assert edam["toplevel"] == "Top"

        hdl_entries = [
            e for e in edam["files"]
            if e["file_type"] in ("verilogSource", "systemVerilogSource", "vhdlSource")
        ]

        # Ordered tuples: (repo-relative source path, file_type, SHA-256)
        repo_b_resolved = repo_b.resolve()

        def _relative_path(abs_path: str) -> str:
            return str(Path(abs_path).resolve().relative_to(repo_b_resolved))

        original_tuples = []
        for line in flist_lines:
            abs_path = Path(line.strip()).resolve()
            original_tuples.append((_relative_path(str(abs_path)), "systemVerilogSource", sha256(abs_path.read_bytes()).hexdigest()))

        replay_tuples = []
        for entry in hdl_entries:
            name = entry["name"]
            abs_name = Path(fresh_work, name).resolve() if not os.path.isabs(name) else Path(name).resolve()
            # Reject any source outside repo_b (including deleted work roots).
            abs_name.relative_to(repo_b_resolved)
            replay_tuples.append((_relative_path(str(abs_name)), entry["file_type"], sha256(abs_name.read_bytes()).hexdigest()))

        assert replay_tuples == original_tuples
