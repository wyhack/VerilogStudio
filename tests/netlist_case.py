"""Synthetic gate-level XSim input for checking global module binding. No vendor HDL is included."""

from pathlib import Path

MODEL = """`timescale 1ns / 1ps
// 用单输入查找表实现逻辑取反
module NAME(
    input  wire  din,
    output wire  dout
);


    // 输入为 0 时输出 1，输入为 1 时输出 0
    LUT1 #(
        .INIT (2'b01)  // 地址 0～1（含 1），共 2 项，每项 1 位，共需 2 位
    )
    u_invert (
        .I0  (din ),
        .O   (dout)
    );

endmodule
"""

GLOBAL = """
// 独立测试标识，确认展开时使用了工程中的全局模块
`ifndef GLBL
`define GLBL
`timescale 1ns / 1ps
module glbl ();

    // 模拟全局信号释放
    reg model_ready;


    // 初始为低，在 12 ns 拉高
    initial begin
        model_ready = 1'b0;
        #12;
        model_ready = 1'b1;
    end

endmodule
`endif
"""

BENCH = """`timescale 1ns / 1ps
// 串联两级反相模型，分别检查复原数据和全局模块读数
module tb_gate_pair;

    // 逻辑模型输入和输出
    reg  source_bit;
    wire inverted_bit;
    wire result_bit;


    // 第一级反相
    pair_first u_pair_first (
        .din  (source_bit  ),
        .dout (inverted_bit)
    );


    // 第二级反相后恢复原值
    pair_second u_pair_second (
        .din  (inverted_bit),
        .dout (result_bit  )
    );


    // 分别核对两个时刻的全局模块和数据
    initial begin
        source_bit = 1'b0;
        #5;
        if ({glbl.model_ready, inverted_bit, result_bit} !== 3'b010) begin
            $display("TEST_FAIL t=%0d ns early", $time);
            $finish;
        end
        source_bit = 1'b1;
        #20;
        if ({glbl.model_ready, inverted_bit, result_bit} !== 3'b101) begin
            $display("TEST_FAIL t=%0d ns late", $time);
        end else begin
            $display("TEST_PASS 2 checks");
        end
        $finish;
    end

endmodule
"""


def fixture(root: Path, guarded=True):
    root.mkdir(parents=True, exist_ok=False)
    source = GLOBAL if guarded else "\n".join(s for s in GLOBAL.splitlines() if not s.startswith("`")) + "\n"
    for name in ("pair_first", "pair_second"):
        text = MODEL.replace("NAME", name) + "\n" + source
        (root / (name + "_sim_netlist.v")).write_text(text, encoding="utf8")
    (root / "tb_gate_pair.sv").write_text(BENCH, encoding="utf-8")
    return root


DATA_BENCH = """`timescale 1ns / 1ps
// 从仿真工作目录按文件名装载两个测试字节
module tb_memory;

    // 输入数据缓冲
    reg [7:0] words [0:1]; // 地址 0～1（含 1），共 2 项，需 1 位索引。字节 0～255（含 255），共 256 个值，需 8 位


    // 使用固定期望值核对初始化数据
    initial begin
        $readmemh("sample.hex", words);
        #10;
        if (words[0] !== 8'h2a || words[1] !== 8'hc7) begin
            $display("TEST_FAIL t=%0d ns", $time);
        end else begin
            $display("TEST_PASS 2 bytes");
        end
        $finish;
    end

endmodule
"""

MAPPING = "ip/存储 模型/source.hex => sample.hex"


def data_fixture(root):
    root.mkdir(parents=True, exist_ok=False)
    path = root / "ip/存储 模型/source.hex"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"2a\nc7\n")
    (root / "tb_memory.sv").write_text(DATA_BENCH, encoding="utf8")
    return root
