// CPU core that uses the SV package — package must be compiled first.
`include "cpu_pkg.sv"

module CpuCore(
    input  wire        clk,
    input  wire [31:0] addr_in,
    output wire [31:0] addr_out
);

    import cpu_pkg::*;

    reg [31:0] _pc;
    always @(*) begin
        _pc = alu_add(addr_in, 32'h4);
    end
    assign addr_out = _pc;

endmodule
