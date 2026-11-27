"""Cloned configuration hooks must not execute on the host."""

import hashlib
from unittest.mock import patch

from processor_discover.core.config_generator import _clone_and_validate_repo


def test_clone_with_config_script_fails_closed(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "configs"
    scripts.mkdir(parents=True)
    marker = tmp_path / "outside"
    script = scripts / "generate.py"
    script.write_text(f"open({str(marker)!r}, 'w').write('escaped')\n")
    before = hashlib.sha256(script.read_bytes()).hexdigest()

    with patch("processor_discover.core.file_manager.clone_repo", return_value=str(repo)):
        assert _clone_and_validate_repo("https://example.invalid/repo", "repo") == ""

    assert not marker.exists()
    assert hashlib.sha256(script.read_bytes()).hexdigest() == before
