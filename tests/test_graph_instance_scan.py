"""Focused graph scanner checks for large Verilog files."""

from processor_discover.sources.graph import find_module_instances


def test_plain_parameterized_and_vhdl_component_instances():
    source = """
module top;
  Child first(.a(a));
  Child #(.WIDTH(8), .FLAG(other(1))) second(.a(a));
  Unknown unrelated(.a(a));
endmodule
component Child is
"""
    assert find_module_instances(source, ["Child"]) == ["Child", "Child", "Child"]


def test_large_generated_memory_text_does_not_require_cross_file_backtracking():
    # The old DOTALL instance regex repeatedly searched the whole generated
    # memory body for a closing instance, delaying graph construction.
    source = "module top;\n" + ("wire [31:0] mem_0 = 32'hdeadbeef;\n" * 20000)
    source += "Child instance(.a(a));\nendmodule\n"
    assert find_module_instances(source, ["Child"]) == ["Child"]


def test_malformed_parameter_lists_do_not_scan_unbounded_source():
    source = "module top;\n" + ("Child #(.W(1);\n" * 1000)
    assert find_module_instances(source, ["Child"]) == []
