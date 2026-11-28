// SV package — must be compiled before the consumer module.
// The pipeline should detect this prerequisite and compile the package first.
package cpu_pkg;

    parameter int ADDR_WIDTH = 32;
    parameter int DATA_WIDTH = 32;

    function automatic [DATA_WIDTH-1:0] alu_add(
        input [DATA_WIDTH-1:0] a,
        input [DATA_WIDTH-1:0] b
    );
        return a + b;
    endfunction

    function automatic [DATA_WIDTH-1:0] alu_and(
        input [DATA_WIDTH-1:0] a,
        input [DATA_WIDTH-1:0] b
    );
        return a & b;
    endfunction

endpackage
