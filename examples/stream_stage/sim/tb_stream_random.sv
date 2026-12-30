`timescale 1ns / 1ps
// 可复现的流接口压力测试，默认 256 拍，定义 LONG_RUN 时改为 4096 拍
module tb_stream_random;

    // 仿真长度由回归方案的编译宏选择
`ifdef LONG_RUN
    localparam BEATS = 4096;  // 索引 0～4095（含 4095），共 4096 拍，含循环结束值 4096 时需要 13 位
`else
    localparam BEATS = 256;   // 索引 0～255（含 255），共 256 拍，含循环结束值 256 时需要 9 位
`endif


    // 时钟、复位与上游发送端
    reg           clk;
    reg           rst_n;
    reg           s_valid;
    wire          s_ready;
    reg   [7:0]   s_data;       // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg           s_last;
    reg           accepted;


    // 下游接收端，可通过 +FLIP_DATA 注入数据故障
    reg           m_ready;
    wire          m_valid;
    wire  [7:0]   m_data;       // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    wire          m_last;
    wire  [7:0]   core_data;    // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg           inject_error;


    // 独立记分板只保存尚未送出的一个传输
    reg           occupied;
    reg   [7:0]   pending;      // 字节 0～255（含 255），共 256 个值，2^8=256，需 8 位
    reg           pending_last;
    reg   [12:0]  writes;       // 最多 4096 次写入，0～4096（含），共 4097 个值，需 13 位
    reg   [12:0]  reads;        // 最多 4096 次读出，0～4096（含），共 4097 个值，需 13 位
    reg   [12:0]  stalls;       // 最多 4096 次反压，0～4096（含），共 4097 个值，需 13 位
    reg   [12:0]  cycle;        // 0～4096（含循环结束值），共 4097 个值，需 13 位
    reg   [31:0]  seed;         // 输入 0～2147483647（含），共 2^31 个值，32 位无符号容器与激励状态一致
    reg   [31:0]  random_word;  // 状态 0～4294967295（含），共 2^32 个值，溢出回卷，需 32 位


    // 单级被测缓冲
    stream_stage u_stream_stage (
        .clk      (clk      ),
        .rst_n    (rst_n    ),

        .s_valid  (s_valid  ),
        .s_ready  (s_ready  ),
        .s_data   (s_data   ),
        .s_last   (s_last   ),

        .m_valid  (m_valid  ),
        .m_ready  (m_ready  ),
        .m_data   (core_data),
        .m_last   (m_last   )
    );


    // 仅在仿真接收侧翻转最低位，验证记分板能报告首错
    assign m_data = inject_error ? (core_data ^ 8'h01) : core_data;


    // 产生周期为 10 ns 的时钟
    initial begin
        clk = 1'b0;
        forever #5 clk = ~clk;
    end


    // 在采样沿先核对输出，再记入本拍的新输入
    task check_transfer;
        begin
            if (m_valid !== occupied || s_ready !== (!occupied || m_ready)) begin
                $display("TEST_FAIL t=%0d ns seed=%0d ready_valid", $time, seed);
                $finish;
            end

            if (occupied) begin
                if ({m_last, m_data} !== {pending_last, pending}) begin
                    $display("TEST_FAIL t=%0d ns seed=%0d got=%02h expected=%02h injected=%b",
                             $time, seed, m_data, pending, inject_error);
                    $finish;
                end

                if (m_ready) begin
                    reads    = reads + 13'd1;
                    occupied = 1'b0;
                end else begin
                    stalls = stalls + 13'd1;
                end
            end

            accepted = s_valid && s_ready;
            if (accepted) begin
                if (occupied) begin
                    $display("TEST_FAIL t=%0d ns seed=%0d overflow", $time, seed);
                    $finish;
                end

                pending      = s_data;
                pending_last = s_last;
                occupied     = 1'b1;
                writes       = writes + 13'd1;
            end
        end
    endtask


    // 下降沿改变激励，保持未被接收的输入，随机序列对同一种子可复现
    initial begin
        if (!$value$plusargs("SEED=%d", seed)) begin
            seed = 32'd7;
        end
        random_word  = seed;
        inject_error = $test$plusargs("FLIP_DATA");
        rst_n        = 1'b0;
        s_valid      = 1'b0;
        s_data       = 8'h00;
        s_last       = 1'b0;
        m_ready      = 1'b0;
        occupied     = 1'b0;
        pending      = 8'h00;
        pending_last = 1'b0;
        accepted     = 1'b0;
        writes       = 13'd0;
        reads        = 13'd0;
        stalls       = 13'd0;
        repeat (2) @(posedge clk);

        for (cycle = 13'd0; cycle < BEATS; cycle = cycle + 13'd1) begin
            @(negedge clk);
            rst_n       = 1'b1;
            random_word = random_word * 32'd1664525 + 32'd1013904223;
            m_ready     = random_word[28];
            if (accepted || !s_valid) begin
                s_valid = random_word[31] || random_word[30];
                s_data  = random_word[23:16];
                s_last  = random_word[15:13] == 3'd0;
            end
            @(posedge clk);
            check_transfer();
        end


        // 排空上游挂起的输入和缓冲中的数据，核对数量与实际覆盖的条件
        @(negedge clk);
        m_ready = 1'b1;
        if (accepted) begin
            s_valid = 1'b0;
        end
        @(posedge clk);
        check_transfer();
        @(negedge clk);
        s_valid = 1'b0;
        @(posedge clk);
        check_transfer();
        @(posedge clk);
        check_transfer();

        if (occupied || reads != writes || reads == 13'd0 || stalls == 13'd0) begin
            $display("TEST_FAIL t=%0d ns seed=%0d read=%0d write=%0d stalls=%0d",
                     $time, seed, reads, writes, stalls);
        end else begin
            $display("TEST_PASS seed=%0d cycles=%0d transfers=%0d stalls=%0d",
                     seed, BEATS, reads, stalls);
        end
        $finish;
    end

endmodule
