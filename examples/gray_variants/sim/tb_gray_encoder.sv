`timescale 1ns / 1ps
// 穷举所有输入，并用独立的格雷码反解逻辑进行自检
module tb_gray_encoder;

    // 激励与结果
    reg  [3:0] binary_in;   // 0～15（含 15），共 16 个值，2^4=16，需要 4 位
    wire [3:0] gray_out;    // 0～15（含 15），共 16 个码，2^4=16，需要 4 位
    wire [3:0] decoded;     // 0～15（含 15），共 16 个值，2^4=16，需要 4 位
    integer    sample_index;


    // 例化硬件实现或用例选择的同名查表模型
    gray_encoder u_gray_encoder(
        .binary_in (binary_in),
        .gray_out  (gray_out )
    );


    // 异或格雷码从最高位到目标位的所有位
    assign decoded[3] = gray_out[3];
    assign decoded[2] = ^gray_out[3:2];
    assign decoded[1] = ^gray_out[3:1];
    assign decoded[0] = ^gray_out;


    // 逐个输入验证，包含未知态检查
    initial begin
        for (sample_index = 0; sample_index < 16; sample_index = sample_index + 1) begin
            binary_in = sample_index[3:0];
            #10;
            if (decoded !== binary_in) begin
                $fatal(1, "FAIL binary=%h gray=%h decoded=%h", binary_in, gray_out, decoded);
            end
        end
        $display("PASS 16 Gray code words");
        $finish;
    end

endmodule
