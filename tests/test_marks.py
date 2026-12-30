"""Annotations keep exact times, review state and signal references across re-runs."""

from unittest import TestCase
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from studio import layout
from studio.marks import Mark, decode, LIMIT
from studio.vcd import Trace
from studio.ui.marks import MarkEdit, MarksDialog
from tests.test_ui import GuiCase, until


class MarkTests(TestCase):
    def test_non_aligned_and_reverse(self):
        mark = Mark("回落", 10000, 3000, "tb.result", "参考")
        self.assertEqual((mark.start, mark.end), (3000, 10000))
        t = Trace(None, [], 1000, 11)
        self.assertEqual(mark.times(t), (10, 3))
        t.ticks_fs = 2000
        self.assertFalse(mark.available(t))
        self.assertRaises(ValueError, mark.times, t)
        t.ticks_fs = 1000
        t.begin = 4
        self.assertFalse(mark.available(t))
        self.assertTrue(Mark("时钟", 4000).available(t))

    def test_schema(self):
        a = Mark("A", 4)
        b = Mark("B", 409)
        self.assertEqual(decode([vars(b), vars(a)]), [a, b])
        for v in (
            None,
            1,
            {},
            [""],
            [{}],
            [vars(b)] * (LIMIT + 1),
            [{"a": 4, "label": " \n "}],
            [vars(a) | {"signal": 1}],
            [vars(a) | {"tag": "ok"}],
            [vars(a) | {"a": False}],
            [vars(a) | {"b": -1}],
        ):
            self.assertRaises(ValueError, decode, v)


class MarkWindow(GuiCase):
    def test_form_and_filter(self):
        c = self.window().results.wave.canvas
        c.b = 65000
        d = self.view(MarkEdit(c, c), 590, 296)
        d.text.setText("采样开始")
        d.first.setText(" 0.1111ns")
        d.accept()
        self.assertFalse(d.result())
        d.first.setText("101ns")
        d.kind.setCurrentText("已确认")
        d.accept()
        self.assertTrue(d.result())
        self.assertEqual(d.mark.times(c.trace), (101000, 65000))
        c.restore_marks([d.mark, Mark("无数据", 300000000)])
        c.adjust_bars()
        m = self.view(MarksDialog(c), 911, 474)
        self.assertEqual(m.table.rowCount(), 2)
        m.query.setText("无数据")
        self.assertFalse(m.jump.isEnabled())
        self.assertEqual(m.table.rowCount(), 1)
        m.delete()
        self.assertIsNone(m.current())
        m.query.clear()
        self.assertTrue(m.jump.isEnabled())
        m.locate()
        self.assertEqual(m.target, d.mark)
        self.assertEqual(len(c.marks), 2)

    def test_layout_and_pointer(self):
        w = self.window()
        wave = w.results.wave
        c = wave.canvas
        sig = next(s for s in c.signals if s.name == "count")
        marks = [
            Mark("使能", 35000000),
            Mark("溢出", 105000000, 115000000, sig.path, "异常"),
            Mark("仅旧版本", 210000000),
        ]
        profile = layout.capture(c)
        profile["marks_fs"] = [vars(m) for m in marks]
        self.assertIn("保留 1", layout.apply(c, profile))
        until(lambda: len(c.mark_hits) == 2)
        QTest.mouseClick(c.viewport(), Qt.LeftButton, pos=c.mark_hits[1][0].center())
        self.assertEqual((c.a, c.b), (105000, 115000))
        self.assertEqual(c.signals[c.active], sig)
        c.next_mark()
        self.assertEqual(c.a, 35000)
        self.assertIsNone(c.b)
        c.next_mark(False)
        self.assertEqual(c.b, 115000)
        self.assertEqual(layout.capture(c)["marks_fs"], profile["marks_fs"])
        self.assertRaises(ValueError, layout.apply, c, profile | {"marks_fs": [None]})
        self.assertEqual(c.marks, marks)
        wave.defaults()
        self.assertEqual(c.marks, marks)
        c.set_trace(c.trace)
        self.assertFalse(c.marks)
        self.assertEqual(c.header, 27)
