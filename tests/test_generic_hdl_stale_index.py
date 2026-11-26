"""Failed generic HDL discovery invalidates only this core's legacy index entry."""

import json
from unittest.mock import patch

import pytest

from processor_discover.core.config_generator import generate_processor_config


@pytest.mark.parametrize(
    "suffix,source",
    [
        (".sv", "module CpuCore; endmodule\n"),
        (".vhd", "entity CpuCore is end entity; architecture rtl of CpuCore is begin end architecture;\n"),
    ],
)
def test_failed_generic_hdl_run_removes_only_same_core_index(tmp_path, suffix, source):
    (tmp_path / f"CpuCore{suffix}").write_text(source)
    output = tmp_path / "output"
    output.mkdir()
    canonical = output / "demo.json"
    canonical.write_text(json.dumps({"name": "demo", "is_simulable": True}))
    other = output / "other.json"
    other.write_text("other canonical\n")
    central = output / "config.json"
    central.mkdir()
    own_index = central / "demo.json"
    own_index.write_text("stale index\n")
    other_index = central / "other.json"
    other_index.write_text("other index\n")

    with patch("processor_discover.core.config_generator._handle_dependency_manager", return_value=False), patch(
        "processor_discover.core.config_generator.interactive_simulate_and_minimize",
        return_value=([], set(), "validation failed", "CpuCore", False),
    ):
        result = generate_processor_config(
            "https://example.invalid/demo", str(output), local_repo=str(tmp_path),
            core_name="demo", add_to_config=False,
        )

    assert result["is_simulable"] is False
    assert not canonical.exists()
    assert not own_index.exists()
    assert other.read_text() == "other canonical\n"
    assert other_index.read_text() == "other index\n"
    assert central.is_dir()
    report = json.loads((output / "discovery" / "demo" / "report.json").read_text())
    assert report["successful_candidate"] is None
