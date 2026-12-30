`timescale 1ns / 1ps
// 下降沿送激励，上升沿检查传输前的信号值
module tb_stream_stage;

    // 时钟、复位和上游激励
    reg           clk;
    reg           rst_n;
    reg           s_valid;
    wire          s_ready;
    reg   [7:0]   s_data;        // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg           s_last;


    // 下游接口和故障演示开关
    reg           m_ready;
    wire          m_valid;
    wire  [7:0]   m_data;        // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    wire          m_last;
    wire          stage_valid;
    wire  [7:0]   stage_data;    // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg           flip_data;
    reg           drop_valid;
    reg           failed;


    // 流接口缓冲
    stream_stage u_stream_stage (
        .clk      (clk        ),
        .rst_n    (rst_n      ),

        .s_valid  (s_valid    ),
        .s_ready  (s_ready    ),
        .s_data   (s_data     ),
        .s_last   (s_last     ),

        .m_valid  (stage_valid),
        .m_ready  (m_ready    ),
        .m_data   (stage_data ),
        .m_last   (m_last     )
    );


    // 仅在测试平台中演示数据变化或有效位撤销
    assign m_data  = flip_data ? (stage_data ^ 8'h01) : stage_data;
    assign m_valid = stage_valid && !drop_valid;


    // 产生周期 10 ns 的时钟
    initial begin
        clk = 1'b0;
        forever #5 clk = ~clk;
    end


    // 比较独立给出的期望值，并保留首个失败时刻
    task check_beat;
        input         exp_ready;
        input         exp_valid;
        input [7:0]   exp_data;  // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
        input         exp_last;

        begin
            if ({s_ready, m_valid, m_data, m_last} !== {exp_ready, exp_valid, exp_data, exp_last}) begin
                if (!failed) begin
                    $display("TEST_FAIL t=%0d ns s_ready=%b m_valid=%b m_data=%02h m_last=%b expected=%b/%b/%02h/%b",
                             $time, s_ready, m_valid, m_data, m_last, exp_ready, exp_valid, exp_data, exp_last);
                end
                failed = 1'b1;
            end
        end
    endtask


    // 依次覆盖复位、反压、连续传输和带暂停的帧尾
    initial begin
        rst_n      = 1'b0;
        s_valid    = 1'b0;
        s_data     = 8'h00;
        s_last     = 1'b0;
        m_ready    = 1'b0;
        flip_data  = 1'b0;
        drop_valid = 1'b0;
        failed     = 1'b0;
        repeat (2) @(posedge clk);
        check_beat(1'b0, 1'b0, 8'h00, 1'b0);


        // 首字节进入缓冲，下游尚未就绪
        @(negedge clk);
        rst_n   = 1'b1;
        s_valid = 1'b1;
        s_data  = 8'h31;
        @(posedge clk);
        check_beat(1'b1, 1'b0, 8'h00, 1'b0);
        @(negedge clk);
        s_data = 8'h82;
        @(posedge clk);
        check_beat(1'b0, 1'b1, 8'h31, 1'b0);


        // 缺省保持，使用 +BREAK_HOLD 或 +BREAK_VALID 演示反压违例
        @(negedge clk);
        flip_data  = $test$plusargs("BREAK_HOLD");
        drop_valid = $test$plusargs("BREAK_VALID");
        @(posedge clk);
        check_beat(1'b0, 1'b1, 8'h31, 1'b0);


        // 连续接收前两个字节
        @(negedge clk);
        flip_data  = 1'b0;
        drop_valid = 1'b0;
        m_ready    = 1'b1;
        @(posedge clk);
        check_beat(1'b1, 1'b1, 8'h31, 1'b0);
        @(negedge clk);
        s_data = 8'he7;
        s_last = 1'b1;
        @(posedge clk);
        check_beat(1'b1, 1'b1, 8'h82, 1'b0);


        // 帧尾等待一拍后完成传输
        @(negedge clk);
        s_valid = 1'b0;
        s_last  = 1'b0;
        m_ready = 1'b0;
        @(posedge clk);
        check_beat(1'b0, 1'b1, 8'he7, 1'b1);
        @(negedge clk);
        m_ready = 1'b1;
        @(posedge clk);
        check_beat(1'b1, 1'b1, 8'he7, 1'b1);
        @(posedge clk);
        check_beat(1'b1, 1'b0, 8'h00, 1'b0);


        // 仅在九次四态比较全部相等时给出通过标记
        @(negedge clk);
        if (!failed) begin
            $display("TEST_PASS 9 checks");
        end
        $finish;
    end

endmodule
