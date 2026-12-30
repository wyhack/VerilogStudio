`timescale 1ns / 1ps
// 四位二进制转格雷码，供组合逻辑验证
module gray_encoder(
    // 输入与格雷码均覆盖 16 种取值
    input  wire [3:0] binary_in, // 0～15（含 15），共 16 个值，2^4=16，需要 4 位
    output wire [3:0] gray_out   // 0～15（含 15），共 16 个码，2^4=16，需要 4 位
);


    // 相邻位异或，最高位保持不变
    assign gray_out = binary_in ^ {1'b0, binary_in[3:1]};

endmodule
