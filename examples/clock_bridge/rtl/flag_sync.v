`timescale 1ns / 1ps
// 电平同步器，仅用于保持时间足够长的单比特标志
module flag_sync(
    // 接收时钟与复位
    input  wire   clk,
    input  wire   rst_n,

    // 跨域输入与本域输出
    input  wire   flag_in,
    output wire   flag_out
);


    // 第一级仅供第二级采样
    (* ASYNC_REG = "TRUE" *) reg   first;
    (* ASYNC_REG = "TRUE" *) reg   second;


    // 用接收时钟连续采样
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            first  <= 1'b0;
            second <= 1'b0;
        end else begin
            first  <= flag_in;
            second <= first;
        end
    end


    // 只将末级值提供给接收逻辑
    assign flag_out = second;

endmodule
