// Simple CPU core — known-good top-selection case.
// Expected: CpuCore is selected as top-1, compilation succeeds.
module CpuCore(
    input  wire        clk,
    input  wire        rst_n,
    input  wire [31:0] instr_addr,
    output wire [31:0] instr_data,
    output wire [31:0] mem_addr,
    output wire [31:0] mem_wdata,
    output wire        mem_we,
    input  wire [31:0] mem_rdata
);

    // Minimal fetch-decode-execute pipeline stages
    wire [31:0] pc;
    wire [31:0] fetch_data;
    wire [31:0] decode_op;
    wire [31:0] execute_result;

    // Fetch stage
    assign pc = instr_addr;
    assign fetch_data = instr_data;

    // Decode stage
    assign decode_op = fetch_data;

    // Execute stage
    assign execute_result = decode_op;

    // Output
    assign mem_addr  = execute_result;
    assign mem_wdata = execute_result;
    assign mem_we    = 1'b1;

endmodule
