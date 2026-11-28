-- VHDL entity — simple CPU core for GHDL elaboration.
-- Expected: GHDL analyzes and elaborates successfully.
library IEEE;
use IEEE.STD_LOGIC_1164.ALL;
use IEEE.NUMERIC_STD.ALL;

entity Archer is
    port (
        clk     : in  std_logic;
        rst_n   : in  std_logic;
        pc_out  : out std_logic_vector(31 downto 0)
    );
end entity Archer;

architecture rtl of Archer is
    signal pc_q : unsigned(31 downto 0) := (others => '0');
begin
    process(clk, rst_n)
    begin
        if rst_n = '0' then
            pc_q <= (others => '0');
        elsif rising_edge(clk) then
            pc_q <= pc_q + 4;
        end if;
    end process;
    pc_out <= std_logic_vector(pc_q);
end architecture rtl;
