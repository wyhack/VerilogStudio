`timescale 1ns / 1ps
// 双时钟单字节握手演示。两个复位必须在空闲时一起断言，并分别在本域安全释放。
// 设计假设：跨域数据在请求到达前已稳定。上板前还需约束数据延时并复核跨域时序。
module clock_bridge(
    // 发送时钟域
    input  wire          send_clk,
    input  wire          send_rst_n,
    input  wire          s_valid,
    output wire          s_ready,
    input  wire  [7:0]   s_data,     // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位

    // 接收时钟域
    input  wire          recv_clk,
    input  wire          recv_rst_n,
    output reg           m_valid,
    input  wire          m_ready,
    output reg   [7:0]   m_data      // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
);


    // 发送端锁存数据，并将请求翻转一次
    reg           request;
    reg   [7:0]   held_data;         // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    wire          ack_sync;


    // 接收端在实际取走数据后返回确认
    wire          request_sync;
    reg           ack;


    // 请求与确认相等时才允许覆盖上一笔数据
    assign s_ready = send_rst_n && (ack_sync == request);


    // 接收一笔上游传输，并在等待确认时保持数据
    always @(posedge send_clk or negedge send_rst_n) begin
        if (!send_rst_n) begin
            request   <= 1'b0;
            held_data <= 8'h00;
        end else if (s_valid && s_ready) begin
            request   <= !request;
            held_data <= s_data;
        end
    end


    // 请求跨到接收域
    flag_sync u_request_sync (
        .clk       (recv_clk    ),
        .rst_n     (recv_rst_n  ),
        .flag_in   (request     ),
        .flag_out  (request_sync)
    );


    // 输出遇到反压时保留有效位和数据，交付后才应答
    always @(posedge recv_clk or negedge recv_rst_n) begin
        if (!recv_rst_n) begin
            m_valid <= 1'b0;
            m_data  <= 8'h00;
            ack     <= 1'b0;
        end else if (m_valid) begin
            if (m_ready) begin
                m_valid <= 1'b0;
                ack     <= request_sync;
            end
        end else if (request_sync != ack) begin
            m_data  <= held_data;
            m_valid <= 1'b1;
        end
    end


    // 确认跨回发送域
    flag_sync u_ack_sync (
        .clk       (send_clk  ),
        .rst_n     (send_rst_n),
        .flag_in   (ack       ),
        .flag_out  (ack_sync  )
    );

endmodule
