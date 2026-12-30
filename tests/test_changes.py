from unittest.mock import patch

from PyQt5.QtCore import Qt
from tests.base import TempCase
from tests.test_ui import GuiCase, until
from studio.changes import Search, search_changes, rename_changes, check_preview, Plan, Edit
from studio.project import Project
from studio.storage import read_source
from studio.ui.changes import ChangesDialog


class ProjectChanges(TempCase):
    def test_code_only_and_regex(self):
        path = self.write("rtl/模块.sv", '// ch2\n/* ch1\nch3 */ "ch4" 🔧 ch5 CH6 ch7_next $ch9\n')
        self.write("ip/block_stub.v", "// ch4\n")
        self.write("sim/tb_x.sv", "// ch4\n")
        p = Project.open(self.root)
        q = Search(r"ch(\d)", "item$1$$", word=True, case=False, regex=True, code_only=True)
        found = search_changes(p, {}, q)
        self.assertEqual(found.total, 2)
        self.assertEqual(found.plans[0].edits[0].col, 17)
        self.assertIn('"ch4" 🔧 item5$ item6$ ch7_next $ch9', found.plans[0].apply())
        self.assertIn("item5$ CH6", found.plans[0].apply([0]))
        self.assertEqual(search_changes(p, {path: "// ch4"}, Search("ch4", "ch7")).total, 2)
        self.assertEqual(search_changes(p, {}, Search("ch4", "ch7", pattern="rtl/*.sv")).total, 1)
        self.assertEqual(
            search_changes(p, {}, Search("ch4", "ch7", pattern="*.sv", exclude="sim/*")).total, 1
        )
        self.assertFalse(search_changes(p, {}, Search("ch", "ch")).total)
        with self.assertRaises(InterruptedError):
            search_changes(p, {}, q, lambda: True)

    def test_regex_guard(self):
        f = self.write("a.v", "wire clk;\n")
        p = Project.open(self.root)
        for pattern, sub in [("(?=wire)", "test"), ("a[", "x"), ("(a)", "$2")]:
            with self.assertRaises(ValueError):
                search_changes(p, {}, Search(pattern, sub, regex=True))
        plan = Plan(f, "abc", (Edit(0, 2, 1, 1, "z"), Edit(1, 2, 1, 2, "b")))
        self.assertRaises(ValueError, plan.apply)

    def pair(self, link):
        child = self.write(
            "cell.sv",
            "module unit_a(\n    input wire clk,\n    output wire value\n);\n\n\n"
            "    // 传递时钟状态，value 用于输出\n    assign value = clk;\n\nendmodule\n",
        )
        top = self.write(
            "sys.sv",
            "module sys;\n    // 仿真连线\n    reg clk;\n    wire value;\n\n\n"
            "    // 观察测试输出\n    unit_a u_test(\n"
            "        .clk  (clk  ),\n        " + link + "\n    );\n\nendmodule\n",
        )
        return Project.open(self.root), child, top

    def test_rename_cross_file_and_preflight(self):
        p, c, t = self.pair(".value(value)")
        rs = rename_changes(p, {}, t, 10, 12, "value", "result")
        out = {a.path: a.apply() for a in rs.plans}
        self.assertEqual(rs.total, 3)
        self.assertIn(".result(value)", out[t])
        self.assertIn("assign result = clk;", out[c])
        self.assertIn("value 用于", out[c])
        self.assertNotIn("result", read_source(t))
        before, after, new = check_preview(p, "sys", {}, out)
        self.assertEqual(before.errors, 0)
        self.assertEqual(after.errors, 0)
        self.assertFalse(new)
        local = rename_changes(p, {}, t, 10, 17, "value", "observed")
        self.assertEqual(len(local.plans), 1)
        self.assertIn(".value(observed)", local.plans[0].apply())
        for name in ("clk", "output", "0a", "value"):
            self.assertRaises(ValueError, rename_changes, p, {}, c, 3, 19, "value", name)
        self.assertRaises(ValueError, rename_changes, p, {}, c, 7, 22, "value", "result")

    def test_implicit_and_reject_wildcard(self):
        p, c, t = self.pair(".value")
        changes = rename_changes(p, {}, t, 10, 12, "value", "result")
        self.assertIn(".result(value)", next(a for a in changes.plans if a.path == t).apply())
        local = rename_changes(p, {}, t, 4, 12, "value", "observed")
        self.assertIn(".value(observed)", local.plans[0].apply())
        overlay = {t: read_source(t).replace(".value", ".*")}
        with self.assertRaisesRegex(ValueError, "具名连接"):
            rename_changes(p, overlay, c, 3, 19, "value", "data")
        overlay = {t: read_source(t).replace("endmodule", "    initial $display(u_test.value);\nendmodule")}
        with self.assertRaisesRegex(ValueError, "层次引用"):
            rename_changes(p, overlay, c, 3, 19, "value", "data")

    def test_module_name_and_comment(self):
        p, c, t = self.pair(".value(value)")
        plans = rename_changes(p, {}, c, 1, 9, "unit_a", "unit_b")
        self.assertEqual(plans.total, 2)
        self.assertIn("unit_b u_test", next(plan for plan in plans.plans if plan.path == t).apply())
        self.assertRaises(ValueError, rename_changes, p, {}, c, 7, 20, "value", "another")
        p.options.design = "unit_a"
        self.assertRaises(ValueError, rename_changes, p, {}, c, 1, 9, "unit_a", "unit_b")

    def test_decl_shadowing(self):
        p, c, t = self.pair(".value(value)")
        changed = {
            c: read_source(c).replace(
                "endmodule", "    initial begin\n        reg value;\n    end\nendmodule"
            )
        }
        with self.assertRaisesRegex(ValueError, "遮蔽"):
            rename_changes(p, changed, c, 3, 19, "value", "val_out")


class ReplaceWorkflow(GuiCase):
    def test_preview_apply_undo(self):
        w = self.window()
        ed = w.current()
        d = self.view(ChangesDialog(w))
        d.find.setText("count")
        d.word.setChecked(True)
        d.code_only.setChecked(True)
        d.replace.setText("event_count")
        d.start()
        until(lambda: d.job is None)
        self.assertTrue(d.batch, d.summary.text())
        self.assertTrue(d.apply.isEnabled())
        d.select_all(False)
        self.assertFalse(d.apply.isEnabled())
        d.select_all(True)
        d.items[0][0].setCheckState(0, Qt.Unchecked)
        until(lambda: not d.redraw.isActive())
        self.assertLess(sum(len(d.indices(i)) for i in d.items), d.batch.total)
        d.select_all(True)
        d.preflight()
        until(lambda: d.job is None)
        self.assertEqual(d.checked[1], 0)
        changes = d.get_changes()
        self.assertTrue(w.apply_changes(changes))
        self.assertIn("event_count", ed.toPlainText())
        self.assertNotIn("event_count", read_source(ed.path))
        self.assertTrue(w.undo_changes())
        self.assertEqual(ed.toPlainText(), ed.source.text)
        self.assertFalse(any(e.document().isModified() for e in w.all_editors()))
        self.assertFalse(w.undo_changes())
        d.reject()

    def test_rename_with_simulation(self):
        w = self.window()
        ed = w.current()
        d = self.view(ChangesDialog(w, (ed.path, 10, 26, "count")))
        d.replace.setText("event_count")
        d.start()
        until(lambda: d.job is None)
        self.assertTrue(d.batch, d.summary.text())
        d.accept()
        self.assertTrue(w.apply_changes(d.chosen))
        self.assertTrue(all(e.document().isModified() for e in w.all_editors()))
        self.assertTrue(w.save_all())
        w.launch()
        until(lambda: w.running is None, limit=60)
        self.assertIn("TEST_PASS 8 checks", w.log_context())
        self.assertTrue(w.undo_changes())
        self.assertTrue(ed.document().isModified())
        self.assertNotIn("event_count", ed.toPlainText())
        self.assertIn("event_count", read_source(ed.path))

    def test_reject_stale_editor(self):
        w = self.window()
        ed = w.current()
        data = {e.path: (e.toPlainText(), e.toPlainText() + "// 末行\n", 1) for e in w.all_editors()}
        w.all_editors()[-1].insertPlainText("// 外部改动\n")
        with patch.object(w, "warn") as warn:
            self.assertFalse(w.apply_changes(data))
            warn.assert_called_once()
        self.assertNotIn("末行", ed.toPlainText())
        data = {e.path: (e.toPlainText(), e.toPlainText() + "// 末行\n", 1) for e in w.all_editors()}
        self.assertTrue(w.apply_changes(data))
        ed.insertPlainText("// 随后编辑\n")
        self.assertFalse(w.undo_changes())
        self.assertIn("随后编辑", ed.toPlainText())
