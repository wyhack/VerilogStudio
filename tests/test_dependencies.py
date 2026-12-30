from studio import ROOT
from studio.project import Project
from studio.runner import Tools
from studio.dependencies import inventory, vhdl_entity
from studio.storage import read_source
from studio.simulate import Run
from tests.base import TempCase

RTL = """`timescale 1ns / 1ps
module sample_ip(
    input  wire enable,
    output wire active
);


    // 用于单元测试的行为模型
    assign active = enable;

endmodule
"""

TB = """`timescale 1ns / 1ps
module tb_check;
    // 测试模型输出
    wire active;


    // 连接行为模型
    sample_ip u_sample_ip(
        .enable (1'b1  ),
        .active (active)
    );


    // 核对输出
    initial begin
        #1;
        if (active !== 1'b1) begin
            $display("TEST_FAIL t=%0d ns", $time);
        end else begin
            $display("TEST_PASS");
        end
        $finish;
    end

endmodule
"""


def make_xpr(case):
    xpr = case.write(
        "check.xpr",
        """<Project>
    <Configuration><Option Name="ActiveSimSet" Val="sim_1"/></Configuration>
    <FileSets>
        <FileSet Name="sources_1" Type="DesignSrcs"/>
        <FileSet Name="sim_1" Type="SimulationSrcs">
            <File Path="$PSRCDIR/sim_1/tb_check.sv"/>
            <Config><Option Name="TopModule" Val="tb_check"/></Config>
        </FileSet>
        <FileSet Name="sample_ip" Type="BlockSrcs">
            <File Path="$PSRCDIR/sources_1/ip/sample_ip_3/sample_ip.xci"/>
        </FileSet>
    </FileSets></Project>""",
    )
    top = case.write("check.srcs/sim_1/tb_check.sv", TB)
    case.write("check.srcs/sources_1/ip/sample_ip_3/sample_ip.xci", "<synthetic/>")
    model = case.write("check.gen/sources_1/ip/sample_ip_3/sim/sample_ip.v", RTL)
    return xpr, top, model


class DependencyTests(TempCase):
    def test_block_source_find_compilable_wrapper(self):
        path, tb, model = make_xpr(self)
        project = Project.open(path)
        self.assertNotIn(model, project.files)
        self.assertEqual(len(project.model_files), 1)
        data = inventory(project, "tb_check", Tools())
        item = data.rows[0]
        self.assertTrue(item.attachable)
        self.assertEqual((item.name, item.state, item.model), ("sample_ip", "wrapper", model))
        self.assertEqual((item.sites[0].source, item.sites[0].line), (tb, 8))
        self.assertIn("u_sample_ip", data.csv(project).decode("utf-8-sig"))
        self.assertFalse(project.config.exists())
        project.add(item.model)
        self.assertEqual(len(inventory(project, "tb_check", Tools()).rows), 2)
        r = Run(project, "tb_check").start()
        self.assertEqual(r.status, "passed", read_source(r.log))

    def test_vhdl_stub_and_missing(self):
        path, _, model = make_xpr(self)
        p = Project.open(path)
        model.write_text('(* black_box = "true" *)\nmodule sample_ip;\nendmodule\n', encoding="utf-8")
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "blackbox")
        model.with_suffix(".vhd").write_text("entity sample_ip is\nend sample_ip;\n", encoding="utf-8")
        other = inventory(p, "tb_check", Tools()).rows[0]
        self.assertEqual(other.state, "vhdl")
        self.assertTrue(other.attachable)
        p.options.vhdl = [p.rel(other.model)]
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[-1].state, "bound_vhdl")
        p.add(model)
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "ambiguous")
        p.options.vhdl = []
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "blackbox")

    def test_vhdl_folder_and_buffer(self):
        self.write("tb.sv", TB)
        vhdl = self.write("sample_ip.vhdl", "-- entity sample_ip is\n/*\nentity sample_ip is\n*/\n")
        project = Project.open(self.root)
        self.assertFalse(vhdl_entity(read_source(vhdl), "sample_ip"))
        self.assertEqual(inventory(project, "tb_check", Tools()).rows[0].state, "missing")
        data = inventory(project, "tb_check", Tools(), {vhdl: "ENTITY Sample_IP IS\nend entity;\n"})
        self.assertTrue(data.rows[0].attachable)
        project.options.vhdl = ["missing.vhd"]
        self.assertTrue(inventory(project, "tb_check", Tools()).warnings)

    def test_mixed_demo(self):
        project = Project.open(ROOT / "examples/mixed_gate")
        data = inventory(project, "tb_gated_word", Tools())
        self.assertEqual({r.state for r in data.rows}, {"rtl", "bound_vhdl"})
        self.assertFalse(data.warnings)

    def test_top_scope_and_parser_errors(self):
        project = Project.open(ROOT / "examples/pulse_counter")
        data = inventory(project, "tb_hold", Tools())
        self.assertEqual({r.name for r in data.rows}, {"pulse_counter", "tb_hold"})
        self.assertTrue(all(r.state == "rtl" for r in data.rows))
        self.assertRaises(InterruptedError, inventory, project, "tb_hold", Tools(), cancel=lambda: True)
        project.options.excluded = ["rtl/pulse_counter.v"]
        row = inventory(project, "tb_hold", Tools()).rows[0]
        self.assertEqual(row.state, "excluded")
        self.assertTrue(row.attachable)
        unknown = inventory(project, "no_such_module", Tools())
        self.assertEqual(unknown.rows[0].state, "missing")

    def test_vendor_primitive_recognition(self):
        self.write("rtl/check.sv", TB)
        fake = self.write("vendor/data/verilog/src/retarget/sample_ip.v", RTL)
        project = Project.open(self.root / "rtl")
        tools = Tools(xsim=str(self.root / "vendor/bin/xsim.bat"))
        row = inventory(project, "tb_check", tools).rows[0]
        self.assertEqual(row.state, "primitive")
        self.assertEqual(row.definition, fake)
        self.assertFalse(row.attachable)

    def test_memory_and_duplicate_definitions(self):
        self.write("original.v", RTL)
        other = self.write("shadow.v", RTL)
        self.write("tb.sv", TB)
        project = Project.open(self.root)
        self.assertEqual(inventory(project, "tb_check", Tools()).rows[0].state, "ambiguous")
        fixed = inventory(project, "tb_check", Tools(), {other: RTL.replace("sample_ip", "different")})
        self.assertTrue(all(r.state == "rtl" for r in fixed.rows))
