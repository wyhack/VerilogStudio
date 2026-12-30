from studio import ROOT
from studio.constraints import review, ports_for
from studio.storage import Document, ChangedOnDisk, read_source
from studio.generate import instance, bench, new_module
from studio.project import Project, Options
from studio.hdl import Index, parse
from studio.vcd import load_vcd, compare, formatted
from tests.base import TempCase


class Documents(TempCase):
    def test_encodings(self):
        for codec in ("gbk", "utf-8-sig", "utf-8", "utf-16"):
            for end in ("\r\n", "\n"):
                path = self.write("test.v", end.join(["// 调试代码", "module x;", "endmodule", ""]), codec)
                d = Document.load(path)
                raw = path.read_bytes()
                self.assertEqual(d.eol, end)
                d.save(d.text)
                self.assertEqual(path.read_bytes(), raw)
                self.assertIn("调试代码", d.text)

    def test_conflict(self):
        path = self.write("test.sv", "module original;\n")
        d = Document.load(path)
        path.write_text("changed", encoding="utf-8")
        self.assertRaises(ChangedOnDisk, d.save, "local")
        self.assertEqual(path.read_text(), "changed")
        d.save("local", force=True)
        self.assertFalse(d.changed())
        self.assertEqual(path.read_text(), "local")

    def test_bad_encoding_never_overwrites(self):
        path = self.write("test.sv", "// 音频", encoding="gbk")
        d = Document.load(path)
        self.assertRaises(UnicodeEncodeError, d.save, "🧪")
        self.assertFalse(d.changed())
        self.assertRaises(ValueError, Document.load, self.write("test.dat", "\x00a"))


class ProjectTests(TempCase):
    def test_xpr(self):
        self.write("demo.srcs/sources_1/module.v", new_module("filter_top"))
        self.write("demo.srcs/sim_1/tb_filter.sv", "module tb_filter; endmodule\n")
        self.write("rtl/hidden.v", "module hidden; endmodule\n")
        path = self.write(
            "demo.xpr",
            """<Project><FileSets>
<FileSet Name="sources_1" Type="DesignSrcs">
<File Path="$PSRCDIR/sources_1/module.v"><FileInfo><Attr Name="UsedIn" Val="simulation"/></FileInfo></File>
<File Path="$PPRDIR/rtl/hidden.v"><FileInfo><Attr Name="IsUserDisabled" Val="1"/></FileInfo></File>
<File Path="$PPRDIR/missing.v"/><File Path="$PPRDIR/dsp.xci"/>
<Config><Option Name="TopModule" Val="filter_top"/><Option Name="VerilogDefines" Val="A=1 B"/></Config>
</FileSet>
<FileSet Name="sim_1" Type="SimulationSrcs">
<File Path="$PSRCDIR/sim_1/tb_filter.sv"/>
<Config><Option Name="TopModule" Val="tb_filter"/></Config></FileSet>
<FileSet Name="other" Type="SimulationSrcs"><File Path="$PPRDIR/rtl/hidden.v"/></FileSet>
</FileSets></Project>""",
        )
        p = Project.open(path)
        self.assertEqual(p.options.defines, ["A=1", "B"])
        self.assertEqual((len(p.sources), len(p.ip_files), len(p.warnings)), (2, 1, 3))
        self.assertEqual((p.options.top, p.options.design), ("tb_filter", "filter_top"))
        self.assertFalse(p.config.exists())
        p.options.excluded = [p.rel(p.sources[-1])]
        p.save()
        self.assertEqual(len(Project.open(path).sources), 1)

    def test_order_ignore_and_filters(self):
        for name in (
            "rtl/foo.v",
            "z_pkg.sv",
            "sim/tb.sv",
            "rtl/skip.v",
            "rtl/a.vh",
            ".verilog-studio/folder/runs/a.v",
            "a.runs/impl/v.v",
            "b.cache/impl/c.sv",
            "tree.sim/test.v",
        ):
            self.write(name, "// test")
        p = Project.open(self.root)
        self.assertEqual(len(p.files), 5)
        self.assertEqual(p.sources[0].name, "z_pkg.sv")
        self.assertEqual(p.sources[-1].name, "tb.sv")
        p.options.order = ["rtl/foo.v", "z_pkg.sv"]
        p.options.excluded = ["rtl/skip.v"]
        self.assertEqual(p.sources[0].name, "foo.v")
        self.assertEqual(len(p.sources), 3)
        self.assertIn(self.root / "rtl", p.includes)

    def test_validation(self):
        for kw in (
            dict(timeout=0),
            dict(plusargs=["-i"]),
            dict(defines=["123=1"]),
            dict(resources=["../x.dat"]),
            dict(top="abc&"),
        ):
            self.assertRaises(ValueError, Options(**kw).validate)


class RtlTests(TempCase):
    def test_ansi_parameters_hierarchy(self):
        text = """module leaf(input wire p); endmodule
module design_top #(parameter WIDTH=8, MAX_VALUE=(1<<WIDTH)-1) (
input wire clk, rst_n, input wire signed [WIDTH-1:0] left, right, output reg [7:0] q);
generate
 if (WIDTH == 8) begin : branch
     leaf u_a(.p(clk)), u_b(.p(rst_n));
 end
endgenerate
endmodule
"""
        self.write("module.sv", text)
        idx = Index(Project.open(self.root)).scan()
        self.assertEqual(set(idx.modules), {"leaf", "design_top"})
        m = idx.modules["design_top"]
        self.assertEqual(list(m.parameters), ["WIDTH", "MAX_VALUE"])
        self.assertEqual(m.ports[3].width, "[WIDTH-1:0]")
        self.assertTrue(m.ports[3].signed)
        self.assertEqual([i.name for i in m.instances], ["u_a", "u_b"])
        self.assertEqual(idx.default_top(True), m.name)
        self.assertEqual(idx.definition("right", m.path, 4), (m.path, 3))
        fragment = instance(m)
        lines = [v for v in fragment.splitlines() if v.strip().startswith(".")]
        self.assertEqual(len(lines), 7)
        self.assertEqual(len({v.index("(") for v in lines[-5:]}), 1)
        self.assertEqual(len({v.index(")") for v in lines[-5:]}), 1)
        self.assertIn("    )\n    u_design_top(", fragment)
        self.assertIn("()", instance(m, empty=True))
        self.assertNotIn("TEST_PASS", bench(m))
        self.assertFalse([i for i in parse(self.root / "tb.sv", bench(m)).issues if i.kind == "错误"])

    def test_legacy_ports(self):
        text = "module old(q,a,b); input [7:0] a,b; output reg [7:0] q; endmodule\n"
        m = parse(self.root / "old.v", text).modules[0]
        self.assertEqual([p.name for p in m.ports], ["q", "a", "b"])
        self.assertEqual(m.ports[1].width, "[7:0]")
        self.assertEqual(m.ports[0].direction, "output")

    def test_lints(self):
        sample = """module sample(input clk);
    // wire commented = q;
    reg q;
    wire w = q;
    always @(posedge clk) q <= 1;
    always @* q = 0;
    initial $display("wire x = y;");
endmodule
"""
        issues = parse(self.root / "sample.v", sample).issues
        self.assertEqual([i.line for i in issues if i.source == "编码规范"], [4])
        self.assertEqual([i.line for i in issues if i.source == "驱动检查"], [6])
        self.assertEqual(parse(self.root / "demo.v", new_module("demo")).issues, [])

    def test_default_defines(self):
        source = "`ifdef MODE_A\nmodule a; endmodule\n`else\nmodule b; endmodule\n`endif\n"
        self.assertEqual(parse(self.root / "m.sv", source, defines=["MODE_A"]).modules[0].name, "a")
        self.assertEqual(parse(self.root / "m.sv", source).modules[0].name, "b")

    def test_xdc(self):
        src = "module m #(parameter W=4)(input clk,output [W-1:0] data);endmodule\n"
        m = parse(self.root / "x.v", src).modules[0]
        self.assertEqual(len(ports_for(m)[0]), 5)
        file = self.root / "x.xdc"
        xdc = """set_property -dict {PACKAGE_PIN A1 IOSTANDARD LVCMOS33} [get_ports clk]
set_property PACKAGE_PIN A1 [get_ports {data[0]}]
set_property PACKAGE_PIN B1 [get_ports {data[0]}]
set_property IOSTANDARD LVCMOS18 [get_ports {data[*]}]
set_property PACKAGE_PIN C1 [get_ports other]
"""
        items, issues = review(m, {file: xdc})
        self.assertEqual(items["data[2]"]["IOSTANDARD"], "LVCMOS18")
        self.assertEqual([x.line for x in issues if x.kind == "错误"], [2, 3])
        self.assertTrue(any("other" in x.message for x in issues))
        self.assertEqual(len([x for x in issues if "缺少" in x.message]), 3)

    def test_example_style(self):
        idx = Index(Project.open(ROOT / "examples/pulse_counter")).scan()
        self.assertEqual(idx.issues, [])
        self.assertEqual(set(idx.benches()), {"tb_hold", "tb_pulse_counter"})
        mod = idx.modules["pulse_counter"]
        f = ROOT / "examples/pulse_counter/constraints/pulse_counter.xdc"
        self.assertEqual(review(mod, {f: read_source(f)})[1], [])


class VcdTests(TempCase):
    def test_value_conversion(self):
        self.assertEqual(formatted("1000", 4, -10), "-8")
        self.assertEqual(formatted("11111111", 8, 16), "FF")
        self.assertEqual(formatted("z", 6), "Z")
        self.assertEqual(formatted("101", 8, 2), "00000101")
        self.assertEqual(formatted("zzzz0001", 8), "Z1")

    def test_vcd_and_alias(self):
        whole = load_vcd(ROOT / "assets/reference.vcd")
        self.assertEqual(whole.label(whole.end), "200 ns")
        c = {s.path: s for s in whole.signals}
        self.assertIs(c["tb_pulse_counter.clk"].track, c["tb_pulse_counter.u_pulse_counter.clk"].track)
        self.assertEqual(c["tb_pulse_counter.count"].value(65000), "4")
        self.assertEqual(c["tb_pulse_counter.carry"].value(120000), "1")
        subset = load_vcd(whole.file, max_events=6)
        self.assertTrue(subset.note)
        self.assertRaises(ValueError, compare, whole, subset)

    def test_compare_timescale(self):
        text = "$timescale 1ns $end\n$scope module tb $end\n$var reg 1 ! q $end\n$enddefinitions $end\n#0 0! #5 1! #10 0!"
        a = load_vcd(self.write("a.vcd", text))
        b = load_vcd(
            self.write(
                "b.vcd", text.replace("1ns", "1 ps").replace("#5 1!", "#5000 0!").replace("#10 ", "#10000 ")
            )
        )
        d = compare(a, b)[0]
        self.assertEqual((d.checked, d.differences, d.first_fs), (3, 1, 5000000))
        self.assertRaises(ValueError, load_vcd, self.write("zero.vcd", "not a waveform"))
