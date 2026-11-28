// Testbench decoy — instantiates CpuCore, should rank below it.
// The structural kind classifier should mark this as testbench.
module TestBench;

    reg clk;
    reg rst_n;
    wire [31:0] cpu_pc;
    wire [31:0] cpu_instr;

    CpuCore dut (
        .clk(clk),
        .rst_n(rst_n),
        .pc(cpu_pc),
        .instr(cpu_instr)
    );

    initial begin
        clk = 0;
        rst_n = 0;
        #10 rst_n = 1;
        #100 $display("TestBench done");
        $finish;
    end

    always #5 clk = ~clk;

endmodule
