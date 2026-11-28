// Failing include — references a file that does not exist.
// Expected: compilation fails with a missing-include diagnostic.
`include "missing_lib.sv"

module CpuCore(
    input  wire        clk,
    output wire [31:0] pc,
    output wire [31:0] instr
);

    reg [31:0] _pc;
    always @(*) _pc = _pc + 4;
    assign pc = _pc;
    assign instr = 32'h00000013;

endmodule
