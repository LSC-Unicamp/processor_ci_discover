// Duplicate top — core_b version of CpuCore.
// Second CpuCore declaration; both should appear as distinct candidates.
module CpuCore(
    input  wire        clk,
    output wire [31:0] pc
);

    reg [31:0] _pc;
    always @(*) _pc = _pc + 8;
    assign pc = _pc;

endmodule
