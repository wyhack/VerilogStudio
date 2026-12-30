"""Model recommendations are anchored to XPR products and applied only to a copy."""

from unittest.mock import patch
from PyQt5.QtCore import Qt
from tests.test_dependencies import make_xpr, RTL
from tests.netlist_case import GLOBAL
from tests.base import TempCase
from tests.test_ui import GuiCase, until
from studio.binding import propose, revert, commit, mapped_libraries, plan_command
from studio.project import Project
from studio.runner import Snapshot, Tools
from studio.storage import read_source, json_data
from studio.ui.binding import BindingDialog


def nested_xpr(case):
    board, _, wrapper = make_xpr(case)
    board.write_text(
        read_source(board).replace("ip/sample_ip_3/sample_ip.xci", "bd/sample_ip/sample_ip.bd"),
        encoding="utf8",
    )
    base = "check.srcs/sources_1/bd/sample_ip/"
    case.write(base + "sample_ip.bd", "<bd/>")
    module = RTL.replace(
        "    assign active = enable;",
        "    unit_clk u_clk(\n        .enable (enable),\n        .active (active)\n    );",
    )
    wrapper = case.write(base + "sim/sample_ip.v", module)
    case.write(base + "ip/unit_clk/unit_clk.xci", "<ip/>")
    sub = case.write(
        base + "ip/unit_clk/sim/unit_clk.v",
        RTL.replace("sample_ip", "unit_clk").replace(
            "    assign active = enable;",
            "    block_1_v2_4_0_top u_model(\n        .enable (enable),\n        .active (active)\n    );",
        ),
    )
    ini = case.write(
        "vendor/data/xsim/xsim.ini",
        "block_1_v2_4_0=$RDI_DATADIR/xsim/ip/block_1_v2_4_0\nbad=$RDI_DATADIR/../outside\n",
    )
    (ini.parent / "ip/block_1_v2_4_0").mkdir(parents=True)
    tools = Tools(xsim=str(case.root / "vendor/bin/xsim.bat"))
    return board, wrapper, sub, tools


class PlanTests(TempCase):
    def test_closure_and_revert(self):
        xpr, wrapper, child, tools = nested_xpr(self)
        p = Project.open(xpr)
        before = xpr.read_bytes()
        plan = propose(p, "tb_check", tools)
        self.assertEqual(plan.depth, 3)
        self.assertEqual([c.name for c in plan.choices], ["sample_ip", "unit_clk", "block_1_v2_4_0"])
        self.assertEqual(plan.counts["unresolved_modules"], 0)
        self.assertEqual(mapped_libraries(tools), {"block_1_v2_4_0": "block_1_v2_4_0"})
        single = plan.apply(p, [0])
        self.assertIn(wrapper, single.sources)
        self.assertNotIn(child, single.sources)
        self.assertFalse(p.config.exists())
        updated = plan.apply(p)
        self.assertEqual(len(updated.sources), 3)
        self.assertEqual(updated.options.xsim_libraries, ["block_1_v2_4_0"])
        commit(p, updated)
        current = Project.open(xpr)
        self.assertIn(child, current.files)
        self.assertEqual(current.options.backend, "XSim")
        prior = revert(current)
        self.assertEqual(prior.options, p.options)
        self.assertNotIn(wrapper, prior.sources)
        self.assertEqual(before, xpr.read_bytes())
        self.assertRaises(ValueError, revert, prior)

    def test_xsim_component_refs(self):
        from studio.binding import library_graph

        xpr, wrapper, child, tools = nested_xpr(self)

        def metadata(name, ref):
            self.write(
                f"vendor/data/ip/xilinx/{name}_v2_4/component.xml",
                f"""<component xmlns="urn:ip" xmlns:v="urn:vendor">
          <vendor>xilinx.com</vendor><library>ip</library><name>{name}</name><version>2.4</version><v:coreRevision>0</v:coreRevision>
          <fileSet><name>xilinx_verilogbehavioralsimulation_ref</name>
          <v:componentRef v:vendor="xilinx.com" v:library="ip" v:name="{ref}" v:version="2.4" v:coreRevision="0" />
          </fileSet><fileSet><name>xilinx_synthesis</name>
          <v:componentRef v:vendor="xilinx.com" v:library="ip" v:name="unused" v:version="2.4" v:coreRevision="0" />
          </fileSet></component>""",
            )

        metadata("block_1", "inner")
        metadata("inner", "leaf")
        metadata("leaf", "inner")
        libs = ["block_1_v2_4_0", "inner_v2_4_0", "leaf_v2_4_0", "unused_v2_4_0"]
        mapped = dict(zip(libs, libs))
        graph, notes = library_graph(tools, mapped, libs[:1])
        self.assertEqual(set(graph), set(libs[1:3]))
        self.assertFalse(notes)
        self.assertRaises(InterruptedError, library_graph, tools, mapped, libs[:1], lambda: True)
        del mapped[libs[2]]
        graph, notes = library_graph(tools, mapped, libs[:1])
        self.assertEqual(set(graph), {libs[1]})
        self.assertIn(libs[2], notes[0])

    def test_stale_metadata_and_input(self):
        xpr, tb, wrapper = make_xpr(self)
        p = Project.open(xpr)
        plan = propose(p, "tb_check", Tools())
        wrapper.write_bytes(b"// stale")
        self.assertRaises(ValueError, plan.apply, p)
        tb.write_bytes(b"// changed")
        self.assertRaises(ValueError, plan.apply, p, [])
        self.assertFalse(p.config.exists())
        p.options.timeout = 120
        self.assertRaises(ValueError, plan.apply, p)
        self.assertRaises(InterruptedError, propose, p, "tb_check", Tools(), lambda: True)

    def test_netlist_mapping_and_ambiguity(self):
        xpr, _, model = make_xpr(self)
        model.write_bytes(b"// not generated")
        base = "check.srcs/sources_1/ip/sample_ip_3/"
        self.write(
            base + "sample_ip_sim_netlist.v",
            RTL.replace("module sample_ip", '(* C_INIT_FILE_NAME = "sample.mif" *)\nmodule sample_ip')
            + GLOBAL,
        )
        self.write(base + "sample.mif", "77\n")
        self.write("check.ip_user_files/mem_init_files/sample.mif", "77\n")
        p = Project.open(xpr)
        planned = propose(p, "tb_check", Tools()).apply(p)
        self.assertTrue(planned.options.xsim_glbl)
        self.assertEqual(planned.options.resources, [base + "sample.mif => sample.mif"])
        dest = self.root / "sink"
        dest.mkdir()
        stage = Snapshot(planned, dest)
        stage.create("tb_check", lambda: False, Tools())
        self.assertTrue(stage.embedded_glbl)
        self.assertEqual((dest / "sample.mif").read_bytes(), b"77\n")
        self.write("check.ip_user_files/mem_init_files/sample.mif", "88")
        plan = propose(p, "tb_check", Tools())
        self.assertFalse(plan.apply(p).options.resources)
        self.assertTrue(any("不同内容" in msg for msg in plan.review))

    def test_mig_does_not_add_both(self):
        path, _, model = make_xpr(self)
        model.write_bytes(b"// absent")
        base = "check.srcs/sources_1/ip/sample_ip_3/sample_ip/user_design/rtl/"
        self.write(
            base + "sample_ip.v",
            RTL.replace(
                "    assign active = enable;",
                "    sample_ip_mig u_mig(\n        .enable (enable),\n        .active (active)\n    );",
            ),
        )
        simulation = self.write(base + "sample_ip_mig_sim.v", RTL.replace("sample_ip", "sample_ip_mig"))
        synth = self.write(base + "sample_ip_mig.v", RTL.replace("sample_ip", "sample_ip_mig"))
        p = Project.open(path)
        plan = propose(p, "tb_check", Tools())
        updated = plan.apply(p)
        self.assertIn(simulation, updated.sources)
        self.assertNotIn(synth, updated.sources)

    def test_skip_stub_and_excluded(self):
        xpr, tb, wrapper = make_xpr(self)
        p = Project.open(xpr)
        p.add(wrapper)
        p.options.excluded.append(p.rel(wrapper))
        plan = propose(p, "tb_check", Tools())
        self.assertFalse(plan.selected)
        self.assertEqual(plan.choices[0].category, "恢复编译")
        self.assertNotIn(wrapper, plan.apply(p).sources)
        self.assertIn(wrapper, plan.apply(p, [0]).sources)
        wrapper.write_text('(* black_box = "yes" *)\n' + RTL, encoding="utf8")
        plan = propose(Project.open(xpr), "tb_check", Tools())
        self.assertFalse(plan.selected)
        self.assertTrue(any("桩" in s for s in plan.review))

    def test_command_no_write_to_project(self):
        xpr, _, _, tools = nested_xpr(self)
        out = self.root / "plan.json"
        with patch("studio.binding.Tools.discover", return_value=tools):
            self.assertEqual(plan_command(xpr, out), 0)
            payload = json_data(out)
            self.assertEqual(payload["schema"], "VerilogStudio.BindingPlan/1")
            self.assertFalse(Project.open(xpr).config.exists())
            self.assertEqual(plan_command(xpr, out), 2)
            self.assertEqual(payload, json_data(out))

    def test_vhdl_mapped(self):
        p, _, model = make_xpr(self)
        model.write_bytes(b"// N/A")
        model.with_suffix(".vhd").write_text(
            "library ieee;\nlibrary sample_v3_2_0;\nentity sample_ip is\nend sample_ip;\n", encoding="utf8"
        )
        ini = self.write("vendor/data/xsim/xsim.ini", "sample_v3_2_0=$RDI_DATADIR/xsim/ip/sample_v3_2_0\n")
        (ini.parent / "ip/sample_v3_2_0").mkdir(parents=True)
        tools = Tools(xsim=str(self.root / "vendor/bin/xsim.bat"))
        project = Project.open(p)
        updated = propose(project, "tb_check", tools).apply(project)
        self.assertTrue(updated.options.vhdl[0].endswith(".vhd"))
        self.assertEqual(updated.options.xsim_libraries, ["sample_v3_2_0"])


class BindingWindow(GuiCase):
    def test_choose_save_and_restore(self):
        xpr, _, _, tools = nested_xpr(self)
        p = Project.open(xpr)
        with patch("studio.ui.binding.Tools.discover", return_value=tools):
            d = self.view(BindingDialog(None, p, "tb_check"), 1050, 640)
            until(lambda: d.job is None)
        self.assertTrue(d.plan, d.progress.text())
        self.assertEqual(len(d.rows), 3)
        d.reset(False)
        self.assertFalse(d.selected())
        d.reset(True)
        self.assertTrue(d.compile.isEnabled())
        d.filter.setText("unit_clk")
        self.assertTrue(d.table.isRowHidden(0))
        d.rows[2].setCheckState(Qt.Unchecked)
        d.save()
        until(lambda: d.job is None)
        self.assertEqual(d.intent, "saved", d.progress.text())
        current = Project.open(xpr)
        self.assertEqual(current.options.xsim_libraries, [])
        self.assertEqual(len(current.sources), 3)
        self.assertEqual(len(revert(current).sources), 1)
