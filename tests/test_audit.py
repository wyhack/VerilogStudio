import json
from unittest.mock import patch

from studio import ROOT, VERSION
from studio.audit import command, inspect, libraries, literal_path
from studio.audit_page import render
from studio.project import Project
from studio.runner import Tools
from studio.storage import read_source
from tests.base import TempCase
from tests.test_dependencies import make_xpr


def make_export(case):
    xpr, tb, model = make_xpr(case)
    directory = "check.sim/sim_1/behav/xsim/"
    vlog = case.write(
        directory + "tb_check_vlog.prj",
        '# generated\nverilog xil_defaultlib --include "../../../../rtl" --define "NAME=42" \\\n'
        '"../../../../check.srcs/sim_1/tb_check.sv" \\\n'
        '"old directory/tb_check.sv" \\\n'
        '"../../../../check.gen/sources_1/ip/sample_ip_3/sim/sample_ip.v" \\\n'
        '\nverilog xil_defaultlib "glbl.v"\n'
        "nosort\n",
    )
    case.write(directory + "tb_check_vhdl.prj", 'vhdl2008 xil_defaultlib "not_found.vhd"\nnosort\n')
    case.write(directory + "glbl.v", "module glbl;\nendmodule\n")
    case.write(
        directory + "elaborate.bat",
        "echo xelab -L invalid xil_defaultlib.tb_check\n"
        "call xelab -L stale xil_defaultlib.tb_other\n"
        "call xelab -L xil_defaultlib -L fifo_v1 -L filter_v2 -L secureip -L fifo_v1 xil_defaultlib.tb_check xil_defaultlib.glbl\n",
    )
    return xpr, tb, model, vlog


class AuditTests(TempCase):
    def test_paired_export_and_candidate(self):
        path, tb, model, vlog = make_export(self)
        proj = Project.open(path)
        with patch("subprocess.Popen", side_effect=AssertionError("no execution")):
            a = inspect(proj, "tb_check", Tools(iverilog="a", vvp="b"))
        self.assertEqual((len(a.manifests), len(a.rows), a.missing), (2, 5, 2))
        self.assertEqual(a.libraries, ["fifo_v1", "filter_v2"])
        self.assertEqual(a.current_only, [])
        self.assertEqual(a.data()["xsim"]["counts"], {"active": 1, "missing": 2, "available": 1, "vendor": 1})
        self.assertTrue(a.attention)
        self.assertFalse(a.partial)
        self.assertEqual(next(r.candidates for r in a.rows if "old directory" in r.reference), [tb])
        self.assertEqual(next(r for r in a.rows if r.path == model).line, 5)
        self.assertEqual(a.deps.rows[0].state, "wrapper")
        self.assertIn("tb_check_vhdl.prj", a.csv().decode("utf-8-sig"))
        self.assertIn("filter_v2", render(a).decode())
        self.assertFalse(proj.config.exists())
        second = inspect(proj, "tb_check", chosen=vlog.with_name("tb_check_vhdl.prj"))
        self.assertEqual(second.data()["xsim"]["counts"], a.data()["xsim"]["counts"])

    def test_reject_unsafe_expansion_and_escape_report(self):
        xpr, tb, _, vlog = make_export(self)
        vlog.write_text(
            'sv xil_defaultlib "\\\\remote\\dir\\bad.v"\n'
            'sv xil_defaultlib "$env(MALFORMED)/test.sv"\n'
            'sv xil_defaultlib "=item.v"\n'
            'sv xil_defaultlib "<script>alert(1)</script>.v"\n'
            "source unknown.tcl\n",
            encoding="utf-8",
        )
        proj = Project.open(xpr)
        info = inspect(proj, "tb_check", memory={tb: read_source(tb) + "\n// 仅用于体检\n"})
        self.assertTrue(info.partial)
        self.assertEqual(info.modified, [proj.rel(tb)])
        self.assertIn(tb, info.current_only)
        self.assertNotIn(b"<script>", render(info))
        self.assertIn(b"&lt;script&gt;", render(info))
        self.assertIn("'=item.v", info.csv().decode("utf-8-sig"))
        self.assertIsNone(literal_path("//server/a.v", vlog.parent))
        self.assertIsNone(literal_path("%PATH%/a.v", vlog.parent))
        self.assertRaises(InterruptedError, inspect, proj, "tb_check", cancel=lambda: True)
        self.assertRaises(ValueError, inspect, proj, "tb_check", chosen=xpr)

    def test_only_literal_xelab_libs(self):
        self.write(
            "elaborate.bat",
            "echo xelab -L pretend xil_defaultlib.tb\n"
            "call xelab -L extra xil_defaultlib.tb & echo test\n"
            "call xelab -L wrong xil_defaultlib.tb_extra\n",
        )
        self.assertEqual(libraries(self.root, "tb"), [])

    def test_file_output_and_no_overwrite(self):
        folder = self.root / "新体检"
        project = ROOT / "examples/pulse_counter"
        self.assertEqual(command(project, folder), 0)
        data = json.loads(read_source(folder / "audit.json"))
        self.assertEqual(data["version"], VERSION)
        self.assertEqual(data["pending"], [])
        self.assertEqual(data["dependencies"], {"rtl": 2})
        self.assertEqual(len(list(folder.iterdir())), 4)
        html = folder / "audit.html"
        html.write_bytes(b"existing data")
        self.assertEqual(command(project, folder), 2)
        self.assertEqual(html.read_bytes(), b"existing data")
        xpr, _, _, _ = make_export(self)
        self.assertEqual(command(xpr, self.root / "old"), 3)
        malformed = self.write("bad.xpr", "<a><b></a>")
        self.assertEqual(command(malformed, self.root / "bad"), 2)
