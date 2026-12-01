"""Phase 2E subprocess contract against the assembled Discover CLI."""

import json
import os
import subprocess
import sys
from pathlib import Path

import jsonschema
from processor_discover.core.api import UnsupportedResultVersion, negotiate_result_version


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schemas/cli-result-schema-v1.json").read_text())


def _run(repo: Path, output: Path, mode: str = "json", *extra: str, env=None):
    return subprocess.run(
        [sys.executable, "-m", "processor_discover.cli", "-u", "https://example.invalid/tiny.git",
         "-l", str(repo), "-p", str(output), "--core-name", "tiny", "--output-mode", mode,
         *extra],
        cwd=ROOT, capture_output=True, text=True, env=env, check=False,
    )


def _result(process: subprocess.CompletedProcess, status: str, code: int):
    assert process.returncode == code, process.stderr
    decoder = json.JSONDecoder()
    data, end = decoder.raw_decode(process.stdout)
    assert not process.stdout[end:].strip(), process.stdout
    jsonschema.validate(data, SCHEMA)
    assert data["status"] == status
    return data


def test_real_validated_fallback_text_and_legacy_consumer(tmp_path):
    repo, output = tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    (repo / "Top.v").write_text("module Top(); endmodule\n")

    machine = _result(_run(repo, output, "json", "-t", "MissingTop"), "validated", 0)
    assert set(machine) == set(SCHEMA["required"])
    report_path = output / "discovery/tiny/report.json"
    canonical_path = output / "tiny.json"
    assert machine["report_path"] == str(report_path)
    assert machine["canonical_config_path"] == str(canonical_path)
    assert machine["validation_level"] == "compilation_success"
    report = json.loads(report_path.read_text())
    assert report["successful_candidate"]["top_module"] == "Top"
    assert {row["property"]: row["origin"] for row in report["provenance_records"]} == {
        "march": "bootstrap_assumption", "two_memory": "bootstrap_assumption",
    }
    assert machine["selected_candidate_id"] == report["successful_candidate"]["candidate_id"]
    assert machine["diagnostic_count"] == sum(len(c["diagnostics"]) for c in report["candidates"])

    # The canonical config uses the neutral v1 shape; the report keeps the
    # flat candidate evidence and its compatibility-default provenance.
    canonical = json.loads(canonical_path.read_text())
    assert canonical["schema_version"] == "1.0.0"
    assert canonical["kind"] == "core-config"
    assert canonical["name"] == "tiny"
    assert canonical["elaboration"]["top"] == "Top"
    assert canonical["source_sets"]["files"] == ["Top.v"]
    assert "isa" not in canonical and "integration" not in canonical

    text = _run(repo, output, "text")
    assert text.returncode == 0
    assert text.stdout.splitlines() == [
        "Discovery completed: validated", f"config={canonical_path}",
        f"report={report_path}", f"candidate={machine['selected_candidate_id']}",
    ]
    assert "[LOG]" in text.stderr and "[LOG]" not in text.stdout

    legacy = _run(repo, output, "legacy")
    assert legacy.returncode == 0
    assert "Result: \n" in legacy.stdout
    assert json.loads(legacy.stdout.split("Result: \n", 1)[1])["schema_version"] == "1.0.0"


def test_real_no_success_blocked_and_stale_cleanup(tmp_path):
    repo, output = tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    source = repo / "Top.v"
    source.write_text("module Top(); endmodule\n")
    _result(_run(repo, output, "json", "-a"), "validated", 0)
    assert (output / "config.json/tiny.json").exists()

    source.write_text("module Top(); missing u(); endmodule\n")
    failed = _result(_run(repo, output, "json", "-a"), "no_success", 10)
    assert failed["canonical_config_path"] is None
    assert failed["report_path"] == str(output / "discovery/tiny/report.json")
    assert json.loads((output / "discovery/tiny/report.json").read_text())["provenance_records"] is None
    assert not (output / "tiny.json").exists()
    assert not (output / "config.json/tiny.json").exists()
    failed_text = _run(repo, output, "text")
    assert failed_text.returncode == 10
    assert failed_text.stdout.splitlines()[0] == "Discovery completed: no_success"
    assert "[WARN]" in failed_text.stderr
    assert _run(repo, output, "legacy").returncode == 1

    source.write_text("module Top(); endmodule\n")
    no_tools = os.environ.copy()
    no_tools["PATH"] = str(tmp_path / "empty-bin")
    (tmp_path / "empty-bin").mkdir()
    blocked = _result(_run(repo, output, "json", env=no_tools), "blocked", 11)
    assert blocked["canonical_config_path"] is None
    assert blocked["report_path"] == str(output / "discovery/tiny/report.json")
    assert not (output / "tiny.json").exists()
    blocked_text = _run(repo, output, "text", env=no_tools)
    assert blocked_text.returncode == 11
    assert blocked_text.stdout.splitlines()[0] == "Discovery completed: blocked"


def test_tool_failure_json_stdout_and_argparse_exit(tmp_path):
    code = (
        "from unittest.mock import patch; from processor_discover.cli import main; "
        "from processor_discover.core import config_generator; import sys; "
        "p=patch.object(config_generator, 'generate_processor_config', "
        "side_effect=RuntimeError('boom\\n' + 'x'*900)); p.start(); "
        "sys.exit(main(['-u','https://example.invalid/x.git','--output-mode','json']))"
    )
    process = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    failure = _result(process, "tool_failure", 12)
    assert failure["report_path"] is None
    assert "[ERROR] boom" in process.stderr and "Traceback" not in process.stderr
    assert len(process.stderr) <= 520

    text_code = code.replace("'json'", "'text'")
    text_failure = subprocess.run([sys.executable, "-c", text_code], cwd=ROOT, capture_output=True, text=True)
    assert text_failure.returncode == 12
    assert text_failure.stdout.strip() == "Discovery completed: tool_failure"
    assert "[ERROR] boom" in text_failure.stderr

    invalid = subprocess.run(
        [sys.executable, "-m", "processor_discover.cli", "--output-mode", "json"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert invalid.returncode == 2 and not invalid.stdout


def test_stale_report_is_not_attached_to_new_failed_run(tmp_path):
    output = tmp_path / "out"
    stale = output / "discovery/another_core/report.json"
    stale.parent.mkdir(parents=True)
    stale.write_text('{"final_status":"success"}')
    code = (
        "from unittest.mock import patch; from processor_discover.cli import main; "
        "from processor_discover.core import config_generator; import sys; "
        "p=patch.object(config_generator, 'generate_processor_config', return_value={}); p.start(); "
        f"sys.exit(main(['-u','https://example.invalid/x.git','-p',{str(output)!r},"
        "'--output-mode','json']))"
    )
    process = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    failure = _result(process, "tool_failure", 12)
    assert failure["report_path"] is None


def test_result_version_negotiation_and_schema(tmp_path):
    assert negotiate_result_version("1.0") == "1.0"
    assert negotiate_result_version("1.42") == "1.0"
    try:
        negotiate_result_version("2.0")
    except UnsupportedResultVersion:
        pass
    else:
        assert False, "unsupported major was accepted"
    for malformed in ("1", "v1.0", "1.-1", "01.0"):
        try:
            negotiate_result_version(malformed)
        except ValueError:
            pass
        else:
            assert False, malformed

    repo, output = tmp_path / "repo", tmp_path / "out"
    repo.mkdir()
    (repo / "Top.v").write_text("module Top(); endmodule\n")
    explicit = _result(_run(repo, output, "json", "--result-version", "1.9"), "validated", 0)
    assert explicit["result_schema_version"] == "1.0"
    assert explicit["report_path"] == str(output / "discovery/tiny/report.json")
    jsonschema.validate({**explicit, "future_minor_field": "okay"}, SCHEMA)

    untouched = tmp_path / "untouched"
    unsupported = _run(tmp_path / "missing-repo", untouched, "json", "--result-version", "2.0")
    rejected = _result(unsupported, "unsupported_version", 13)
    assert rejected["result_schema_version"] == "1.0"
    assert rejected["report_path"] is None and rejected["canonical_config_path"] is None
    assert not untouched.exists()
    assert "unsupported result version" in unsupported.stderr
    assert _run(repo, untouched, "text", "--result-version", "2.0").stdout.strip() == "Discovery completed: unsupported_version"
    malformed = _run(repo, untouched, "json", "--result-version", "v1")
    assert malformed.returncode == 2 and not malformed.stdout
