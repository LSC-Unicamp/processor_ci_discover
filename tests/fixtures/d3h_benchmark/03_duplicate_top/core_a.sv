// Duplicate top — core_a version of CpuCore.
// Both files declare CpuCore; Discover should keep both declarations distinct.
module CpuCore(
    input  wire        clk,
    output wire [31:0] pc
);

    reg [31:0] _pc;
    always @(*) _pc = _pc + 4;
    assign pc = _pc;

endmodule
