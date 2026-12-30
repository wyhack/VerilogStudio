"""Cross-domain structure, conservative classifications, GUI handoff and replay."""

from dataclasses import replace
import json
import os
from unittest.mock import patch
from studio import ROOT
from studio.cdc import inspect, export, command, Circuit, Write, Site
from studio.project import Project
from studio.runner import Tools, Snapshot
from studio.simulate import _steps
from studio.batch import batch
from studio.storage import read_source
from studio.ui.cdc import ClockReview
from studio.ui.dialogs import Settings
from studio.ui.files import example_directory
from studio.ui.workbench import Studio
from tests.base import TempCase
from tests.test_ui import GuiCase, until

DEMO = ROOT / "examples/clock_bridge"

SHIFT = """module shift_check(
    // 独立时钟
    input  wire   clk_a,
    input  wire   clk_b,
    input  wire   valid_in,

    // 同步标志
    output wire   valid_out
);


    // 发送域标志及两级同步移位寄存器
    reg         tx;
    (* ASYNC_REG = "TRUE" *) reg [1:0] sync;   // 两级编号 0～1（含 1），共两个标志位，每级占 1 位，合计 2 位
    wire        combined;


    // 组合穿越的测试路径
    assign combined = tx && valid_in;


    // 发送时钟域寄存
    always @(posedge clk_a) begin
        tx <= valid_in;
    end


    // 接收时钟域逐级同步
    always @(posedge clk_b) begin
        sync <= {sync[0], tx};
    end


    // 使用末级采样
    assign valid_out = sync[1];

endmodule
"""


class ClockTests(TempCase):
    def test_bridge_and_simulator(self):
        p = Project.open(DEMO)
        r = inspect(p, "clock_bridge")
        self.assertEqual((r.instances, r.registers, r.high, r.cross), (3, 9, 1, 3))
        self.assertEqual(len(r.domains), 2)
        self.assertFalse(r.gaps or r.errors or r.other_errors)
        self.assertEqual([z.kind for z in r.results[:3]], ["多位数据", "同步链候选", "同步链候选"])
        self.assertTrue(all("均检测到 ASYNC_REG" in z.note for z in r.results[1:3]))
        self.assertEqual(r.results[0].width, 8)
        self.assertIn("u_request_sync", r.results[2].dst)
        self.assertIn("u_ack_sync", r.results[1].dst)
        self.assertEqual(r.results[2].source_clock, r.results[1].target_clock)
        self.assertEqual(command(DEMO, self.root / "report", "clock_bridge"), 1)
        self.assertEqual(json.loads(read_source(self.root / "report/cdc.json"))["top"], "clock_bridge")
        self.assertRaises(FileExistsError, export, self.root / "report", r)
        with patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "home")}):
            self.assertEqual(batch(DEMO, self.root / "sim", tops=["tb_clock_bridge"], backend="Icarus"), 0)
        self.assertIn("TEST_PASS bytes=64", read_source(self.root / "sim/summary.json"))

    def test_saved_and_unsaved_paths(self):
        path = self.write("p/shift.v", SHIFT)
        p = Project.open(path.parent)
        r = inspect(p, "shift_check")
        self.assertEqual((r.high, r.cross), (0, 1))
        self.assertIn("移位同步", r.results[0].note)
        self.assertEqual(
            inspect(p, "shift_check", {path: SHIFT.replace("clk_b) begin", "clk_a) begin")}).cross, 0
        )
        self.assertEqual(
            inspect(p, "shift_check", {path: SHIFT.replace("posedge clk_b", "negedge clk_a")})
            .results[0]
            .kind,
            "相反边沿",
        )
        self.assertEqual(read_source(path), SHIFT)
        self.assertRaises(InterruptedError, inspect, p, "shift_check", cancel=lambda: True)

    def test_scope_and_guarded_crossing(self):
        path = self.write("p/top.v", SHIFT)
        self.write("p/other.v", SHIFT.replace("shift_check", "other"))
        p = Project.open(path.parent)
        r = inspect(p, "shift_check")
        self.assertEqual(len(r.domains), 2)
        self.assertEqual(r.instances, 1)
        source = SHIFT.replace(
            "sync <= {sync[0], tx};", "if (combined) begin\n            sync <= 2'b11;\n        end"
        )
        r = inspect(p, "shift_check", {path: source})
        self.assertEqual(r.high, 1)
        self.assertIn("shift_check.combined", r.results[0].via)
        self.assertEqual(r.results[0].kind, "多位数据")

    def test_direct_comb_and_fanout(self):
        text = SHIFT.replace(
            '(* ASYNC_REG = "TRUE" *) reg [1:0] sync;   // 两级编号 0～1（含 1），共两个标志位，每级占 1 位，合计 2 位',
            "reg         sync;",
        )
        text = text.replace("sync[1]", "sync").replace("{sync[0], tx}", "tx")
        path = self.write("p/cross.v", text)
        p = Project.open(path.parent)
        self.assertEqual(inspect(p, "shift_check").results[0].kind, "直接采样")
        r = inspect(p, "shift_check", {path: text.replace("sync <= tx", "sync <= combined")})
        self.assertEqual(r.results[0].kind, "组合路径")
        fan = text.replace("reg         sync;", "reg         sync;\n    reg         next_stage;").replace(
            "sync <= tx;", "sync       <= tx;\n        next_stage <= sync;"
        )
        self.assertEqual(inspect(p, "shift_check", {path: fan}).results[0].kind, "首级多扇出")

    def test_unknown_and_diagnostics(self):
        path = self.write("p/static.v", "module static_obj;\nendmodule\n")
        r = inspect(Project.open(path.parent), "static_obj")
        self.assertTrue(r.gaps)
        self.assertEqual(command(path.parent, self.root / "out", "static_obj"), 3)
        self.assertEqual(command(path.parent, self.root / "no", "unknown"), 2)

    def test_multi_writer_graph(self):
        c = Circuit(Project.open(DEMO), "clock_bridge", lambda: False)
        driver = Write("a", 1, 1, Site("test.v", 7), "clk", "↑")
        alternate = replace(driver, block=2, site=Site("test.v", 10))
        c.drivers["a"] = [driver, alternate]
        c.regs["a"] = c.drivers["a"]
        c.perform()
        self.assertEqual(c.review.results[0].kind, "多处驱动")
        self.assertEqual(c.review.results[0].target.line, 10)

    def test_xpr_native_file_types(self):
        self.write("board/rtl.v", "module rtl;\nendmodule\n")
        self.write("board/modern.v", "module modern;\nendmodule\n")
        self.write("board/test.sv", "module verify;\nendmodule\n")
        file = self.write(
            "board/a.xpr",
            """<Project><FileSets><FileSet Type="DesignSrcs" Name="sources_1">
            <File Path="$PPRDIR/rtl.v"><FileInfo/></File>
            <File Path="$PPRDIR/modern.v"><FileInfo SFType="SVerilog"/></File>
            <File Path="$PPRDIR/test.sv"><FileInfo/></File></FileSet></FileSets></Project>""",
        )
        p = Project.open(file)
        self.assertEqual([p.xsim_type(f) for f in p.files], ["verilog", "sv", "sv"])
        p.options.backend = "XSim"
        snap = Snapshot(p, self.root)
        snap.create("rtl", lambda: False)
        list(_steps(snap, Tools(xvlog="xvlog", xelab="xelab"), "rtl", True, lambda m: None))
        lines = read_source(self.root / "files.prj")
        self.assertEqual(lines.count("sv xil_defaultlib"), 2)
        p.options.xsim_relax=True
        cmds=list(_steps(snap,Tools(xvlog="xvlog",xelab="xelab"),"rtl",True,lambda m:None))
        self.assertTrue(all("--relax" in c[1] for c in cmds))
        p.options.xsim_dialect = "extension"
        self.assertEqual([p.xsim_type(f) for f in p.files], ["verilog", "verilog", "sv"])
        p.options.xsim_dialect = "language"
        self.assertTrue(all(p.xsim_type(f) == "sv" for f in p.files))
        p.options.xsim_dialect = "bad"
        self.assertRaises(ValueError, p.options.validate)


class ClockWindow(GuiCase):
    def test_workspace(self):
        w = self.view(Studio(example_directory(bridge=True)), 1300, 800)
        until(lambda: w.project and not w.loading, 30)
        d = self.view(ClockReview(w))
        until(lambda: not d.job, 40)
        self.assertEqual(d.grid.count(), 3)
        d.level.setCurrentIndex(2)
        self.assertEqual(d.grid.count(), 2)
        d.search.setText("u_request_sync")
        self.assertEqual(d.grid.count(), 1)
        d.go(ai=True)
        self.assertTrue(d.handoff)
        self.assertEqual(d.issue.path.name, "flag_sync.v")
        self.assertIn("ASYNC_REG", d.issue.message)
        self.assertEqual(d.result(), d.Accepted)
        s = self.view(Settings(w, w.project, w.index, 4))
        self.assertEqual(s.dialect.currentIndex(), 0)
        s.dialect.setCurrentIndex(2)
        s.apply()
        self.assertEqual(s.options.xsim_dialect, "language")
