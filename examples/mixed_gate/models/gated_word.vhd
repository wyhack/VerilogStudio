-- 四位数据门控模型，供 Verilog 顶层进行混合仿真
library ieee;
use ieee.std_logic_1164.all;

entity gated_word is
    port (
        enable   : in  std_logic;
        data_in  : in  std_logic_vector(3 downto 0);
        data_out : out std_logic_vector(3 downto 0)
    );
end entity gated_word;


architecture rtl of gated_word is
begin
    -- 使能时透传，关闭时输出全零
    data_out <= data_in when enable = '1' else (others => '0');
end architecture rtl;
