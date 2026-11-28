// Simple CPU core — should rank above the testbench decoy.
module CpuCore(
    input  wire        clk,
    input  wire        rst_n,
    output wire [31:0] pc,
    output wire [31:0] instr
);

    reg [31:0] _pc;
    reg [31:0] _instr;

    always @(*) begin
        _pc = _pc + 4;
        _instr = 32'h00000013; // addi x0, x0, 0
    end

    assign pc  = _pc;
    assign instr = _instr;

endmodule
