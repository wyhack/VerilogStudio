from studio.project import Project
from studio.runner import Result, Snapshot
from studio.snapshot_diff import inspect_run, render_change
from studio.storage import json_data, save_json
from tests.base import TempCase


class SnapshotTests(TempCase):
    def setUp(self):
        super().setUp()
        self.original = '`include "路径/config.vh"\r\n// 测试模块\r\nmodule demo;\r\nendmodule\r\n'
        self.source = self.write("demo.v", self.original, "gbk")
        self.header = self.write("路径/config.vh", "`define EXPECTED 1\n")
        self.project = Project.open(self.root)
        self.project.options.top = "demo"
        self.folder = self.project.folder / "runs" / "check"
        self.folder.mkdir(parents=True)
        self.r = Result("demo", "Icarus", "检查", self.folder, status="checked")
        self.snapshot = Snapshot(self.project, self.folder)
        self.snapshot.create("demo", lambda: False)

    def info(self, memory=None):
        return {ch.name: ch for ch in inspect_run(self.project, self.r, memory or {})}

    def test_includes_and_unsaved(self):
        self.assertEqual([c.state for c in self.info().values()], ["一致"] * 3)
        source = self.source.read_bytes()
        memory = {self.source: self.original.replace("\r\n", "\n").replace("demo", "demo2")}
        change = self.info(memory)["demo.v"]
        self.assertEqual(change.state, "已改动")
        self.assertEqual(change.location, "编辑器")
        diff, line = render_change(change, memory)
        self.assertIn("路径/config.vh", diff)
        self.assertNotIn("src/vs", diff)
        self.assertIn("+module demo2;", diff)
        self.assertEqual(line, 3)
        self.assertEqual(source, self.source.read_bytes())

    def test_unknown_record_corrupt_or_moved(self):
        stage = self.folder / self.snapshot.files[self.header]
        stage.write_text("changed", encoding="ascii")
        self.assertEqual(self.info()["路径/config.vh"].state, "未核验")
        unrelated = Project.open(self.root / "路径")
        self.assertRaises(ValueError, inspect_run, unrelated, self.r, {})
        manifest = self.folder / "snapshot.json"
        data = json_data(manifest)
        data["sources"][self.snapshot.files[self.source]] = "../secret.v"
        save_json(manifest, data)
        self.assertEqual(self.info()["../secret.v"].state, "未核验")

    def test_missing_and_excluded(self):
        self.project.options.excluded = ["demo.v"]
        self.assertEqual(self.info()["demo.v"].state, "移出编译")
        self.assertEqual(self.info()["编译与仿真选项"].state, "配置改动")
        self.header.rename(self.header.parent / "old.vh")
        result = self.info()["路径/config.vh"]
        self.assertEqual(result.state, "缺失")
        self.assertIn("-`define EXPECTED", render_change(result, {})[0])

    def test_cancel(self):
        self.assertRaises(InterruptedError, inspect_run, self.project, self.r, {}, lambda: True)
