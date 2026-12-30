from studio import ROOT
from studio.hdl import Index
from studio.project import Project
from studio.references import references
from tests.base import TempCase


class References(TempCase):
    def test_named_actual_and_formal(self):
        idx = Index(Project.open(ROOT / "examples/pulse_counter")).scan()
        mod = idx.modules["tb_pulse_counter"]
        rtl = idx.modules["pulse_counter"]
        self.assertEqual(idx.definition("count", mod.path, 21, 11), (rtl.path, 10))
        self.assertEqual(idx.definition("count", mod.path, 21, 18), (mod.path, 12))
        actual = references(idx, {}, mod.path, 21, 19, "count")[0]
        self.assertEqual(list(actual), [mod.path])
        self.assertEqual([v[:2] for v in actual[mod.path] if v[0] == 21], [(21, 18)])
        formal = references(idx, {}, mod.path, 21, 11, "count")[0]
        self.assertEqual(len(formal), 3)
        self.assertEqual([v[:2] for v in formal[mod.path]], [(21, 10)])
        self.assertEqual(references(idx, {}, rtl.path, 3, 11, "pulse_counter")[1], 3)

    def test_buffers_parameters_and_strings(self):
        code = """module toggler#(
    parameter ENABLE = 1'b1
)(
    input wire clk
);


    // 提示文字中的 ENABLE 不计入引用
    initial begin
        $display("ENABLE");
    end

endmodule
"""
        base = self.write("toggler.v", code)
        test = self.write("sim/tb_new.v", "module tb_new;\nendmodule\n")
        idx = Index(Project.open(self.root)).scan()
        overlay = {
            test: """module tb_new;
    reg clk;


    // 测试参数引用
    toggler#(
        .ENABLE (1'b0)
    )
    u_toggler(
        .clk (clk)
    );

endmodule
"""
        }
        hits, count, _ = references(idx, overlay, base, 2, 16, "ENABLE")
        self.assertEqual(count, 2)
        self.assertEqual(len(hits[test]), 1)
        self.assertEqual(len(hits[base]), 1)
        self.assertEqual(references(idx, overlay, test, 7, 12, "ENABLE")[0], hits)
        self.assertIsNone(references(idx, overlay, test, 7, 12, "ENABLE", lambda: True))

    def test_unicode_column_and_scoping(self):
        top = self.write(
            "main.sv",
            """module main;
    wire clk;
    leaf u_test(
        /* 中文 */ .clk (clk)
    );
endmodule
""",
        )
        leaf = self.write("leaf.v", "module leaf(input wire clk);\nendmodule\n")
        idx = Index(Project.open(self.root)).scan()
        link = idx.modules["main"].links[-1]
        self.assertEqual(link.column, top.read_text(encoding="utf-8").splitlines()[3].index(".") + 2)
        self.assertEqual(idx.definition("clk", top, 4, link.column + 1), (leaf, 1))
