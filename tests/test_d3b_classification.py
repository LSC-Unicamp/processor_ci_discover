"""Structural ranking evidence separates a CPU from common decoy tops."""

from processor_discover.sources.top_selection import rank_top_candidates


def test_cpu_testbench_soc_and_peripheral_kinds(tmp_path):
    declarations = {
        "Archer": "module Archer(input clk); ALU u_alu(); Fetch u_fetch(); endmodule",
        "cpu_tb": "module cpu_tb; Archer dut(); initial $display(\"run\"); endmodule",
        "SocTop": "module SocTop(input clk); Archer cpu(); UART uart(); ROM rom(); endmodule",
        "UART": "module UART(input clk); endmodule",
        "ROM": "module ROM(input clk); endmodule",
        "ALU": "module ALU(input clk); endmodule",
        "Fetch": "module Fetch(input clk); endmodule",
    }
    modules = []
    for name, source in declarations.items():
        path = tmp_path / f"{name}.sv"
        path.write_text(source)
        modules.append((name, str(path)))
    graph = {"Archer": ["ALU", "Fetch"], "cpu_tb": ["Archer"],
             "SocTop": ["Archer", "UART", "ROM"]}
    inverse = {"Archer": ["cpu_tb", "SocTop"], "ALU": ["Archer"],
               "Fetch": ["Archer"], "UART": ["SocTop"], "ROM": ["SocTop"]}
    records = []
    ranked, _ = rank_top_candidates(graph, inverse, modules=modules,
                                    ranking_records=records)
    by_name = {record["top_module"]: record for record in records}
    assert ranked[0] == "Archer"
    assert by_name["Archer"]["kind"] == "cpu_core"
    assert by_name["SocTop"]["kind"] == "soc"
    assert by_name["cpu_tb"]["kind"] == "testbench"
    assert "warning:name_kind_mismatch" in by_name["cpu_tb"]["evidence"]
    assert by_name["UART"]["kind"] == "peripheral"
    assert by_name["ALU"]["kind"] == "unknown"
    assert all(record["confidence"] in {"low", "medium"} for record in records)
    assert "cpu_tb" in ranked  # classification does not hide a valid fallback


def test_requested_unusual_top_keeps_report_kind_unknown(tmp_path):
    path = tmp_path / "unexpected.sv"
    path.write_text("module unexpected(input clk); endmodule\n")
    records = []
    rank_top_candidates({"unexpected": []}, {}, modules=[("unexpected", str(path))],
                        ranking_records=records)
    assert records[0]["kind"] == "unknown"
    assert records[0]["evidence"] == []


def test_vhdl_entity_uses_graph_structure(tmp_path):
    path = tmp_path / "Archer.vhd"
    path.write_text("""entity Archer is
  port (instr_addr : out std_logic);
end entity;
architecture rtl of Archer is
begin
  a: entity work.ALU port map();
  f: entity work.Fetch port map();
end architecture;
""")
    records = []
    rank_top_candidates({"Archer": ["ALU", "Fetch"]}, {},
                        modules=[("Archer", str(path))], ranking_records=records)
    assert records[0]["kind"] == "cpu_core"
    assert records[0]["confidence"] == "medium"
