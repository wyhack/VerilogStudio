`timescale 1ns / 1ps
// 独立回归项，验证暂停时不会重复产生进位
module tb_hold;

    // 输入激励
    reg        clk;
    reg        rst_n;
    reg        enable;


    // 输出信号
    wire [2:0] count;  // 0～7（含 7）共 8 个值，2^3=8，需 3 位
    wire       carry;


    // 例化脉冲计数器
    pulse_counter u_pulse_counter(
        .clk    (clk   ),
        .rst_n  (rst_n ),
        .enable (enable),
        .count  (count ),
        .carry  (carry )
    );


    // 产生 50 MHz 时钟
    initial begin
        clk = 1'b0;
        forever #10 clk = ~clk;
    end


    // 在进位时撤销使能，下一拍后持续检查
    initial begin
        rst_n  = 1'b0;
        enable = 1'b0;
        @(negedge clk);
        rst_n  = 1'b1;
        enable = 1'b1;
        repeat (8) @(negedge clk);
        if ({carry, count} !== 4'b1000) begin
            $fatal(1, "TEST_FAIL missing rollover");
        end
        enable = 1'b0;
        repeat (5) begin
            @(negedge clk);
            if ({carry, count} !== 4'b0000) begin
                $fatal(1, "TEST_FAIL hold");
            end
        end
        $display("TEST_PASS hold");
        $finish;
    end

endmodule
