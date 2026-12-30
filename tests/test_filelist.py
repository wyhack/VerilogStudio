import contextlib
import io
from studio import ROOT
from studio.batch import batch
from studio.filelist import export_text
from studio.hdl import Index
from studio.project import Project
from studio.semantic import analyze
from studio.simulate import Run
from studio.storage import json_data, read_source
from tests.base import TempCase


class FileListTests(TempCase):
    def setUp(self):
        super().setUp()
        self.a = self.write(
            "工作 空间/代码/设计.v",
            """`timescale 1ns / 1ps
`include "常量.vh"
module valid_bit(
    output wire value
);


    // 验证配置头和宏
    assign value = `BIT_VALUE & `CONTROL;

endmodule
""",
            "gbk",
        )
        self.h = self.write("工作 空间/头文件 目录/常量.vh", "`define BIT_VALUE 1'b1\n", "gbk")
        self.tb = self.write(
            "工作 空间/仿真/平台.sv",
            """`timescale 1ns / 1ps
module tb_value;
    // 被测输出
    wire value;


    // 配置测试
    valid_bit u_valid_bit(
        .value (value)
    );


    // 检查输出
    initial begin
        #1;
        if (value !== 1'b1) begin
            $display("TEST_FAIL t=%0d ns", $time);
        end else begin
            $display("TEST_PASS");
        end
        $finish;
    end

endmodule
""",
        )
        self.invalid = self.write("工作 空间/unrelated.v", "module unrelated(; endmodule\n")
        self.sub = self.write("工作 空间/列表/sub.f", '+incdir+"../头文件 目录"\n../代码/设计.v\n')
        self.main = self.write(
            "工作 空间/应用 工程.f",
            """# 只编译这两个模块
-s tb_value -g2012
/* 预定义
   宏 */
+define+CONTROL=1'b1+SIMULATION // 测试
-F 列表/sub.f
仿真\\平台.sv
""",
            "gbk",
        )

    def test_parse_simulate_and_export(self):
        before = {x: x.read_bytes() for x in self.main.parent.rglob("*") if x.is_file()}
        project = Project.open(self.main)
        self.assertEqual(project.sources, [self.a, self.tb])
        self.assertNotIn(self.invalid, project.files)
        self.assertEqual(project.options.includes, ["头文件 目录"])
        self.assertEqual(project.options.defines, ["CONTROL=1'b1", "SIMULATION"])
        self.assertEqual(Index(project).scan().default_top(), "tb_value")
        self.assertEqual(analyze(project, "tb_value").issues, [])
        self.assertFalse(project.config.is_file())
        r = Run(project, "tb_value", out=self.root / "runs").start()
        self.assertEqual(r.status, "passed", read_source(r.log))
        self.assertEqual(len(json_data(r.folder / "snapshot.json")["filelists"]), 2)
        self.assertEqual(before, {x: x.read_bytes() for x in self.main.parent.rglob("*") if x.is_file()})
        new = self.root / "导出 文件.f"
        new.write_text(export_text(project, new, "tb_value"), encoding="utf-8")
        other = Project.open(new)
        self.assertEqual(other.sources, project.sources)
        self.assertEqual(other.options.defines, project.options.defines)
        self.assertEqual(Run(other, "tb_value", out=self.root / "out").start().status, "passed")
        self.assertRaises(ValueError, export_text, project, self.main)

    def test_saved_overrides_and_reload(self):
        project = Project.open(self.main)
        project.options.timeout = 130
        project.save()
        self.assertEqual(json_data(project.config), {"timeout": 130})
        self.assertFalse(project.list_changed())
        self.sub.write_text(read_source(self.sub) + "-DNEW_MACRO=1\n", encoding="utf-8")
        self.assertTrue(project.list_changed())
        self.assertEqual(Run(project, "tb_value", out=self.root / "runs").start().status, "failed")
        reloaded = Project.open(self.main)
        self.assertIn("NEW_MACRO=1", reloaded.options.defines)
        self.assertEqual(reloaded.options.timeout, 130)
        self.assertFalse(reloaded.list_changed())

    def test_invalid_entries_are_not_ignored(self):
        row = self.write("bad.f", "-f bad.f\nmissing.v\n-invalid\n$ENV/test.v\n+incdir+empty\n")
        with self.assertRaises(ValueError) as exc:
            Project.open(row)
        for phrase in ("循环", "文件缺失", "暂不支持", "明确的本地", "目录不存在"):
            self.assertIn(phrase, str(exc.exception))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(batch(row, self.root / "err"), 2)
        self.assertFalse(json_data(self.root / "err" / "summary.json")["runs"])

    def test_top_relative_nested_and_macro_quotes(self):
        self.sub.write_text('代码/设计.v\n-DNAME="a file" -D CONTROL=0\n', encoding="utf-8")
        self.main.write_text(
            '-f 列表/sub.f\n-I"头文件 目录"\n-D CONTROL=1\n-v 仿真/平台.sv\n代码/设计.v\n', encoding="utf-8"
        )
        project = Project.open(self.main)
        self.assertEqual(project.options.defines, ['NAME="a file"', "CONTROL=1"])
        self.assertEqual(len(project.warnings), 2)
        self.assertEqual(project.sources, [self.a, self.tb])

    def test_export_demo_and_batch(self):
        from studio.project import Project

        p = Project.open(ROOT / "examples/pulse_counter")
        target = self.root / "demo.f"
        target.write_text(export_text(p, target, "tb_hold"), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = batch(target, self.root / "reports")
        self.assertEqual(code, 0)
        self.assertEqual(json_data(self.root / "reports" / "summary.json")["targets"], ["tb_hold"])
