`timescale 1ns / 1ps
// 通过 Verilog 端口验证 XSim 绑定的 VHDL 行为模型
module tb_gated_word;

    // 门控输入和输出
    reg        enable;
    reg  [3:0] data_in;   // 位索引 0～3（含 3），共 4 位，覆盖 0～15（含 15）的 16 个值
    wire [3:0] data_out;  // 与输入等宽，位索引 0～3（含 3），共 4 位


    // 例化待测实体
    gated_word u_gated_word(
        .enable   (enable  ),
        .data_in  (data_in ),
        .data_out (data_out)
    );


    // 等待信号稳定后逐位检查，保留未知和高阻状态
    task check_result;
        input [3:0] expected;  // 与输出等宽，位索引 0～3（含 3），共 4 位
        begin
            #5;
            if (data_out !== expected) begin
                $display("TEST_FAIL t=%0d ns got=%b expected=%b", $time, data_out, expected);
                $finish;
            end
        end
    endtask


    // 分别测试关闭、开启、四态透传及再次关闭
    initial begin
        enable  = 1'b0;
        data_in = 4'b1001;
        check_result(4'b0000);
        enable  = 1'b1;
        check_result(4'b1001);
        data_in = 4'b1xz1;
        check_result(4'b1xz1);
        enable  = 1'b0;
        check_result(4'b0000);
        $display("TEST_PASS 4 checks");
        $finish;
    end

endmodule
