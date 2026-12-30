`timescale 1ns / 1ps
// 使能脉冲计数器，计满后回零并输出一拍进位
module pulse_counter(
    // 时钟与低有效异步复位
    input  wire       clk,
    input  wire       rst_n,

    // 计数使能与输出
    input  wire       enable,
    output reg  [2:0] count,  // 计数 0～7（含 7），共 8 个值，2^3=8，需 3 位
    output reg        carry
);


    // 使能撤销时保持计数，进位只持续一个时钟周期
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            count <= 3'd0;
            carry <= 1'b0;
        end else if (enable) begin
            if (count == 3'd7) begin
                count <= 3'd0;
                carry <= 1'b1;
            end else begin
                count <= count + 3'd1;
                carry <= 1'b0;
            end
        end else begin
            carry <= 1'b0;
        end
    end

endmodule
