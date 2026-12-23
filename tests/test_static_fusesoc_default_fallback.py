"""A missing manager may use only a complete plain CAPI default fileset."""

from pathlib import Path
from types import SimpleNamespace

from processor_discover.core.config_generator import (
    _static_default_after_missing_fusesoc, _static_manifest_selection,
    _validated_tool_options,
)


CORE = """CAPI=2:
name: local:test:cpu:1
filesets:
  rtl:
    files: [cpu.v]
    file_type: verilogSource
targets:
  default:
    filesets: [rtl]
parameters:
  UNUSED:
    datatype: bool
    paramtype: vlogdefine
"""


def _proposal(root: Path, manifest: str = CORE):
    (root / "cpu.v").write_text("module cpu; endmodule\n", encoding="utf-8")
    (root / "cpu.core").write_text(manifest, encoding="utf-8")
    record, _, _, _ = _static_manifest_selection(str(root), None)
    return _static_default_after_missing_fusesoc(str(root), record)


def test_plain_default_selects_exact_source_without_using_global_parameter(tmp_path):
    fallback = _proposal(tmp_path)
    assert fallback is not None
    record, plan = fallback
    assert record["source_files"] == record["effective_files"] == ["cpu.v"]
    assert record["target"] == "default"
    assert list(plan.effective_files) == ["cpu.v"]


def test_default_requiring_tool_or_dependency_cannot_bypass_manager(tmp_path):
    tool = CORE.replace("    filesets: [rtl]", "    filesets: [rtl]\n    default_tool: verilator")
    assert _proposal(tmp_path, tool) is None
    dependency = CORE.replace("    file_type: verilogSource", "    file_type: verilogSource\n    depend: [local:other:dep:1]")
    assert _proposal(tmp_path, dependency) is None


def test_missing_or_changed_source_is_not_a_static_closure(tmp_path):
    assert _proposal(tmp_path, CORE.replace("[cpu.v]", "[missing.v]")) is None
    assert _proposal(tmp_path, CORE.replace("[cpu.v]", "[cpu.v, cpu.v]")) is None


def test_fallback_neutral_options_retain_only_successfully_invoked_defines():
    candidate = SimpleNamespace(
        extra_flags=["-Wno-fatal"],
        invocations=[SimpleNamespace(command="verilator", outcome="success",
                                     argv=["verilator", "-DEN_EXCEPT", "-Wno-fatal", "cpu.v"])],
    )
    assert _validated_tool_options(candidate) == {
        "simulation": {"flags": {"verilator": ["-Wno-fatal"]}}
    }
    assert _validated_tool_options(candidate, include_invoked_defines=True) == {
        "simulation": {"defines": ["EN_EXCEPT"], "flags": {"verilator": ["-Wno-fatal"]}}
    }
