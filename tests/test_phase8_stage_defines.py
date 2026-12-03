"""Focused Phase 8C projection and one bounded compiler check."""

from dataclasses import replace
import shutil
import subprocess

import pytest

from processor_discover.core.phase7_catalog_parameters import adapt_ledger
from processor_discover.core.phase8_bindings import classify_unbound
from processor_discover.core.phase8_stage_defines import project_stage_defines


@pytest.fixture(scope="module")
def evidence():
    catalog = adapt_ledger()
    return catalog.parameters, classify_unbound(catalog).rows


def project(evidence, family, selected, *, parameters=None, rows=None):
    return project_stage_defines(
        family=family, selected_values=selected,
        catalog_parameters=evidence[0] if parameters is None else parameters,
        binding_rows=evidence[1] if rows is None else rows,
    )


def test_typed_values_and_catalog_order(evidence):
    result = project(evidence, "darkriscv", {"__UARTSPEED__": 115200, "__BIG__": True})
    assert result.explicit_defines == ("__BIG__", "__UARTSPEED__=115200")
    assert result.handled_names == ("__BIG__", "__UARTSPEED__")
    false = project(evidence, "darkriscv", {"__BIG__": False, "__UARTSPEED__": 0})
    assert false.explicit_defines == ("__UARTSPEED__=0",)
    assert false.handled_names == ("__BIG__", "__UARTSPEED__")
    assert project(evidence, "grande-risco-5", {"ENABLE_FPU": True}).explicit_defines == ("ENABLE_FPU",)


@pytest.mark.parametrize("selected", [
    {"__BIG__": 1}, {"__BIG__": "true"}, {"__UARTSPEED__": True},
    {"__UARTSPEED__": "115200"}, {"__UARTSPEED__": 1.5},
])
def test_rejects_unsupported_scalar_encoding(evidence, selected):
    with pytest.raises(ValueError, match="unsupported scalar encoding"):
        project(evidence, "darkriscv", selected)


def test_unknown_and_unapproved_rows_never_fall_back(evidence):
    with pytest.raises(ValueError, match="unknown catalog selection"):
        project(evidence, "darkriscv", {"NO_SUCH_MACRO": True})
    with pytest.raises(ValueError, match="unapproved stage define"):
        project(evidence, "darkriscv", {"__THREADS__": True})
    with pytest.raises(ValueError, match="unapproved stage define"):
        project(evidence, "darkriscv", {"CPTR": True})


def test_rejects_changed_stage_target_and_hdl_conflict(evidence):
    rows = list(evidence[1])
    index = next(i for i, row in enumerate(rows) if row.name == "__BIG__")
    rows[index] = replace(rows[index], binding={**rows[index].binding, "target": "INJECTED"})
    with pytest.raises(ValueError, match="invalid reviewed simulation binding"):
        project(evidence, "darkriscv", {"__BIG__": True}, rows=rows)
    rows[index] = replace(rows[index], binding={**rows[index].binding, "stage": "synthesis"})
    with pytest.raises(ValueError, match="invalid reviewed simulation binding"):
        project(evidence, "darkriscv", {"__BIG__": True}, rows=rows)
    rows[index] = replace(rows[index], binding={**rows[index].binding, "target": "BAD-NAME"})
    with pytest.raises(ValueError, match="invalid define"):
        project(evidence, "darkriscv", {"__BIG__": True}, rows=rows)
    parameters = list(evidence[0])
    index = next(i for i, row in enumerate(parameters) if row.parameter == "__BIG__")
    parameters[index] = replace(parameters[index], binding_kind="verilog_top_param")
    with pytest.raises(ValueError, match="conflicting HDL"):
        project(evidence, "darkriscv", {"__BIG__": True}, parameters=parameters)


def test_duplicate_catalog_or_binding_rows_are_rejected(evidence):
    param = next(row for row in evidence[0] if row.parameter == "__BIG__")
    binding = next(row for row in evidence[1] if row.name == "__BIG__")
    with pytest.raises(ValueError, match="duplicate catalog name"):
        project(evidence, "darkriscv", {"__BIG__": True}, parameters=(*evidence[0], param))
    with pytest.raises(ValueError, match="duplicate binding name"):
        project(evidence, "darkriscv", {"__BIG__": True}, rows=(*evidence[1], binding))
    rows = list(evidence[1])
    index = next(i for i, row in enumerate(rows) if row.name == "__UARTSPEED__")
    rows[index] = replace(rows[index], binding={**rows[index].binding, "target": "__BIG__"})
    with pytest.raises(ValueError, match="duplicate macro target"):
        project(evidence, "darkriscv", {"__BIG__": True, "__UARTSPEED__": 115200}, rows=rows)


@pytest.mark.skipif(shutil.which("verilator") is None, reason="Verilator unavailable")
def test_real_verilator_receives_tokens_and_resolves_conditionals(evidence, tmp_path):
    selected = project(evidence, "darkriscv", {"__UARTSPEED__": 115200, "__BIG__": True})
    source = tmp_path / "stage.sv"
    source.write_text(
        "module stage;\n"
        "`ifndef __BIG__\n  missing_big u_big();\n`endif\n"
        "`ifndef __UARTSPEED__\n  missing_speed u_speed();\n`else\n"
        "if (`__UARTSPEED__ != 115200) begin : bad_speed\n"
        "  wrong_speed u_wrong();\nend\n`endif\n"
        "endmodule\n"
    )
    argv = ["verilator", "--lint-only", "--top-module", "stage",
            *(f"-D{token}" for token in selected.explicit_defines), str(source)]
    assert "-D__BIG__" in argv and "-D__UARTSPEED__=115200" in argv
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
