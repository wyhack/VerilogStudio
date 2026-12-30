"""The source, document history, and project analysis follow files across split views."""

from __future__ import annotations
from unittest.mock import patch
from PyQt5 import sip
from PyQt5.QtCore import Qt
from tests.test_ui import GuiCase, QTest, until, Studio
from studio.storage import read_source
from studio.ui.dialogs import Settings
from studio.runner import Snapshot, Tools
from studio.simulate import _steps


class SplitViews(GuiCase):
    def test_shared_undo_save_and_close(self):
        w = self.window()
        first = w.current()
        old = first.toPlainText()
        first.insertPlainText("// 已修改\n")
        right = w.split_current()
        self.assertEqual(len(w.all_views()), 3)
        self.assertEqual(len(w.all_editors()), 2)
        self.assertIs(first.document(), right.document())
        self.assertIs(first.highlighter, right.highlighter)
        self.assertTrue(right.document().isModified())
        first.goto(4)
        right.goto(18)
        self.assertEqual(first.textCursor().blockNumber(), 3)
        right.insertPlainText("    ")
        self.assertEqual(first.toPlainText(), right.toPlainText())
        right.undo()
        self.assertEqual(first.toPlainText(), "// 已修改\n" + old)
        self.assertTrue(all("●" in g.tabText(g.indexOf(g.view_for(first.path))) for g in w.groups))
        with patch.object(w, "safe_to_leave", side_effect=AssertionError("duplicate view asked to save")):
            w.close_view(first)
        QTest.qWait(80)
        self.assertTrue(sip.isdeleted(first))
        self.assertTrue(right.document().isModified())
        right.undo()
        self.assertEqual(right.toPlainText(), old)
        right.redo()
        self.assertTrue(w.save_all())
        self.assertEqual(read_source(right.path), "// 已修改\n" + old)

    def test_switch_move_close_different_documents(self):
        w = self.window()
        dut = w.current()
        w.cycle(1)
        tb = w.current()
        tb.goto(6)
        w.move_current()
        self.assertIs(w.groups[0].currentWidget(), dut)
        self.assertIs(w.groups[1].currentWidget(), tb)
        self.assertIs(w.current(), tb)
        self.assertEqual(tb.textCursor().blockNumber(), 5)
        w.focus_group(0)
        self.assertIs(w.current(), dut)
        QTest.mouseClick(tb.viewport(), Qt.LeftButton)
        until(lambda: w.current() is tb)
        w.open_file(dut.path, 11)
        self.assertIs(w.current(), dut)
        self.assertEqual(dut.textCursor().blockNumber(), 10)
        w.close_tab()
        self.assertFalse(w.split_open())
        self.assertIs(w.editors, w.groups[0])
        self.assertIs(w.current(), tb)
        self.assertTrue(tb.isVisible())
        w.close_tab()
        self.assertEqual(w.edit_stack.currentIndex(), 1)
        self.assertIsNone(w.current())
        w.open_file(w.project.files[0])
        self.assertTrue(w.current().isVisible())

    def test_shortcut_and_independent_search(self):
        w = self.window()
        one = w.current()
        QTest.keyClick(one, Qt.Key_Backslash, Qt.ControlModifier)
        until(w.split_open)
        two = w.current()
        self.assertIsNot(one, two)
        w.find_bar.present(True)
        w.find_bar.query.setText("rst_n")
        w.focus_group(0)
        self.assertTrue(w.find_bar.isHidden())
        w.find_bar.present()
        w.find_bar.query.setText("carry")
        self.assertNotEqual(len(one.search), 0)
        self.assertTrue(all(c.selectedText() == "carry" for c in one.search))
        self.assertTrue(all(c.selectedText() == "rst_n" for c in two.search))
        w.focus_group(1)
        self.assertEqual(w.find_bar.query.text(), "rst_n")
        w.find_bar.dismiss()
        self.assertFalse(two.search)
        self.assertTrue(one.search)
        w.rotate_groups()
        self.assertEqual(w.editor_splitter.orientation(), Qt.Vertical)
        w.join_groups()
        self.assertIs(w.current(), two)
        self.assertFalse(w.split_open())
        self.assertFalse(w.current().document().isModified())

    def test_reopen_split_layout(self):
        w = self.window()
        loc = w.project.location
        a = w.current()
        b = w.split_current()
        a.goto(8, 4)
        b.goto(21, 9)
        w.rotate_groups()
        w.editor_splitter.setSizes([183, 333])
        w.remember_tabs()
        self.assertEqual(w.state["sessions"][str(loc)]["focus"], 1)
        self.assertTrue(w.close())
        self.windows.remove(w)
        w.deleteLater()
        QTest.qWait(100)
        restored = self.view(Studio(loc), 1400, 920)
        until(lambda: restored.current() and not restored.loading)
        self.assertTrue(restored.split_open())
        left, right = restored.groups
        self.assertIs(restored.editors, right)
        self.assertIs(left.currentWidget().document(), right.currentWidget().document())
        self.assertEqual([g.currentWidget().textCursor().blockNumber() + 1 for g in restored.groups], [8, 21])
        self.assertEqual(restored.editor_splitter.orientation(), Qt.Vertical)
        sizes = restored.editor_splitter.sizes()
        self.assertLess(*sizes)

    def test_edits_across_documents_are_indexed_and_undone(self):
        w = self.window()
        left = w.current()
        w.cycle(1)
        right = w.move_current()
        original = {e.path: e.toPlainText() for e in w.all_editors()}
        left.appendPlainText("\nmodule view_a;\nendmodule\n")
        right.appendPlainText("\nmodule view_b;\nendmodule\n")
        w.focus_group(0)
        until(lambda: "view_a" in w.index.modules and "view_b" in w.index.modules)
        self.assertTrue(
            w.apply_changes({e.path: (e.toPlainText(), original[e.path], 1) for e in w.all_editors()})
        )
        w.focus_group(1)
        clone = w.split_current()
        w.close_view(right)
        QTest.qWait(70)
        self.assertTrue(w.undo_changes())
        self.assertIn("module view_b", clone.toPlainText())
        self.assertIn("view_a", w.index.modules)
        self.assertIn("view_b", w.index.modules)

    def test_shared_external_merge_and_save_as(self):
        w = self.window()
        original = w.current()
        right = w.split_current()
        old = right.toPlainText()
        original.path.write_bytes(("// 磁盘外部\n" + old).encode("utf8"))
        w.check_external()
        self.assertEqual(right.toPlainText(), original.toPlainText())
        self.assertIs(right.source, original.source)
        self.assertFalse(right.has_conflict)
        self.assertFalse(right.document().isModified())
        right.goto(1)
        right.insertPlainText("// 新文件\n")
        other = original.path.with_name("another.sv")
        with patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(other), "")):
            self.assertTrue(w.save_as())
        self.assertTrue(original.document().isModified())
        self.assertTrue(other.read_bytes().startswith("// 新文件".encode()))
        self.assertNotIn("新文件", read_source(original.path))

    def test_dirty_discard_and_split_join_repeatedly(self):
        w = self.window()
        w.resize(1020, 660)
        for _ in range(6):
            e = w.split_current()
            e.goto(8)
            w.join_groups()
            QTest.qWait(20)
        self.assertEqual(len(w.all_views()), 2)
        ed = w.current()
        ed.insertPlainText("// 不保存\n")
        with patch.object(w, "safe_to_leave", return_value=False):
            self.assertFalse(w.close_view(ed))
        self.assertIs(ed, w.current())
        ed.document().setModified(False)

    def test_xsim_optimization_uses_explicit_settings(self):
        w = self.window()
        d = self.view(Settings(w, w.project, w.index, 4), 722, 594)
        self.assertEqual(d.xsim_opt.currentIndex(), 0)
        self.assertEqual(d.xsim_mt.currentIndex(), 0)
        d.xsim_opt.setCurrentIndex(1)
        d.xsim_mt.setCurrentIndex(1)
        d.apply()
        p = w.project
        p.options = d.options
        p.options.backend = "XSim"
        self.assertEqual(p.options.xsim_opt, 0)
        self.assertEqual(p.options.xsim_mt, 1)
        s = Snapshot(p, self.root)
        s.create("tb_pulse_counter", lambda: False)
        t = Tools(xsim="xsim", xvlog="xvlog", xelab="xelab")
        elab = dict(_steps(s, t, "tb_pulse_counter", True, lambda *_: None))["elaborate"]
        self.assertEqual(elab[elab.index("--mt") + 1], "off")
        self.assertIn("--O0",elab)
        self.assertNotIn("-debug", elab)
        p.options.xsim_mt = 65
        self.assertRaises(ValueError, p.options.validate)
        p.options.xsim_mt = 4
        p.options.xsim_opt = -2
        self.assertRaises(ValueError, p.options.validate)
