"""Navigation must keep drafts, history, signal cursors and lazy lists intact."""

from __future__ import annotations

from unittest import TestCase

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QDialog

from studio.navigation import Entry, parse_query, rank
from studio.ui.navigator import QuickNavigator
from tests.test_ui import GuiCase, until


class Queries(TestCase):
    def test_scopes_and_one_based_addresses(self):
        self.assertEqual(parse_query(r"C:\rtl\fsm.sv:123:9"), ("files", r"C:\rtl\fsm.sv", 123, 9))
        self.assertEqual(parse_query(":10"), ("files", "", 10, 1))
        self.assertEqual(parse_query(":0")[2], 0)
        self.assertEqual(parse_query("n:2:0")[2], 0)
        self.assertEqual(parse_query("# top"), ("modules", "top", 0, 1))
        self.assertEqual(parse_query("@count"), ("symbols", "count", 0, 1))
        self.assertEqual(parse_query(">wave"), ("commands", "wave", 0, 1))
        self.assertEqual(parse_query("abc:42", "commands")[1], "abc:42")
        self.assertEqual(parse_query("foo:3:2", "symbols")[1], "foo:3:2")

    def test_rank_paths_fuzzy_and_stable_cap(self):
        files = [
            Entry("tb_pulse.sv", "sim/tb_pulse.sv", 0, ".sv"),
            Entry("pulse.sv", "rtl/pulse.sv", 1, ".sv"),
            Entry("pulse.svh", "include/pulse.svh", 2, ".svh"),
        ]
        self.assertEqual([row.target for row in rank(files, "pulse.sv")[0]], [1, 2, 0])
        self.assertEqual(rank(files, r"RTL\p")[0][0].target, 1)
        self.assertEqual(rank(files, "inc svh")[0][0].target, 2)
        self.assertEqual(rank(files, "tbpls")[0][0].target, 0)
        self.assertEqual(rank(files, "unrelated"), ([], 0))
        many = [Entry("abc", "rtl", i, ".v") for i in range(1320)]
        top, count = rank(many, "abc")
        self.assertEqual(count, 1320)
        self.assertEqual([row.target for row in top], list(range(250)))


class WorkbenchNavigation(GuiCase):
    def chooser(self, w, text, mode="files"):
        d = QuickNavigator(w, mode)
        d.show()
        self.windows.append(d)
        d.query.setText(text)
        QTest.qWait(30)
        return d

    def test_file_position_and_repeatable_history(self):
        w = self.window()
        initial = w.current()
        initial.goto(5, 4)
        d = self.chooser(w, "tb_pulse_counter.v:17:3")
        QTest.keyClick(d.query, Qt.Key_Return)
        self.assertEqual(d.result(), QDialog.Accepted)
        w.navigate_result(d)
        self.assertEqual(w.current().path.name, "tb_pulse_counter.v")
        self.assertEqual(w.current().textCursor().blockNumber(), 16)
        self.assertEqual(w.current().textCursor().positionInBlock(), 2)
        w.back()
        self.assertIs(initial, w.current())
        self.assertEqual(initial.textCursor().blockNumber(), 4)
        self.assertTrue(w.forward_button.isEnabled())
        w.forward()
        self.assertEqual(w.current().textCursor().blockNumber(), 16)
        w.back()
        w.jump((initial.path, 12, 1))
        self.assertFalse(w.redo_jumps)
        self.assertFalse(w.forward_button.isEnabled())

    def test_keyboard_scopes_cancel_and_disabled_command(self):
        w = self.window()
        d = self.chooser(w, "nothing_matches_here_394")
        self.assertEqual(d.model.rowCount(), 0)
        QTest.keyClick(d.query, Qt.Key_Return)
        self.assertTrue(d.isVisible())
        d.query.clear()
        QTest.keyClick(d.query, Qt.Key_Tab)
        self.assertEqual(d.active, "modules")
        d.query.setText("#pulse_counter")
        self.assertEqual(d.model.rows[0].name, "pulse_counter")
        d.query.setText("@count")
        self.assertEqual(d.active, "symbols")
        self.assertEqual(d.model.rows[0].name, "count")
        d.query.setText(">F11")
        self.assertEqual(d.active, "commands")
        self.assertIn(w.mode_actions["code"], [row.target for row in d.model.rows])
        QTest.keyClick(d.query, Qt.Key_Escape)
        self.assertIsNone(d.chosen)
        d = self.chooser(w, ">F11")
        row = next(i for i, r in enumerate(d.model.rows) if r.target is w.mode_actions["code"])
        d.choose(d.model.index(row))
        d.chosen.target.setEnabled(False)
        w.navigate_result(d)
        self.assertEqual(w.view_mode, "work")

    def test_split_and_stale_result(self):
        w = self.window()
        left = w.current()
        left.insertPlainText("// unsaved\n")
        d = self.chooser(w, "pulse_counter.v:9")
        QTest.keyClick(d.query, Qt.Key_Return, Qt.ControlModifier)
        self.assertTrue(d.split)
        w.navigate_result(d)
        self.assertTrue(w.split_open())
        self.assertIsNot(left, w.current())
        self.assertIs(left.document(), w.current().document())
        self.assertEqual(w.current().textCursor().blockNumber(), 8)
        w.join_groups()
        d = self.chooser(w, ":22")
        d.choose()
        d.project = object()
        before = w.current().textCursor().position()
        w.navigate_result(d)
        self.assertEqual(w.current().textCursor().position(), before)

    def test_focus_views_restore_visibility_and_buffers(self):
        w = self.window()
        ed = w.current()
        w.results.tabs.setCurrentIndex(2)
        w.say("view check")
        ed.insertPlainText("// unsaved\n")
        position = ed.textCursor().position()
        canvas = w.results.wave.canvas
        canvas.a = 23
        canvas.b = 34
        before = w._capture_layout()
        w.mode_actions["code"].trigger()
        self.assertFalse(w.results.isVisible())
        self.assertTrue(w.editor_area.isVisible())
        self.assertFalse(w.side.isVisible())
        w.mode_buttons["wave"].click()
        self.assertTrue(w.results.isVisible())
        self.assertFalse(w.editor_area.isVisible())
        self.assertEqual(w.results.tabs.currentIndex(), 0)
        w.mode_actions["wave"].trigger()
        self.assertEqual(w.view_mode, "work")
        self.assertTrue(w.side.isVisible())
        self.assertEqual(w.results.tabs.currentIndex(), before["page"])
        self.assertTrue(w.editor_area.isVisible())
        self.assertEqual((canvas.a, canvas.b), (23, 34))
        self.assertIs(w.current(), ed)
        self.assertEqual(ed.textCursor().position(), position)
        self.assertTrue(ed.document().isModified())
        self.assertEqual(w.state_text.text(), before["notice"])
        w.switch_view("wave")
        w.jump((ed.path, 10, 1))
        self.assertTrue(w.editor_area.isVisible())
        self.assertEqual(w.view_mode, "work")

    def test_deferred_trees_and_non_destructive_filter(self):
        w = self.window()
        side = w.side
        self.assertEqual(side.outline.topLevelItemCount(), 0)
        self.assertEqual(side.benches.count(), 0)
        w.show_side(2)
        root = next(
            side.outline.topLevelItem(i)
            for i in range(side.outline.topLevelItemCount())
            if side.outline.topLevelItem(i).text(0) == "pulse_counter"
        )
        self.assertEqual(root.childCount(), 0)
        root.setExpanded(True)
        self.assertGreater(root.childCount(), 0)
        side.filter.setText("carry")
        self.assertGreater(side.outline.topLevelItemCount(), 0)
        side.filter.setText("no_match_93822")
        self.assertTrue(side.no_modules.isVisible())
        side.filter.clear()
        self.assertTrue(
            any(side.outline.topLevelItem(i).isExpanded() for i in range(side.outline.topLevelItemCount()))
        )
        w.show_side(3)
        self.assertGreaterEqual(side.benches.count(), 2)
        side.benches.item(0).setCheckState(Qt.Unchecked)
        w.show_side(0)
        side.set_index(w.index)
        self.assertTrue(side._bench_dirty)
        w.show_side(3)
        self.assertEqual(side.benches.item(0).checkState(), Qt.Unchecked)
        w.resize(1010, 680)
        until(w.compact_search.isVisible)
        self.assertLess(w.stop_button.mapTo(w, w.stop_button.rect().topRight()).x(), w.width())
