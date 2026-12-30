`timescale 1ns / 1ps
// 用两个不等周期时钟复核顺序、数据保持与反压。RTL 仿真不包含亚稳态。
module tb_clock_bridge;

    // 发送时钟与激励
    reg           send_clk;
    reg           send_rst_n;
    reg           s_valid;
    wire          s_ready;
    reg   [7:0]   s_data;        // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg   [6:0]   send_count;    // 发送进度 0～64（含 64），共 65 个值，2^6<65≤2^7，需 7 位


    // 接收时钟与下游反压
    reg           recv_clk;
    reg           recv_rst_n;
    wire          m_valid;
    reg           m_ready;
    wire  [7:0]   m_data;        // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg   [2:0]   phase;         // 反压相位 0～7（含 7），共 8 个值，2^3=8，需 3 位


    // 检查交付顺序与暂停期间的数据稳定性
    reg   [6:0]   recv_count;    // 接收进度 0～64（含 64），共 65 个值，2^6<65≤2^7，需 7 位
    reg           stalled;
    reg           saw_stall;
    reg   [7:0]   previous;      // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    wire  [7:0]   expected;      // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位


    // 两端只传输握手成功的字节
    clock_bridge u_bridge (
        .send_clk    (send_clk  ),
        .send_rst_n  (send_rst_n),
        .s_valid     (s_valid   ),
        .s_ready     (s_ready   ),
        .s_data      (s_data    ),

        .recv_clk    (recv_clk  ),
        .recv_rst_n  (recv_rst_n),
        .m_valid     (m_valid   ),
        .m_ready     (m_ready   ),
        .m_data      (m_data    )
    );


    // 发送时钟周期 10 ns
    initial begin
        send_clk = 1'b0;
        forever #5 send_clk = ~send_clk;
    end


    // 接收时钟周期 14 ns，与发送时钟错开 1 ns
    initial begin
        recv_clk = 1'b0;
        #1;
        forever #7 recv_clk = ~recv_clk;
    end


    // 在下降沿送出字节，直到上升沿确认接收
    initial begin
        send_rst_n = 1'b0;
        send_count = 7'd0;
        s_valid    = 1'b0;
        s_data     = 8'h00;
        repeat (5) @(negedge send_clk);
        send_rst_n = 1'b1;
        while (send_count < 7'd64) begin
            @(negedge send_clk);
            s_valid = 1'b1;
            s_data  = {1'b0, send_count} ^ 8'ha5;
            @(posedge send_clk);
            if (s_ready) begin
                send_count = send_count + 7'd1;
            end
        end
        @(negedge send_clk);
        s_valid = 1'b0;
    end


    // 每八个接收时钟允许下游接收四拍
    initial begin
        recv_rst_n = 1'b0;
        m_ready    = 1'b0;
        phase      = 3'd0;
        repeat (4) @(negedge recv_clk);
        recv_rst_n = 1'b1;
        forever begin
            @(negedge recv_clk);
            m_ready = phase[2];
            phase   = phase + 3'd1;
        end
    end


    // 按接收进度独立生成期望数据
    assign expected = 8'ha5 ^ {1'b0, recv_count};


    // 接收端检查数据顺序、反压保持、重复交付和最后一笔应答
    initial begin
        recv_count = 7'd0;
        stalled    = 1'b0;
        saw_stall  = 1'b0;
        previous   = 8'h00;
        wait (recv_rst_n);
        while (recv_count < 7'd64) begin
            @(posedge recv_clk);
            if (stalled && ((m_valid !== 1'b1) || (m_data !== previous))) begin
                $display("TEST_FAIL t=%0d ns unstable during stall", $time);
                $finish;
            end
            stalled   = m_valid && !m_ready;
            saw_stall = saw_stall || stalled;
            previous  = m_data;
            if (m_valid && m_ready) begin
                if (m_data !== expected) begin
                    $display("TEST_FAIL t=%0d ns index=%0d data=%h expected=%h", $time, recv_count, m_data, expected);
                    $finish;
                end
                recv_count = recv_count + 7'd1;
            end
        end
        repeat (8) begin
            @(posedge recv_clk);
            if (m_valid !== 1'b0) begin
                $display("TEST_FAIL t=%0d ns duplicated output", $time);
                $finish;
            end
        end
        if ((send_count !== 7'd64) || (s_ready !== 1'b1) || (saw_stall !== 1'b1)) begin
            $display("TEST_FAIL t=%0d ns handshake coverage", $time);
        end else begin
            $display("TEST_PASS bytes=%0d stalls=observed", recv_count);
        end
        $finish;
    end


    // 有限时间内必须完成收发，防止丢失应答后无限等待
    initial begin
        #20000;
        $display("TEST_FAIL t=%0d ns timeout", $time);
        $finish;
    end

endmodule
