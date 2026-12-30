from studio import ROOT
from studio.project import Project
from studio.semantic import analyze
from tests.base import TempCase


class SemanticTests(TempCase):
    def test_semantic_compile_uses_current_files(self):
        project = Project.open(ROOT / "examples/pulse_counter")
        clean = analyze(project, "tb_pulse_counter")
        self.assertEqual(clean.issues, [])
        self.assertEqual(clean.files, 2)
        self.assertEqual(clean.skipped, ["sim/tb_hold.sv"])
        tb = project.root / "sim" / "tb_pulse_counter.v"
        original = tb.read_text(encoding="utf-8")
        errors = analyze(project, "tb_pulse_counter", {tb: original.replace(".count  ", ".wrong  ")})
        bad = next(i for i in errors.issues if i.kind == "错误")
        self.assertEqual((bad.path, bad.line, bad.column), (tb, 21, 10))
        self.assertIn("端口名不存在", bad.message)
        self.assertEqual(tb.read_text(encoding="utf-8"), original)
        self.assertRaises(InterruptedError, analyze, project, "tb_pulse_counter", cancel=lambda: True)

    def test_header_and_width(self):
        header = self.write("include/cfg.vh", "`define WIDTH 8\n")
        self.write(
            "device.v",
            """`include "cfg.vh"
module device(
    input  wire [`WIDTH-1:0] data_in,
    output wire [       7:0] data_out
);


    // 检查配置位宽
    assign data_out = data_in;

endmodule
""",
        )
        p = Project.open(self.root)
        self.assertFalse(analyze(p, "device").issues)
        report = analyze(p, "device", {header: "`define WIDTH 16\n"})
        self.assertEqual(report.errors, 0)
        self.assertIn("截断", report.issues[0].message)
        self.assertIn("16", report.issues[0].message)

    def test_invalid_top_and_missing_model(self):
        self.write(
            "leaf.v",
            """module top;
    unknown_module u_unavailable(
    );
endmodule
""",
        )
        project = Project.open(self.root)
        self.assertTrue(analyze(project, "absent").errors)
        issues = analyze(project, "top").issues
        self.assertTrue(any("缺少模块" in i.message for i in issues))
