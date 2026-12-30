`timescale 1ns / 1ps
// 验证计数、暂停、进位和异步复位，采样点避开非阻塞赋值
module tb_pulse_counter;

    // 输入激励
    reg        clk;
    reg        rst_n;
    reg        enable;


    // 被测模块输出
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


    // 产生 100 MHz 时钟
    initial begin
        clk = 1'b0;
        forever #5 clk = ~clk;
    end


    // 对照期望值，任何未知态也算失败
    task check_result;
        input [2:0] expected_count;  // 0～7（含 7）共 8 个值，2^3=8，需 3 位
        input       expected_carry;
        begin
            if ((count !== expected_count) || (carry !== expected_carry)) begin
                $display("TEST_FAIL t=%0d ns count=%0d carry=%b expected=%0d/%b",
                         $time, count, carry, expected_count, expected_carry);
                $finish;
            end
        end
    endtask


    // 依次检查复位、四拍计数、暂停、进位与异步清零
    initial begin
        rst_n  = 1'b0;
        enable = 1'b0;
        #2;
        check_result(3'd0, 1'b0);
        repeat (2) @(negedge clk);
        rst_n  = 1'b1;
        enable = 1'b1;
        repeat (4) @(negedge clk);
        check_result(3'd4, 1'b0);
        enable = 1'b0;
        repeat (2) @(negedge clk);
        check_result(3'd4, 1'b0);
        enable = 1'b1;
        repeat (4) @(negedge clk);
        check_result(3'd0, 1'b1);
        @(negedge clk);
        check_result(3'd1, 1'b0);
        repeat (2) @(negedge clk);
        check_result(3'd3, 1'b0);
        #2;
        rst_n = 1'b0;
        #1;
        check_result(3'd0, 1'b0);
        @(negedge clk);
        rst_n = 1'b1;
        repeat (4) @(negedge clk);
        check_result(3'd4, 1'b0);
        $display("TEST_PASS 8 checks");
        $finish;
    end

endmodule
