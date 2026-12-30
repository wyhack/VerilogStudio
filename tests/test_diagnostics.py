"""Preserve warning counts, severity, navigation and explicit export across different runs."""

from __future__ import annotations

import io, json, csv
from unittest.mock import patch

from tests.test_ui import GuiCase
from tests.base import TempCase
from studio.diagnostics import Collection, compare, csv_data, sarif_data, hint_for, rule_id, SCHEMA, LIMIT
from studio.hdl import Issue
from studio.project import Project
from studio.runner import Result, Snapshot, history
from studio.simulate import Run
from studio.storage import save_json
from studio.ui.diagnostics import IssueReview, can_open


class Triage(TempCase):
    def setUp(self):
        super().setUp()
        self.f = self.write("rtl/带 空格/first.v", "module first;\nendmodule\n")
        self.p = Project.open(self.root / "rtl")
        self.a = Issue("警告", self.f, 2, "[VRFC 10-8389] size mismatch", 1, "XSim")
        self.b = Issue("错误", self.f, 1, "[VRFC 10-3283] index out of bounds", 13, "XSim")
        self.c = Issue("警告", self.f, 1, "[VRFC 10-3380] declared later", 1, "XSim")
        self.d = Issue("提示", None, 0, "@blocked{a}", 1, "本地")

    def test_round_trip(self):
        group = Collection({self.a: 128, self.b: 1, self.c: 4, self.d: 1}, 2)
        group.persist(self.root, self.p)
        again = Collection.read(self.root, self.p)
        self.assertEqual(group, again)
        prev = Collection({self.a: 40, self.c: 5, self.d: 1, Issue("错误", self.f, 1, "unknown module"): 1})
        rows = compare(again, prev)
        self.assertEqual([r.state for r in rows], ["新增", "次数增加", "次数减少", "仍有", "本次未见"])
        self.assertEqual(again.total, 136)
        self.assertEqual([hint_for(r.issue)[0] for r in rows[:3]], ["索引越界", "端口位宽", "声明顺序"])
        csvrows = list(csv.reader(io.StringIO(csv_data(rows, self.p).decode("utf-8-sig"))))
        self.assertEqual(csvrows[1][5:10], ["带 空格/first.v", "1", "13", "1", "0"])
        self.assertEqual(csvrows[4][10], "'@blocked{a}")
        sarif = json.loads(sarif_data(rows, self.p))["runs"][0]
        self.assertEqual(
            [r["baselineState"] for r in sarif["results"]],
            ["new", "updated", "updated", "unchanged", "absent"],
        )
        self.assertEqual(sarif["results"][3]["message"]["text"], "@blocked{{a}}")
        uri = sarif["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertIn("%20", uri)
        self.assertNotIn(self.root.as_posix(), uri)

    def test_actual_run_aggregation(self):
        self.p.options.backend = "XSim"
        r = Run(self.p, "first", tools=object())
        r.snapshot = Snapshot(self.p, self.root)
        r.snapshot.names["vs0001.v"] = self.f
        r.outfile = io.StringIO()
        for _ in range(400):
            r._output(b"WARNING: [VRFC 10-8389] size mismatch [src/vs0001.v:2]")
        r._output(b'WARNING: [XSIM 43-4099] "src/vs0001.v" Line 2. Module first lacks timescale')
        r._output(b"ERROR: [VRFC 10-3283] index out of bounds [src/vs0001.v:1:13]")
        items = r.result.diagnostics
        self.assertEqual(items.counts[self.a], 400)
        self.assertEqual(items.counts[self.b], 1)
        self.assertIn("out of bounds", r.first_failure)
        self.assertEqual(items.total, 402)
        extra = next(i for i in items.counts if rule_id(i) == "XSIM 43-4099")
        self.assertEqual((extra.path, extra.line, hint_for(extra)[0]), (self.f, 2, "时间单位"))

    def test_severe_errors_survive_many_warnings(self):
        c = Collection()
        for n in range(LIMIT + 30):
            c.add(Issue("警告", self.f, n + 1, str(n)))
        c.add(self.b)
        c.add(self.b)
        self.assertEqual((c.omitted, c.total, c.counts[self.b]), (30, LIMIT + 32, 2))
        other = Collection()
        other.merge(c)
        self.assertEqual(c, other)
        c.persist(self.root, self.p)
        self.assertEqual(Collection.read(self.root, self.p), c)

    def test_bad_imported_data_and_root_escape(self):
        outside = self.write("outside.v", "")
        for name in (
            "../outside.v",
            str(outside),
            r"\\invalid.invalid\share\outside.v",
            "C:target.v",
            "NUL.v",
            "../project.json",
            "other.exe",
        ):
            raw = {"kind": "警告", "source": "XSim", "path": name, "line": 3, "message": "read"}
            save_json(self.root / "diagnostics.json", {"format": SCHEMA, "items": [raw]})
            restored = next(iter(Collection.read(self.root, self.p).counts))
            self.assertIsNone(restored.path, name)
            self.assertFalse(can_open(self.p, restored))
        self.assertFalse(can_open(self.p, Issue("错误", outside, 1, "outside")))
        for k, v in (
            ("line", -2),
            ("occurrences", 0),
            ("column", True),
            ("path", []),
            ("message", {}),
            ("kind", None),
        ):
            save_json(self.root / "diagnostics.json", {"format": SCHEMA, "items": [dict(raw, **{k: v})]})
            with self.assertRaises(ValueError, msg=k):
                Collection.read(self.root, self.p)

    def test_invalid_history(self):
        folder = self.p.folder / "runs" / "20261229-000000"
        folder.mkdir(parents=True)
        v = {"status": "failed", "elapsed": 0.6, "backend": "Icarus", "top": "first", "mode": "仿真"}
        for key, bad in (
            ("elapsed", "nan"),
            ("elapsed", {}),
            ("top", ["top"]),
            ("status", []),
            ("queue_wait", -1),
            ("marker", {}),
            ("cpu_samples", [300]),
            ("stage", {}),
        ):
            save_json(folder / "result.json", dict(v, **{key: bad}))
            self.assertIsNone(Result.restore(folder), key)
            self.assertEqual(history(self.p), [])
        save_json(folder / "result.json", dict(v, wave="../outside.vcd"))
        self.assertIsNone(Result.restore(folder).wave)
        save_json(folder / "result.json", dict(v, wave="wave.vcd", failure_fs=15))
        (folder / "wave.vcd").write_bytes(b"")
        self.assertEqual(history(self.p)[0].wave, folder / "wave.vcd")
        self.assertEqual(history(self.p)[0].failure_fs, 15)


class TriageUI(GuiCase):
    def test_panel_filter_shortcuts_and_jump(self):
        w = self.window()
        path = w.current().path
        a = Issue("警告", path, 2, "[VRFC 10-8389] size mismatch", 1, "XSim")
        b = Issue("错误", path, 1, "wrong")
        r = w.results
        r.set_problems([a, b], Collection({a: 128, b: 1}))
        self.assertEqual(r.problems.data_at(0), b)
        self.assertEqual(r.problems.item(1, 1).text(), "128")
        r.problem_filter.setText("8389 位宽")
        self.assertEqual(r.problems.rowCount(), 1)
        r.next_problem(1)
        self.assertEqual(r.problems.data_at(), a)
        self.assertEqual(w.current().textCursor().blockNumber(), 1)
        r.priority.setCurrentIndex(1)
        self.assertFalse(r.problems.rowCount())
        r.clear_issue_filters()
        r.filter_issues()
        self.assertEqual(r.problems.rowCount(), 2)

    def test_filter_history_and_export(self):
        w = self.window()
        path = w.current().path
        a = Issue("警告", path, 2, "[VRFC 10-8389] port mismatch", 1, "XSim")
        b = Issue("错误", path, 1, "syntax error")
        rec = Result("demo", "XSim", "仿真", self.root, "failed")
        Collection({a: 13}).persist(self.root, w.project)
        rec.write()
        d = self.view(IssueReview(w, w.project, Collection({a: 3, b: 1}), [rec]), 1140, 680)
        d.previous.setCurrentIndex(1)
        self.assertEqual(d.grid.count(), 2)
        self.assertEqual(d.cards[2].text(), "4")
        self.assertEqual(d.cards[3].text(), "1")
        d.state.setCurrentText("次数减少")
        self.assertEqual(d.grid.selected().issue, a)
        self.assertIn("位数", d.details.toPlainText())
        d.search.setText("XSim 8389")
        for ext in ("sarif", "csv"):
            path = self.root / ("triage." + ext)
            with patch("studio.ui.diagnostics.QFileDialog.getSaveFileName", return_value=(str(path), "")):
                d.export(ext)
            self.assertTrue(path.is_file())
            self.assertIn("8389", path.read_text("utf-8"))
            self.assertNotIn("syntax error", path.read_text("utf-8"))
        d.search.setText("not-present")
        self.assertFalse(d.locate.isEnabled())
        self.assertFalse(d.export_csv.isEnabled())
        d.search.clear()
        d.locate.click()
        self.assertEqual(d.target, (a, False))

    def test_corruption_does_not_leave_stale_results(self):
        w = self.window()
        rec = Result("demo", "XSim", "仿真", self.root, "failed")
        a = Issue("警告", w.current().path, 2, "port mismatch", 1, "XSim")
        Collection({a: 4}).persist(self.root, w.project)
        d = self.view(IssueReview(w, w.project, Collection(), [rec], rec), 1100, 680)
        self.assertEqual(d.current.currentIndex(), 1)
        self.assertTrue(d.locate.isEnabled())
        (self.root / "diagnostics.json").write_bytes(b"[")
        d.refresh()
        self.assertFalse(d.grid.count())
        self.assertFalse(d.ai.isEnabled())
        self.assertFalse(d.export_csv.isEnabled())
        self.assertIn("快照", d.note.text())
