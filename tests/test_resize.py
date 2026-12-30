"""Paint caching must not change waveform data, cursor display or editor layout."""

from __future__ import annotations

from unittest.mock import patch

from PyQt5.QtGui import QColor, QImage, QPainter

from studio.ui.resizing import WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE, WM_SIZING
from studio.ui.wave import Canvas
from studio.vcd import Signal, Trace, Track
from tests.test_ui import GuiCase, QTest, until


class ResizeTests(GuiCase):
    def wave(self):
        track = Track()
        for i in range(256):
            track.push(i, format(i, "08b"))
        signals = [Signal("tb.v" + str(i), "v" + str(i), 8, track) for i in range(60)]
        trace = Trace(self.root / "mock.vcd", signals, 1000, 255, segmented=True)
        c = self.view(Canvas(), 840, 288)
        c.set_trace(trace)
        c.show_time(66)
        until(c.has_frame)
        return c

    @staticmethod
    def rendered(c):
        image = QImage(c.viewport().size(), QImage.Format_RGB32)
        image.fill(QColor("#000000"))
        painter = QPainter(image)
        try:
            c._draw(painter)
        finally:
            painter.end()
        return image

    def test_activity_keeps_quiet_spans_and_unknowns(self):
        # The final interval of the first block is deliberately long.
        # Neither a block shortcut nor a pixel lookup may cross that gap.
        track = Track()
        for i in range(4096):
            value = "xx" if i == 2222 else "zz" if i == 2221 else format(i % 4, "02b")
            track.push(i if i < 512 else i + 4096, value)
        before = (list(track.t), list(track.v))
        self.assertEqual(track.activity_span(-1, 0, 4), (0, 1))
        for indexed in (False, True):
            if indexed:
                track.prepare_activity()
            self.assertEqual(track.activity_span(510, 600, 4), (511, 0))
            self.assertEqual(track.activity_span(2220, track.t[2222], 4), (2222, 2))
            self.assertEqual(track.activity_span(2220, track.t[2224], 4), (2224, 1))
            self.assertEqual(track.at(3245), track.v[511])
            self.assertEqual(track.at(track.t[2222]), "xx")
        self.assertEqual((list(track.t), track.v), before)
        self.assertIsNotNone(track.activity)
        track.push(track.t[-1], "zz")
        self.assertIsNone(track.activity)
        self.assertEqual(track.v[-1], "zz")
        self.assertEqual(len(track.t), 4096)
        self.assertRaises(InterruptedError, track.prepare_activity, lambda: True)
        self.assertIsNone(track.activity)

    def test_dense_bands_agree_with_unindexed_samples(self):
        # Check both a full scan and the index at 512-event and 16K boundaries.
        track = Track()
        for i in range(33291):
            tick = i * 5 + (i // 4907) * 137
            value = "zz" if i % 8193 == 512 else "xx" if i % 12289 == 0 else str(i % 2)
            track.push(tick, value)
        track.prepare_activity()
        for i in range(0, len(track.v) - 1, 29):
            for step in (1.0, 6.0, 180.0):
                end, style = track.activity_span(i, track.t[i] + step, step)
                self.assertLessEqual(end, len(track.v) - 1)
                self.assertGreater(end, i)
                expected = set(track.v[i:end])
                self.assertEqual(style, 1 if "xx" in expected else 2 if "zz" in expected else 0)
                if end != i + 1:
                    self.assertTrue(all(track.t[k + 1] - track.t[k] <= step for k in range(i, end)))

    def test_dense_render_keeps_short_unknown_and_stable_gap(self):
        track = Track()
        for i in range(16001):
            change = i if i < 8100 else i + 5000
            track.push(change, "x" if i == 1577 else "z" if i == 3984 else str(i % 2))
        track.prepare_activity()
        trace = Trace(self.root / "edges.vcd", [Signal("top.flag", "flag", 1, track)], 1000, 21000)
        c = self.view(Canvas(), 920, 220)
        c.set_trace(trace)
        c.show_time(20000)
        until(c.has_frame)
        image = self.rendered(c)
        y = c.header + c.rh // 2

        def neighborhood(when):
            x = round(c.px(when))
            return [image.pixelColor(k, y) for k in range(x - 2, x + 3)]

        self.assertTrue(any(p.red() > p.green() + 26 for p in neighborhood(1577)))
        self.assertTrue(any(p.blue() > p.green() and p.green() > 110 for p in neighborhood(3984)))
        self.assertTrue(any(p.green() > p.red() + 50 for p in neighborhood(5600)))
        self.assertTrue(all(p.green() < 85 for p in neighborhood(10500)))
        c.show_time(1576)
        c.edge(1)
        self.assertEqual((c.a, track.at(c.a)), (1577, "x"))
        c.edge(1)
        self.assertEqual((c.a, track.at(c.a)), (1578, "0"))
        c.edge(-1)
        self.assertEqual(c.a, 1577)

    def test_exposure_reuses_frame_and_data_changes_refresh_it(self):
        c = self.wave()
        initial = c._frame[0].cacheKey()
        c.viewport().repaint()
        self.assertEqual(initial, c._frame[0].cacheKey())
        c.set_radix(2, c.signals[0].path)
        self.assertFalse(c.has_frame())
        until(c.has_frame)
        self.assertNotEqual(initial, c._frame[0].cacheKey())
        c.reorder(1, -1)
        self.assertFalse(c.has_frame())
        until(c.has_frame)
        self.assertEqual(c.signals[0].name, "v1")
        c.verticalScrollBar().setValue(80)
        self.assertFalse(c.has_frame())
        until(c.has_frame)
        c.show_time(17)
        until(c.has_frame)
        self.assertEqual(c.a, 17)

    def test_resize_releases_full_resolution_and_preserves_state(self):
        c = self.wave()
        c.zoom(0.6)
        c.b = 82
        c.verticalScrollBar().setValue(100)
        until(c.has_frame)
        old = c._frame[0].cacheKey()
        capture = (c.left, c.span, c.a, c.b, c.active, c.verticalScrollBar().value())
        c.resize(656, 305)
        c.viewport().repaint()
        self.assertTrue(c._settle.isActive())
        self.assertEqual(old, c._frame[0].cacheKey())
        self.assertNotEqual(c._frame[1], c.viewport().size())
        c.finish_resize()
        until(lambda: c._frame[1] == c.viewport().size())
        self.assertFalse(c._settle.isActive())
        self.assertEqual(capture, (c.left, c.span, c.a, c.b, c.active, c.verticalScrollBar().value()))
        self.assertEqual(c._frame[0].toImage().convertToFormat(QImage.Format_RGB32), self.rendered(c))

    def test_idle_recovery_and_trace_replacement(self):
        c = self.wave()
        c.resize(678, 311)
        c.viewport().repaint()
        until(lambda: not c._settle.isActive() and c._frame[1] == c.viewport().size())
        self.assertEqual(c._frame[0].toImage().convertToFormat(QImage.Format_RGB32), self.rendered(c))
        c.resize(935, 255)
        c.viewport().repaint()
        c.set_trace(Trace(self.root / "other.vcd", c.signals[:1], 1000, 255, segmented=True))
        c.viewport().repaint()
        self.assertEqual(len(c.signals), 1)
        self.assertTrue(c.has_frame())
        self.assertFalse(c._settle.isActive())
        self.assertEqual(c._frame[1], c.viewport().size())

    def test_classic_never_stops_painting_and_toolbars_follow_width(self):
        w = self.window()
        self.assertFalse(w.web_available)
        r = w.live_resize
        r.message(WM_ENTERSIZEMOVE)
        r.message(WM_SIZING)
        self.assertTrue(w.updatesEnabled())
        self.assertIsNone(r.controls)
        self.assertTrue(w.quick.isVisible())
        w.resize(1030, 720)
        until(w.quick.isHidden)
        self.assertEqual(w.brand.text(), "Verilog")
        first = w.current()
        self.assertTrue(first.gutter.isVisible())
        w.split_current()
        QTest.qWait(100)
        self.assertTrue(all(g.join_btn.isVisible() for g in w.groups))
        w.resize(1520, 865)
        r.message(WM_EXITSIZEMOVE)
        until(w.quick.isVisible)
        self.assertEqual(w.brand.text(), "Verilog Studio")
        self.assertTrue(w.updatesEnabled())
        self.assertTrue(first.updatesEnabled())

    def test_failed_presentation_does_not_leave_painting_disabled(self):
        w = self.window()
        r = w.live_resize
        with patch.object(type(r), "_visible_page", lambda self: object()):
            r.message(WM_ENTERSIZEMOVE)
            r.message(WM_SIZING)
            self.assertIsNotNone(r.controls)
            self.assertFalse(w.updatesEnabled())
            with patch.object(type(r.controls), "paint", lambda self: False):
                r.draw()
            self.assertTrue(w.updatesEnabled())
            self.assertIsNone(r.controls)
            self.assertFalse(r.armed)

    def test_missed_release_recovers_and_new_resize_still_works(self):
        w = self.window()
        r = w.live_resize
        with patch.object(type(r), "_visible_page", lambda self: object()):
            r.message(WM_ENTERSIZEMOVE)
            r.message(WM_SIZING)
            self.assertFalse(w.updatesEnabled())
            until(w.updatesEnabled, 3)
            self.assertIsNone(r.controls)
            r.message(WM_SIZING)
            self.assertFalse(w.updatesEnabled())
            r.message(WM_EXITSIZEMOVE)
            self.assertTrue(w.updatesEnabled())
            self.assertFalse(r.armed)
