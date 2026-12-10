"""An optional initial block does not make a ported RTL core a testbench."""

from processor_discover.sources.top_selection import _structural_kind


def test_ported_core_with_initial_counter_is_not_testbench(tmp_path):
    path = tmp_path / "core.v"
    path.write_text("""
module Core(input clk, input [31:0] mem_rdata, output [31:0] mem_addr);
  Child cpu_child(.clk(clk));
`ifdef BENCH
  initial begin cycles = 0; end
`endif
endmodule
""")
    kind, evidence, _confidence = _structural_kind(
        "Core", str(path), ["Core", "Child"], {"Core": ["Child"]}, {"Core": []}
    )
    assert kind != "testbench"
    assert "simulation_constructs" not in evidence


def test_simulator_control_still_identifies_testbench(tmp_path):
    path = tmp_path / "bench.sv"
    path.write_text("""
module bench(input clk);
  Child dut(.clk(clk));
  initial begin #10; $display("done"); $finish; end
endmodule
""")
    kind, evidence, _confidence = _structural_kind(
        "bench", str(path), ["bench", "Child"], {"bench": ["Child"]}, {"bench": []}
    )
    assert kind == "testbench"
    assert "simulation_constructs" in evidence
