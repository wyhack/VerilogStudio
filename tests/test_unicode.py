from pathlib import Path
from contextlib import chdir
from studio.formatting import format_instance, tokens
from studio.hdl import Index
from studio.project import Project
from studio.semantic import analyze
from studio.simulate import Run
from studio.storage import read_source
from tests.base import TempCase


class UnicodePaths(TempCase):
    def setUp(self):
        super().setUp()
        self.hdr = self.write("中文 工程/头文件/配置参数.vh", "`define FLAG 1'b1\n", "gbk")
        self.bridge = self.write("中文 工程/头文件/公共定义.vh", '`include "配置参数.vh"\n')
        self.main = self.write(
            "中文 工程/试验 模块.sv",
            """`timescale 1ns / 1ps
`include "公共定义.vh"
// 中文路径与头文件测试
module tb_unicode;

    // 定义激励
    wire valid;


    // 连接配置宏
    assign valid = `FLAG;


    // 检查配置是否生效
    initial begin
        #1;
        if (valid !== 1'b1) begin
            $display("TEST_FAIL t=%0d ns", $time);
        end else begin
            $display("TEST_PASS");
        end
        $finish;
    end

endmodule
""",
            "gbk",
        )
        self.project = Project.open(self.main.parent)

    def test_nested_include_and_auto_top(self):
        with chdir(self.main.parent):
            idx = Index(self.project).scan()
            self.assertFalse(idx.issues, idx.issues)
            self.assertEqual(idx.default_top(), "tb_unicode")
            self.assertEqual(idx.benches(), ["tb_unicode"])
            self.assertEqual(analyze(self.project, "tb_unicode").issues, [])
            r = Run(self.project, idx.default_top()).start()
            self.assertEqual(r.status, "passed", read_source(r.log))

    def test_unsaved_header_diagnostic_maps_to_real_path(self):
        report = analyze(self.project, "tb_unicode", {self.hdr: "`define FLAG 1'b1\nwire ;\n"})
        self.assertTrue(any(i.path == self.hdr and i.line == 2 for i in report.issues), report.issues)
        self.assertFalse(analyze(self.project, "tb_unicode").issues)

    def test_instance_after_chinese_include_and_comment(self):
        text = """`include "公共定义.vh"
// 注释保留，定位按 UTF-16
module tb;
    demo u_demo(
        .valid  (valid),
        .done   ()
    );
endmodule
"""
        result = format_instance(text, 4, self.main, self.project.includes)
        self.assertEqual(text[result.start : result.end], result.before)
        self.assertEqual(tokens(result.before), tokens(result.after))
        self.assertIn(".done", result.after)

    def test_invalid_include_identified(self):
        text = '`include "不存在.vh"\nmodule demo;\nendmodule\n'
        from studio.hdl import parse

        issues = parse(Path(self.main), text).issues
        self.assertTrue(any(i.path == self.main and "不存在.vh" in i.message for i in issues), issues)
