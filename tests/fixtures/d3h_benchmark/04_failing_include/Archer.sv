module Archer(input clk, output [31:0] pc, output [31:0] instr);
  assign pc = 32'b0;
  assign instr = 32'h00000013;
endmodule
