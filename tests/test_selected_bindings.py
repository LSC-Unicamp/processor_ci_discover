import pytest

from processor_discover.core.api import compute_candidate_id
from processor_discover.core.config_generator import generate_processor_config
from processor_discover.runners.verilator_runner import _build_verilator_cmd


def test_selected_binding_changes_id_and_preserves_command_order(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    catalog = {"parameters": [
        {"name": "WIDTH", "type": "int", "application": {"kind": "verilog_top_param", "target": "WIDTH"}},
        {"name": "PIPE", "type": "bool", "application": {"kind": "verilog_top_param", "target": "PIPE"}},
    ]}
    from processor_ci_configuration_contracts import project_selected_values
    first = project_selected_values(family="test", selected_values={"PIPE": True, "WIDTH": 8}, catalog=catalog, original_top="top")
    second = project_selected_values(family="test", selected_values={"PIPE": False, "WIDTH": 8}, catalog=catalog, original_top="top")
    ids = [compute_candidate_id("top", None, [], [], [], {}, {"selected_binding": p}) for p in (first, second)]
    assert ids[0] != ids[1]
    flags = [f"-G{k}={v}" for k, v in first["verilog_params"].items()]
    cmd = _build_verilator_cmd(str(tmp_path), [], [], "top", extra_flags=flags)
    assert cmd.index("-GPIPE=1") < cmd.index("-GWIDTH=8")


def test_invalid_selection_fails_before_repo_access(tmp_path):
    pytest.importorskip("processor_ci_configuration_contracts")
    catalog = {"parameters": [{"name": "WIDTH", "type": "int", "application": {"kind": "verilog_top_param", "target": "WIDTH"}}]}
    with pytest.raises(ValueError, match="unknown_parameter"):
        generate_processor_config("https://invalid.example/repo", str(tmp_path), local_repo=str(tmp_path / "absent"),
                                  top_module_override="top", selected_values={"UNKNOWN": 1},
                                  selection_family="test", selection_catalog=catalog)
    assert list(tmp_path.iterdir()) == []
