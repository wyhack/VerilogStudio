"""IP simulation products, scoped GLBL handling, and explicit data file mappings."""

from unittest.mock import patch
import os

from studio.audit import inspect as audit
from studio.audit_page import render
from studio.dependencies import inventory
from studio.netlist import global_block
from studio.project import Options, Project, resource_paths
from studio.runner import Snapshot, Tools
from studio.simulate import Run, _steps
from studio.storage import json_data, read_source
from tests.base import TempCase
from tests.netlist_case import fixture, data_fixture, GLOBAL, MAPPING
from tests.test_dependencies import make_xpr, RTL


class ProductTests(TempCase):
    def products(self):
        xpr, tb, model = make_xpr(self)
        model.write_text("module unrelated;\nendmodule\n", encoding="utf8")
        name = "check.srcs/sources_1/ip/sample_ip_3/sample_ip"
        v = self.write(name + "_sim_netlist.v", RTL + "\n" + GLOBAL)
        vh = self.write(name + "_sim_netlist.vhdl", "entity sample_ip is\nend sample_ip;\n")
        stub = self.write(name + "_stub.v", RTL)
        return Project.open(xpr), v, vh, stub, model

    def test_netlist_pair_prefers_verilog_and_model_precedence(self):
        p, v, vh, stub, model = self.products()
        dep = inventory(p, "tb_check", Tools()).rows[0]
        self.assertEqual((dep.state, dep.location), ("netlist", v))
        self.assertIn(vh, dep.sources)
        self.assertNotIn(stub, dep.sources)
        self.assertTrue(dep.attachable)
        self.assertIn("GLBL", dep.note)
        before = p.xpr.read_bytes()
        data = audit(p, "tb_check", Tools())
        self.assertEqual(data.data()["dependencies"]["netlist"], 1)
        self.assertIn("功能仿真网表", render(data).decode("utf8"))
        self.assertFalse(p.config.exists())
        self.assertEqual(before, p.xpr.read_bytes())
        model.write_text(RTL, encoding="utf8")
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "wrapper")

    def test_only_stub_never_attach_and_require_exact_definition(self):
        p, v, vh, stub, _ = self.products()
        v.write_text("module another;\nendmodule\n", encoding="utf8")
        dep = inventory(p, "tb_check", Tools()).rows[0]
        self.assertEqual((dep.state, dep.location), ("netlist", vh))
        vh.write_text("entity another is end another;\n", encoding="utf8")
        dep = inventory(p, "tb_check", Tools()).rows[0]
        self.assertEqual((dep.state, dep.location), ("blackbox", stub))
        self.assertFalse(dep.attachable)
        stub.write_text("module unrelated;\nendmodule\n", encoding="utf8")
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "ip")

    def test_generated_conflict_and_init_name(self):
        p, path, vhdl, stub, model = self.products()
        h = RTL.replace("module sample_ip(", '(* INIT_FILE="table.mif" *)\nmodule sample_ip(')
        path.write_text(h, encoding="utf8")
        row = inventory(p, "tb_check", Tools()).rows[0]
        self.assertIn("table.mif", row.note)
        other = model.with_name("sample_ip_sim_netlist.v")
        other.write_text(h, encoding="utf8")
        self.assertEqual(inventory(p, "tb_check", Tools()).rows[0].state, "ambiguous")

    def test_guard_recognition(self):
        self.assertIsNone(global_block('// module glbl;\n$display("module glbl ();");'))
        self.assertTrue(global_block(GLOBAL).guarded)
        self.assertTrue(global_block(GLOBAL.replace("glbl ();", "glbl;")).guarded)
        self.assertFalse(global_block("module glbl;\nendmodule").guarded)
        self.assertNotEqual(global_block(GLOBAL), global_block(GLOBAL.replace("#12", "#13")))
        self.assertFalse(global_block("`ifdef GLBL\n`endif\n" + GLOBAL).guarded)
        self.assertFalse(global_block(GLOBAL.replace("`endif", "")).guarded)
        self.assertFalse(global_block(GLOBAL + "module extra; endmodule").guarded)
        self.assertFalse(global_block(GLOBAL.replace("`endif", "module other; endmodule\n`endif")).guarded)

    def pair(self, guarded=True):
        project = Project.open(fixture(self.root / "netlists", guarded))
        project.options.backend = "XSim"
        project.options.xsim_glbl = True
        out = self.root / "work"
        out.mkdir()
        return Snapshot(project, out), Tools(
            xsim=str(self.root / "tool/bin/xsim.bat"), xvlog="xvlog", xelab="xelab"
        )

    def test_scoped_define_and_order_preserved(self):
        snap, tools = self.pair()
        snap.create("tb_gate_pair", lambda: False, tools)
        self.assertEqual(len(snap.natural), 3)
        self.assertEqual(len(snap.mask_glbl), 1)
        self.assertNotIn(snap.embedded_glbl, snap.mask_glbl)
        commands = list(_steps(snap, tools, "tb_gate_pair", True, lambda msg: None))
        units = []
        for stage, cmd in commands:
            if stage != "compile":
                continue
            prj = read_source(snap.folder / cmd[2])
            for s in snap.natural:
                if s in prj:
                    units.append(s)
                    self.assertEqual(s in snap.mask_glbl, "GLBL" in cmd)
                    self.assertEqual(read_source(snap.folder / s), read_source(snap.original(s)))
        self.assertEqual(units, snap.natural)
        self.assertEqual(commands[-1][1].count("xil_defaultlib.glbl"), 1)
        self.assertEqual(json_data(snap.folder / "snapshot.json")["xsim_embedded_glbl"], snap.embedded_glbl)

    def test_incompatible_or_unguarded_global_stops_before_compile(self):
        snap, tools = self.pair(False)
        with self.assertRaisesRegex(ValueError, "多份 glbl"):
            snap.create("tb_gate_pair", lambda: False, tools)
        self.assertFalse((snap.folder / "files.prj").exists())

    def test_different_global_contents_do_not_merge(self):
        snap, tools = self.pair()
        path = snap.project.root / "pair_second_sim_netlist.v"
        path.write_text(read_source(path).replace("#12", "#13"), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "多份 glbl"):
            snap.create("tb_gate_pair", lambda: False, tools)

    def test_reject_user_guard_collisions(self):
        snap, tools = self.pair()
        snap.project.options.defines = ["GLBL=1"]
        with self.assertRaisesRegex(ValueError, "显式定义"):
            snap.create("tb_gate_pair", lambda: False, tools)

    def test_mapping_and_data_read(self):
        with patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "profile")}):
            p = Project.open(data_fixture(self.root / "带 空格"))
            p.options.resources = [MAPPING]
            if not Tools.discover().iverilog:
                self.skipTest("Icarus required")
            p.options.top = "tb_memory"
            r = Run(p, "tb_memory").start()
            self.assertEqual(r.status, "passed", read_source(r.log))
            self.assertIn("TEST_PASS 2 bytes", r.marker)
            self.assertFalse((p.root / "sample.hex").exists())
            self.assertEqual((r.folder / "sample.hex").read_bytes(), b"2a\nc7\n")
            self.assertEqual(
                json_data(r.folder / "snapshot.json")["data_sources"],
                {"sample.hex": "ip/存储 模型/source.hex"},
            )
            self.assertFalse(audit(p, "tb_memory").unready)
            p.options.resources = ["bad/sample.hex => d.hex"]
            self.assertIn("附加数据缺失", audit(p, "tb_memory").unready[0])

    def test_refuse_mapping_escape_collision_and_reserved(self):
        for raw in (
            "../bad.hex",
            "in.hex => ../bad.hex",
            "src.dat => ../../test.hex",
            "tab.hex => C:/tmp/bad.hex",
            "src.hex => x:stream.hex",
            "src.hex => ",
            "src.hex => a.mem => b.mem",
            "src.mif => bad.exe",
            "bad.hex => /root/a.hex",
        ):
            with self.subTest(raw=raw):
                self.assertRaises(ValueError, Options(resources=[raw]).validate)
        self.assertEqual(resource_paths(["rtl/one.hex"]), [("rtl/one.hex", "rtl/one.hex")])
        self.assertRaises(ValueError, resource_paths, ["a.hex => t.hex", "b.hex => T.hex"])
        for k, name in enumerate(
            ("src/vs00001.txt", "original/page.txt", "result.json", "vs_xvlog_00012.prj")
        ):
            p = Project.open(data_fixture(self.root / f"case{k}"))
            p.options.resources = ["ip/存储 模型/source.hex => " + name]
            out = self.root / f"out{k}"
            out.mkdir()
            with self.assertRaisesRegex(ValueError, "仿真数据路径不可用"):
                Snapshot(p, out).create("tb_memory", lambda: False)
