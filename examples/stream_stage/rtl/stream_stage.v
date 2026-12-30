`timescale 1ns / 1ps
// 单级流接口缓冲，可在同一拍送出旧数据并接收新数据
module stream_stage(
    // 时钟与低有效复位
    input  wire          clk,
    input  wire          rst_n,

    // 上游输入
    input  wire          s_valid,
    output wire          s_ready,
    input  wire  [7:0]   s_data,   // 无符号字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    input  wire          s_last,

    // 下游输出
    output reg           m_valid,
    input  wire          m_ready,
    output reg   [7:0]   m_data,   // 无符号字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    output reg           m_last
);


    // 空闲或下游可以接收时允许上游发送
    assign s_ready = rst_n && (!m_valid || m_ready);


    // 暂停时保持有效位、数据和帧尾标志
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            m_valid <= 1'b0;
            m_data  <= 8'h00;
            m_last  <= 1'b0;
        end else if (s_ready) begin
            m_valid <= s_valid;
            m_data  <= s_valid ? s_data : 8'h00;
            m_last  <= s_valid && s_last;
        end
    end

endmodule
