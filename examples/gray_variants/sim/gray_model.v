`timescale 1ns / 1ps
// 同名的查表行为模型，仅供仿真方案显式选择
module gray_encoder(
    // 与原模块接口一致
    input  wire [3:0] binary_in, // 0～15（含 15），共 16 个值，2^4=16，需要 4 位
    output wire [3:0] gray_out   // 0～15（含 15），共 16 个码，2^4=16，需要 4 位
);


    // 实际输入由每条用例映射到 gray.hex
    reg [3:0] gray_rom [0:15]; // 地址和码值各为 0～15（含 15），共 16 个值，2^4=16，各需 4 位


    // 从当前仿真目录读取数据
    initial begin
        $readmemh("gray.hex", gray_rom);
    end


    // 组合查表
    assign gray_out = gray_rom[binary_in];

endmodule
