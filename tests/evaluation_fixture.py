"""Small release-shaped corpus for evaluator workflow tests."""

import json
from pathlib import Path
import subprocess


def release_bench(root: Path, selected: dict[str, dict]) -> Path:
    """Create a 202-key inventory with Git checkouts only for selected cases."""
    keys = [f"case{i}" for i in range(202)]
    config_dir = root / "config" / "cores"
    config_dir.mkdir(parents=True)
    (root / "config" / "release-selection-v1.3.json").write_text(
        json.dumps({"config_keys": keys}))
    for key in keys:
        config = {"folder": key, "top_module": "Top", "files": ["rtl/Top.v"]}
        config.update(selected.get(key, {}))
        (config_dir / f"{key}.json").write_text(json.dumps(config))
    for folder in {selected[key].get("folder", key) for key in selected}:
        source = root / "cores" / folder
        source.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        subprocess.run(["git", "-C", str(source), "config", "user.email",
                        "test@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(source), "config", "user.name", "Test"], check=True)
        authored = {entry if isinstance(entry, str) else entry["file"]
                    for key, config in selected.items()
                    if config.get("folder", key) == folder
                    for entry in config.get("source_files", [])}
        for path in authored:
            file = source / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("// synthetic source\n")
        (source / "README").write_text("synthetic fixture\n")
        subprocess.run(["git", "-C", str(source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(source), "commit", "-qm", "fixture"], check=True)
    return root
