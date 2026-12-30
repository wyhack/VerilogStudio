import os
import threading
from unittest.mock import patch
from studio import ROOT
from studio.project import Project
from studio.runner import Tools, Snapshot, history, tool_environment, Result
from studio.hdl import Index
from studio.generate import bench
from studio.storage import read_source
from studio.simulate import Run, failure_time, _steps, record_duration
from studio.vcd import load_vcd, compare
from tests.base import TempCase


class SimulationTests(TempCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "profile")})
        env.start()
        self.addCleanup(env.stop)
        self.tools = Tools.discover()
        if not self.tools.iverilog:
            self.skipTest("Icarus installation is required")

    def sim(self, stmt, top="tb_core", timeout=10, cancel=None):
        self.write(
            "test.sv",
            f"""`timescale 1ns / 1ps
module {top};
    reg value;


    // 测试运行状态
    initial begin
        value = 1'b0;
        {stmt}
    end

endmodule
""",
        )
        p = Project.open(self.root)
        p.options.wave = False
        p.options.timeout = timeout
        return Run(p, top, cancel=cancel).start()

    def test_exit_status(self):
        self.assertEqual(self.sim('$display("TEST_PASS"); $finish;').status, "passed")
        self.assertEqual(self.sim('$display("Test finished"); $finish;').status, "complete")
        self.assertEqual(
            self.sim('$display("TEST_FAIL initial"); $display("TEST_PASS"); $finish;').status, "failed"
        )
        self.assertEqual(self.sim('$fatal(1,"unexpected");').status, "failed")
        self.assertEqual(
            self.sim('$error("bad assertion"); $display("TEST_PASS"); $finish;').status, "failed"
        )
        self.assertEqual(len(history(Project.open(self.root))), 5)

    def test_timeout(self):
        result = self.sim("forever #10 value = ~value;", timeout=1)
        self.assertEqual(result.status, "timeout")
        self.assertLess(result.elapsed, 7)

    def test_runtime_warning_keeps_self_check(self):
        result = self.sim('$warning("notice"); $display("TEST_PASS"); $finish;')
        self.assertEqual(result.status, "passed", read_source(result.log))
        self.assertTrue(
            any(
                i.kind == "警告" and "notice" in i.message and i.path == self.root / "test.sv"
                for i in result.issues
            )
        )

    def test_tool_environment(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "dummy",
                "MOONSHOT_API_KEY": "dummy",
                "ANTHROPIC_API_KEY": "dummy",
                "XILINX_VIVADO": "mytools",
            },
        ):
            env = tool_environment()
            self.assertTrue({"OPENAI_API_KEY", "MOONSHOT_API_KEY", "ANTHROPIC_API_KEY"}.isdisjoint(env))
            self.assertEqual(env["XILINX_VIVADO"], "mytools")
            self.assertEqual(os.environ["OPENAI_API_KEY"], "dummy")

    def test_first_failure_time(self):
        for raw, expected in [
            ("TEST_FAIL t=120 ns", 120000000),
            ("FATAL: problem @ 1.2 us", 1200000000),
            ("Time: 0 fs", 0),
            ("Time: 0.001 ps", 1),
            ("TEST_FAIL t=15", None),
            ("TEST_FAIL t=0.01 fs", None),
            ("timeout=20s", None),
            ("TEST_FAIL", None),
        ]:
            self.assertEqual(failure_time(raw), expected, raw)
        r = self.sim('#40; $display("TEST_FAIL t=40 ns"); #20; $display("TEST_FAIL t=60 ns"); $finish;')
        self.assertEqual(r.failure_fs, 40000000)
        self.assertEqual(history(Project.open(self.root))[0].failure_fs, r.failure_fs)
        self.assertIsNone(self.sim('$display("TEST_PASS t=40 ns"); $finish;').failure_fs)

    def test_cancel(self):
        cancel = threading.Event()
        timer = threading.Timer(0.75, cancel.set)
        timer.start()
        try:
            result = self.sim("forever #10 value = ~value;", cancel=cancel)
            self.assertEqual(result.status, "stopped")
            self.assertLess(result.elapsed, 7)
        finally:
            timer.cancel()

    def test_spaces_include_data_and_defines(self):
        d = self.root / "中文 仿真"
        a = self.write(
            "中文 仿真/设计 源码/仿真 平台.sv",
            r"""`timescale 1ns / 1ps
`include "data_config.vh"

module tb_include;
    // 2 个存储单元，索引 0～1（含 1），每个单元为 8 位
    reg [7:0] data [0:1];


    // 核对宏和文件
    initial begin
        $readmemh("vectors/input.hex", data);
        #5;
        if ((data[1] !== `EXPECTED) || (`COUNT != 2) || !$test$plusargs("STUDIO")) begin
            $fatal(1, "TEST_FAIL stimulus");
        end
        $display("TEST_PASS data");
        $finish;
    end
endmodule
""",
            "gbk",
        )
        self.write("中文 仿真/头文件/data_config.vh", "`define EXPECTED 8'hab\n")
        self.write("中文 仿真/vectors/input.hex", "11\nab\n")
        p = Project.open(d)
        p.options.defines = ["COUNT=2"]
        p.options.resources = ["vectors/input.hex"]
        p.options.plusargs = ["+STUDIO"]
        p.options.includes = ["头文件"]
        original = a.read_bytes()
        r = Run(p, "tb_include").start()
        self.assertEqual(r.status, "passed", read_source(r.log))
        self.assertTrue(r.wave)
        self.assertEqual(a.read_bytes(), original)
        self.assertIn("仿真 平台.sv", read_source(r.folder / "snapshot.json"))
        self.assertFalse((d / "wave.vcd").exists())

    def test_error_maps_to_source(self):
        a = self.write("中文 路径/坏文件.v", "module broken;\n    wire ;\nendmodule\n")
        r = Run(Project.open(self.root), "broken").start()
        self.assertEqual(r.status, "failed")
        self.assertEqual((r.issues[0].path, r.issues[0].line), (a, 2))
        self.assertIn("坏文件.v", read_source(r.log))
        self.assertIsNone(r.wave)

    def test_bad_sibling_bench_isolated(self):
        self.write(
            "tb_good.sv", 'module tb_good; initial begin $display("TEST_PASS"); $finish; end endmodule\n'
        )
        self.write("tb_bad.sv", "module tb_bad;\n    wire ;\nendmodule\n")
        p = Project.open(self.root)
        p.options.wave = False
        good = Run(p, "tb_good").start()
        self.assertEqual(good.status, "passed", read_source(good.log))
        self.assertIn("tb_bad.sv", read_source(good.folder / "snapshot.json"))
        self.assertEqual(Run(p, "tb_bad").start().status, "failed")
        p.options.isolate_tests = False
        self.assertEqual(Run(p, "tb_good").start().status, "failed")

    def test_xsim_diagnostic(self):
        a = self.write("rtl/dut.v", "module dut; endmodule\n")
        stage = Snapshot(Project.open(self.root), self.root)
        name = stage.stage(a)
        d = stage.parse_issue(f"ERROR: [VRFC 10-12] syntax error [E:/with space/path/{name}:4]", "XSim")
        self.assertEqual((d.path, d.line), (a, 4))
        d = stage.parse_issue(f"critical warning: [VRFC 10-9] note [{name}:5:18]", "XSim")
        self.assertEqual((d.path, d.line, d.column, d.kind), (a, 5, 18, "警告"))
        d = stage.parse_issue(f"WARNING: {name}:27: message", "Icarus")
        self.assertEqual((d.path, d.line, d.kind), (a, 27, "警告"))
        self.assertEqual(stage.parse_issue(f"FATAL: {name}:30: fail", "Icarus").path, a)
        self.assertEqual(stage.parse_issue("warning: no time unit", "Icarus").kind, "警告")

    def test_quiet_tail_from_xsim_only_for_same_vcd(self):
        raw = read_source(ROOT / "assets/reference.vcd")
        wave = self.write("wave.vcd", raw)
        r = Result("tb_pulse_counter", "XSim", "仿真", self.root, "passed", "simulate", wave=wave)
        trace = load_vcd(wave)
        initial = trace.end
        self.assertEqual(initial * trace.ticks_fs, 200_000_000)
        self.write("vs_finish.time", "225.125 ns\n")
        record_duration(r)
        r.write()
        v = load_vcd(wave)
        self.assertEqual(v.vcd_end, initial)
        self.assertEqual(v.end * v.ticks_fs, 225_125_000)
        self.assertEqual(v.signals[0].value(v.end), trace.signals[0].value(initial))
        self.assertEqual(Result.restore(self.root).wave_end_fs, r.wave_end_fs)
        self.assertEqual(read_source(wave), raw)
        self.assertNotEqual(load_vcd(wave, 2).end, v.end)
        wave.write_bytes(wave.read_bytes() + b"\n")
        self.assertEqual(load_vcd(wave).end, initial)
        for when in ("1 ns", "240.00000001 ns", "240.0001 ns", "nan", "225", "1.5"):
            r.wave_end_fs = None
            self.write("vs_finish.time", when)
            record_duration(r)
            r.write()
            self.assertEqual(load_vcd(wave).end, initial)

    def test_mixed_snapshot_and_commands(self):
        p = Project.open(ROOT / "examples/mixed_gate")
        p.options.xsim_libraries = ["example_ip"]
        p.options.xsim_glbl = True
        vendor = self.write("vendor/data/verilog/src/glbl.v", "module glbl;\nendmodule\n")
        tools = Tools(xsim=str(self.root / "vendor/bin/xsim.bat"), xvlog="xvlog", xelab="xelab")
        self.assertEqual(vendor, tools.glbl)
        snapshot = Snapshot(p, self.root)
        snapshot.create("tb_gated_word", lambda: False, tools)
        commands = list(_steps(snapshot, tools, "tb_gated_word", False, print))
        self.assertEqual([k for k, c in commands], ["compile", "compile", "elaborate", "simulate"])
        self.assertEqual(commands[1][1][0], tools.xvhdl)
        self.assertIn("xil_defaultlib.glbl", commands[2][1])
        self.assertIn("example_ip", commands[2][1])
        self.assertIn("vhdl2008 xil_defaultlib", read_source(self.root / "models.prj"))
        self.assertEqual(snapshot.original(snapshot.models[0]), p.path(p.options.vhdl[0]))
        self.assertEqual(
            snapshot.parse_issue(
                "ERROR: [VRFC 10-1] syntax error [" + snapshot.models[0] + ":6]", "XSim"
            ).line,
            6,
        )
        self.assertRaises(ValueError, p.options.validate_backend, "Icarus")
        p.options.xsim_libraries = ["-L foo"]
        self.assertRaises(ValueError, p.options.validate)
        p.options.xsim_libraries = []
        p.options.vhdl = ["bad.tcl"]
        self.assertRaises(ValueError, p.options.validate)

    def test_original_dump(self):
        self.write(
            "tb.sv",
            """module tb;
    reg data;


    // 验证测试平台自行输出的文件名
    initial begin
        $dumpfile("existing.vcd");
        $dumpvars(0, tb);
        data = 0;
        #10;
        data = 1;
        $finish;
    end
endmodule
""",
        )
        r = Run(Project.open(self.root), "tb").start()
        self.assertEqual(r.status, "complete", read_source(r.log))
        self.assertEqual(r.wave.name, "existing.vcd")
        self.assertFalse((r.folder / "trace.v").exists())

    def test_generate_tb_compiles_and_runs(self):
        self.write(
            "design.v",
            """`timescale 1ns / 1ps
module design_unit#(
    parameter WIDTH = 8   // 数据位索引 0～7（含 7），共 8 位
)(
    input  wire             clk,
    input  wire             rst_n,
    input  wire [WIDTH-1:0] din,
    output reg  [WIDTH-1:0] dout
);


    // 同步寄存输入
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            dout <= 0;
        end else begin
            dout <= din;
        end
    end

endmodule
""",
        )
        module = Index(Project.open(self.root)).scan().modules["design_unit"]
        self.write("tb.v", bench(module))
        p = Project.open(self.root)
        r = Run(p, "tb_design_unit").start()
        self.assertEqual(r.status, "complete", read_source(r.log))
        self.assertTrue(r.wave)
        self.assertEqual(Run(p, "design_unit", checking=True).start().status, "checked")

    def test_package_example(self):
        p = Project.open(ROOT / "examples/pulse_counter")
        r = Run(p, "tb_pulse_counter", out=self.root / "sim").start()
        self.assertEqual(r.status, "passed", read_source(r.log))
        a, b = load_vcd(r.wave), load_vcd(ROOT / "assets/reference.vcd")
        results = compare(a, b, [s.path for s in a.defaults()])
        self.assertEqual(sum(x.checked for x in results), 69)
        self.assertEqual(sum(x.differences for x in results), 0)
