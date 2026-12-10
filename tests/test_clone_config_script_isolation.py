"""Cloned configuration hooks must not execute on the host."""

import hashlib
import json
from unittest.mock import patch

from processor_discover.core.config_generator import _clone_and_validate_repo, generate_processor_config


def test_clone_with_config_script_fails_closed(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "configs"
    scripts.mkdir(parents=True)
    marker = tmp_path / "outside"
    script = scripts / "generate.py"
    script.write_text(f"open({str(marker)!r}, 'w').write('escaped')\n")
    before = hashlib.sha256(script.read_bytes()).hexdigest()

    with patch("processor_discover.sources.file_manager.clone_repo", return_value=str(repo)):
        assert _clone_and_validate_repo("https://example.invalid/repo", "repo") == ""

    assert not marker.exists()
    assert hashlib.sha256(script.read_bytes()).hexdigest() == before


def test_blocked_clone_hook_saves_report_without_changing_published_config(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "configs"
    scripts.mkdir(parents=True)
    (scripts / "generate.py").write_text("raise RuntimeError('must not run')\n")
    output = tmp_path / "output"
    output.mkdir()
    published = output / "config.json"
    published.write_text('{"prior": true}\n')
    before = published.read_bytes()

    with patch("processor_discover.sources.file_manager.clone_repo", return_value=str(repo)):
        assert generate_processor_config(
            "https://example.invalid/repo", str(output), core_name="repo",
        ) == {}

    report = json.loads((output / "discovery" / "repo" / "report.json").read_text())
    assert published.read_bytes() == before
    assert report["output_json"] is None
    assert report["successful_candidate"] is None
    assert report["preparation_invocations"][0]["outcome"] == "blocked"
    assert report["preparation_invocations"][0]["isolation_mode"] == "blocked"
    assert report["preparation_invocations"][0]["source_files"] == ["configs/generate.py"]
