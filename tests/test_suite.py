"""Run real multi-seed Icarus cases, export evidence and verify retry boundaries."""

from dataclasses import replace
from pathlib import Path
import csv
import os
import threading
import xml.etree.ElementTree as ET
from unittest.mock import patch
from tests.base import TempCase
from tests.test_ui import GuiCase, until
from studio import ROOT
from studio.project import Project
from studio.storage import json_data, read_source
from studio.suite import Scenario, Suite, command, retry_names, run_suite
from studio.ui.files import example_directory
from studio.ui.workbench import Studio
from studio.ui.suite import CaseDialog, SuiteDialog


class SuiteCore(TempCase):
    def setUp(self):
        super().setUp()
        self.project = Project.open(ROOT / "examples/stream_stage")
        self.plan = Suite.read(self.project.root / "regression.json")
        self.profile = patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "home")})
        self.profile.start()
        self.addCleanup(self.profile.stop)

    def test_validation(self):
        row = Scenario("完整", "tb_stream_stage")
        for spec in [
            dict(name=" "),
            dict(name="foo#7"),
            dict(top="7a"),
            dict(engine="tool.bat"),
            dict(timeout=True),
            dict(timeout=0),
            dict(seeds=[-1]),
            dict(seeds=[1, 1]),
            dict(seeds=[1], plusargs=["+SEED=4"]),
            dict(plusargs=["+ARG & cmd"]),
            dict(defines=["MODE=1", "MODE=2"]),
            dict(enabled=1),
            dict(wave=False, engine="both"),
            dict(plusargs=["+abc"], check=True),
            dict(seeds=list(range(257))),
        ]:
            with self.subTest(spec=spec):
                self.assertRaises(ValueError, Suite("example", [replace(row, **spec)]).expand)
        self.assertRaises(ValueError, Suite("example", [row, row]).expand)
        self.assertRaises(ValueError, Suite("example", [replace(row, enabled=False)]).expand)
        self.assertRaises(
            ValueError,
            Suite.parse,
            {"format": "VerilogStudio.suite.1", "name": "a", "cases": [{"exec": "cmd"}]},
        )
        self.assertRaises(
            ValueError,
            Suite.parse,
            {"format": "VerilogStudio.suite.1", "name": "a", "cases": [], "run": "other"},
        )
        self.assertRaises(ValueError, self.plan.save, self.write("design.json", "{}"))

    def test_matrix_isolation(self):
        self.project.options.defines = ["MODE=0", "CONFIG"]
        self.project.options.plusargs = ["+SEED=11", "+ARG=2"]
        scenario = Scenario("采样", "tb_stream_random", defines=["MODE=1"], plusargs=["+ARG=7"], seeds=[0, 7])
        case = list(scenario.jobs())[0]
        configured = case.configure(self.project, "Icarus")
        self.assertEqual(configured.options.defines, ["CONFIG", "MODE=1"])
        self.assertEqual(configured.options.plusargs, ["+ARG=7", "+SEED=0"])
        self.assertEqual(self.project.options.plusargs, ["+SEED=11", "+ARG=2"])
        self.assertEqual(
            [j.name for j in self.plan.expand()],
            ["定向握手", "随机反压#7", "随机反压#23", "随机反压#101", "长时间传输#2026"],
        )

    def test_self_check_outputs_and_seed_replay(self):
        root, report = run_suite(self.project, self.plan, self.root / "中文 路径")
        tags = [r["note"] for r in report["cases"]]
        self.assertEqual(report["status"], "passed", tags)
        self.assertIn("seed=7 cycles=256 transfers=120 stalls=117", tags[1])
        self.assertIn("seed=23 cycles=256 transfers=106 stalls=124", tags[2])
        self.assertIn("seed=2026 cycles=4096 transfers=1851 stalls=1862", tags[-1])
        self.assertFalse(report["cases"][-1]["runs"][0]["wave"])
        self.assertTrue((root / "report.html").is_file())
        self.assertEqual(json_data(root / "summary.json"), report)
        self.assertEqual(ET.parse(root / "junit.xml").getroot().attrib["tests"], "5")
        with (root / "results.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual(len(list(csv.reader(f))), 6)
        self.assertEqual(Suite.read(root / "suite.json").identity, self.plan.identity)
        _, replay = run_suite(
            self.project, self.plan, self.root / "repeat", selected=["随机反压#7"], baseline=report
        )
        self.assertEqual(replay["cases"][0]["note"], tags[1])
        self.assertTrue(replay["cases"][0]["same_inputs"])
        self.assertRaises(ValueError, retry_names, self.plan, report, self.project.location)

    def test_failure_and_skipped(self):
        fail = replace(self.plan.cases[-1], enabled=True)
        plan = Suite("按错误停止", [fail, self.plan.cases[0]], True)
        folder, data = run_suite(self.project, plan, self.root / "失败")
        self.assertEqual(data["exit_code"], 1)
        self.assertEqual([r["status"] for r in data["cases"]], ["failed", "skipped"])
        self.assertIn("injected=1", data["cases"][0]["note"])
        self.assertGreater(data["cases"][0]["runs"][0]["failure_fs"], 0)
        self.assertEqual(retry_names(plan, data, self.project.location), [fail.name + "#7", "定向握手"])
        self.assertRaises(ValueError, retry_names, self.plan, data, self.project.location)
        self.assertRaises(ValueError, retry_names, plan, data, self.root)
        xml = ET.parse(folder / "junit.xml")
        self.assertEqual(len(xml.findall("./testcase/failure")), 1)
        self.assertEqual(len(xml.findall("./testcase/skipped")), 1)
        self.assertIn('class="badge fail"', read_source(folder / "report.html"))

    def test_unknown_as_skipped_and_html_safety(self):
        self.write(
            "p/tb_log.sv",
            'module tb_log;\n    // 输出未经验证的文本\n    initial begin\n        $display("hello");\n    end\nendmodule\n',
        )
        p = Project.open(self.root / "p")
        folder, data = run_suite(
            p, Suite("<script>alert(7)</script>", [Scenario("=A1", "tb_log")]), self.root / "work"
        )
        self.assertEqual(data["exit_code"], 3)
        self.assertNotIn("<script>", read_source(folder / "report.html"))
        self.assertIn("&lt;script&gt;", read_source(folder / "report.html"))
        self.assertIsNotNone(ET.parse(folder / "junit.xml").find("./testcase/skipped"))
        self.assertNotIn("\n=A1,", read_source(folder / "results.csv"))

    def test_only_and_changed_files(self):
        src = self.write("p/tb_log.sv", "module tb_log;\nendmodule\n")
        p = Project.open(src.parent)
        plan = Suite("检查", [Scenario("检查", "tb_log", check=True)])
        _, first = run_suite(p, plan, self.root / "a")
        self.assertEqual(first["status"], "checked")
        src.write_bytes(src.read_bytes() + b"\n")
        _, second = run_suite(p, plan, self.root / "a", baseline=first)
        self.assertFalse(second["cases"][0]["same_inputs"])
        self.assertRaises(ValueError, run_suite, p, plan, self.root / "b", selected=["bad"])

    def test_cancel_pending(self):
        stop = threading.Event()
        stop.set()
        _, data = run_suite(self.project, self.plan, self.root / "stop", cancel=stop)
        self.assertEqual(data["exit_code"], 130)
        self.assertEqual(data["counts"], {"skipped": 5})

    def test_command_retry(self):
        plan = Suite("失败回放", [self.plan.cases[0], replace(self.plan.cases[-1], enabled=True)])
        path = self.root / "suite.json"
        plan.save(path)
        output = self.root / "ci"
        self.assertEqual(command(self.project.root, path, output), 1)
        first = Path(json_data(output / "latest.json")["report"])
        self.assertEqual(command(self.project.root, path, output, retry=first), 1)
        second = Path(json_data(output / "latest.json")["report"])
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())
        self.assertEqual(len(json_data(second)["cases"]), 1)
        self.assertEqual(command(self.project.root, path, output, only=["定向握手"]), 0)
        self.assertEqual(command(self.project.root, path, output, only=["未知"]), 2)


class SuiteWindow(GuiCase):
    def test_results_and_replay(self):
        w = self.view(Studio(example_directory(stream=True)), 1350, 820)
        until(lambda: w.project and not w.loading)
        d = self.view(SuiteDialog(w), 1080, 686)
        self.assertEqual(d.table.rowCount(), 4)
        self.assertIn("5 项", d.message.text())
        d.execute(["随机反压#7"])
        until(lambda: d.job is None, limit=60)
        self.assertEqual(d.report["status"], "passed", d.message.text())
        self.assertEqual(d.states.rowCount(), 1)
        self.assertIn("seed=7", d.log.toPlainText())
        self.assertTrue(d.single.isEnabled())
        d.run_one()
        until(lambda: d.job is None, limit=60)
        self.assertTrue(d.report["cases"][0]["same_inputs"])
        self.assertTrue(d.html.isEnabled())
        d.open_result(False)
        self.assertEqual(d.record[0].status, "passed")
        self.assertEqual(d.result(), d.Accepted)
        self.assertFalse(d.isVisible())

    def test_case_dialog(self):
        d = self.view(CaseDialog(None, Scenario("输入", "tb"), ["tb", "test_a"], set()), 710, 530)
        d.seeds.setText("3，5, 7")
        d.backend.setCurrentIndex(2)
        self.assertFalse(d.wave.isEnabled())
        d.accept()
        self.assertEqual(d.value.seeds, [3, 5, 7])
        self.assertEqual(d.value.engine, "both")
