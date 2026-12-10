"""Target closures keep required sources separate from unrelated files."""

from processor_discover.sources.target_language import classify_target_closure


def test_independent_sv_cpu_and_explicit_vhdl_target(tmp_path):
    (tmp_path / "Cpu.sv").write_text("module Cpu; endmodule\n")
    (tmp_path / "Uart.vhd").write_text("entity Uart is end entity;\n")

    cpu = classify_target_closure(tmp_path, "cpu", ["Cpu.sv"],
                                  independent_files=["Uart.vhd"])
    uart = classify_target_closure(tmp_path, "uart", ["Uart.vhd"],
                                   independent_files=["Cpu.sv"],
                                   explicit_language="vhd")
    assert cpu.status == uart.status == "ready"
    assert cpu.closure.files == ("Cpu.sv",)
    assert uart.closure.files == ("Uart.vhd",)
    assert cpu.independent_files == ("Uart.vhd",)
    assert uart.independent_files == ("Cpu.sv",)


def test_explicit_sv_cannot_drop_required_vhdl_from_mixed_target(tmp_path):
    for name in ("Cpu.sv", "Uart.vhd", "Alu.v"):
        (tmp_path / name).write_text("source\n")
    required = ("Cpu.sv", "Uart.vhd", "Alu.v")
    result = classify_target_closure(tmp_path, "soc", required, explicit_language="sv")
    assert result.status == "unsupported_mixed_language"
    assert result.closure is None
    assert result.unsupported_mixed.required_files == required
    assert result.unsupported_mixed.required_sv_files == ("Cpu.sv", "Alu.v")
    assert result.unsupported_mixed.required_vhd_files == ("Uart.vhd",)
    assert "combined" in result.unsupported_mixed.missing_capability


def test_invalid_or_unknown_required_path_fails_closed(tmp_path):
    (tmp_path / "Cpu.sv").write_text("module Cpu; endmodule\n")
    (tmp_path / "recipe.scala").write_text("class Cpu\n")
    for files in (("Cpu.sv", "../outside.vhd"),
                  ("Cpu.sv", "missing.vhd"),
                  ("Cpu.sv", "recipe.scala")):
        result = classify_target_closure(tmp_path, "cpu", files)
        assert result.status == "unsupported"
        assert result.closure is None
        assert result.diagnostics


def test_explicit_language_mismatch_does_not_relabel_target(tmp_path):
    (tmp_path / "Uart.vhd").write_text("entity Uart is end entity;\n")
    result = classify_target_closure(tmp_path, "uart", ["Uart.vhd"],
                                     explicit_language="sv")
    assert result.status == "unsupported"
    assert result.closure is None
