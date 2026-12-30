"""Paint caching must not change waveform data, cursor display or editor layout."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, patch

from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QRect, QSize
from PyQt5.QtGui import QColor, QImage, QPainter

from studio.ui.resizing import (
    WM_CANCELMODE, WM_DPICHANGED, WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE,
    WM_RESIZE_FRAME, WM_RESIZE_LAYOUT, WM_SIZE, WM_SIZING, _control_frame, fitted_window,
)
from studio.ui.webview import Surface
from studio.ui.wave import Canvas
from studio.vcd import Signal, Trace, Track
from tests.test_ui import GuiCase, QTest, until


class ResizeTests(GuiCase):
    def test_first_fit_accounts_for_title_bar_and_taskbar_on_scaled_desktops(self):
        for area, frame, client in (
            (QRect(0, 0, 1280, 688), QRect(4, 0, 1282, 710), QSize(1280, 688)),
            (QRect(-960, -90, 960, 516), QRect(3, 0, 1012, 657), QSize(1010, 640)),
            (QRect(64, 40, 1536, 826), QRect(5, 0, 1442, 852), QSize(1440, 826)),
        ):
            minimum, size, pos = fitted_window(area, frame, client, True)
            outer = QRect(pos, size + frame.size() - client)
            self.assertTrue(area.contains(outer))
            self.assertGreaterEqual(size.width() - minimum.width(), 100)
            self.assertGreaterEqual(size.height() - minimum.height(), 40)
            self.assertEqual((minimum, size, pos), fitted_window(area, outer, size, True))

    def test_user_can_span_two_monitors_without_automatic_recentering(self):
        area = QRect(-1920, 0, 1920, 1032)
        frame = QRect(-520, 20, 1402, 872)
        client = QSize(1400, 840)
        self.assertEqual(fitted_window(area, frame, client, False),
                         (QSize(1010, 640), client, QPoint(-520, 20)))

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

    def test_focus_notification_does_not_cancel_an_in_progress_drag(self):
        w = self.window()
        resize = w.live_resize
        with patch.object(type(resize), "_visible_page", lambda self: object()):
            resize.message(WM_ENTERSIZEMOVE)
            QCoreApplication.sendEvent(w, QEvent(QEvent.ActivationChange))
            self.assertTrue(resize.armed)
            resize.message(WM_SIZING)
            controls = resize.controls
            self.assertIsNotNone(controls)
            QCoreApplication.sendEvent(w, QEvent(QEvent.ActivationChange))
            self.assertIs(resize.controls, controls)
            self.assertTrue(resize.idle.isActive())
            resize.message(WM_CANCELMODE)
            self.assertTrue(w.updatesEnabled())
            self.assertFalse(resize.in_loop or resize.armed or resize.idle.isActive())

    def test_one_outstanding_frame_and_discard_on_cancel_or_dpi_change(self):
        w = self.window()
        resize = w.live_resize
        with (patch.object(type(resize), "_visible_page", lambda self: object()),
              patch("studio.ui.resizing._post", return_value=True) as post):
            for code in (WM_CANCELMODE, WM_DPICHANGED, WM_EXITSIZEMOVE):
                post.reset_mock()
                resize.message(WM_ENTERSIZEMOVE)
                resize.message(WM_SIZING)
                for _ in range(25):
                    resize.schedule()
                self.assertTrue(resize.pending)
                post.assert_called_once_with(int(w.winId()), WM_RESIZE_FRAME, 0, 0)
                resize.message(code)
                self.assertFalse(resize.pending or resize.armed or resize.idle.isActive())
                self.assertTrue(w.updatesEnabled())
                resize.message(WM_RESIZE_FRAME)
                self.assertIsNone(resize.controls)

    def test_unavailable_or_blank_control_buffer_uses_qt(self):
        w = self.window()
        page = SimpleNamespace(handle=1, api=SimpleNamespace(vs_webview_controls=Mock(return_value=0)))
        image = _control_frame(w, page)
        page.api.vs_webview_controls.assert_called_once()
        self.assertFalse(image.isNull())
        self.assertEqual(image.devicePixelRatioF(), w.devicePixelRatioF())
        self.assertEqual(image.size(), w.grab().size())
        with patch("studio.ui.resizing.MAX_PIXELS", 1):
            self.assertEqual(_control_frame(w, page).size(), image.size())
        page.api.vs_webview_controls.assert_called_once()

    def test_no_native_message_pump_still_recovers(self):
        w = self.window()
        resize = w.live_resize
        with (patch.object(type(resize), "_visible_page", lambda self: object()),
              patch("studio.ui.resizing._post", return_value=False)):
            resize.message(WM_ENTERSIZEMOVE)
            resize.message(WM_SIZING)
            with patch.object(type(resize.controls), "paint", lambda self: False):
                resize.schedule()
                self.assertTrue(resize.repaint.isActive())
                until(w.updatesEnabled)
            self.assertFalse(resize.pending or resize.armed)

    def test_reversal_to_same_size_keeps_one_preview_after_queued_layout(self):
        w = self.window()
        r = w.live_resize
        size = (w.height() << 16) | w.width()
        with (patch.object(type(r), "_visible_page", lambda self: object()),
              patch("studio.ui.resizing._post", return_value=True) as post,
              patch("studio.ui.resizing._send") as send):
            r.message(WM_ENTERSIZEMOVE)
            r.message(WM_SIZING)
            r.schedule()
            for delta in (35, 10, 0):
                self.assertTrue(r.queue_size(0, size + delta))
            r.message(WM_RESIZE_FRAME)
            self.assertTrue(r.pending)
            r.message(WM_RESIZE_LAYOUT)
            send.assert_called_once_with(int(w.winId()), WM_SIZE, 0, size)
            self.assertEqual([c.args[1] for c in post.call_args_list],
                             [WM_RESIZE_FRAME, WM_RESIZE_LAYOUT, WM_RESIZE_FRAME])
            with patch.object(type(r), "draw") as draw:
                r.message(WM_RESIZE_FRAME)
                draw.assert_called_once()
            r.message(WM_EXITSIZEMOVE)
            self.assertTrue(w.updatesEnabled())

    def test_pending_layout_on_release_cancel_dpi_or_maximize(self):
        w = self.window()
        r = w.live_resize
        size = (w.height() << 16) | w.width()
        with (patch.object(type(r), "_visible_page", lambda self: object()),
              patch("studio.ui.resizing._post", return_value=True),
              patch("studio.ui.resizing._send") as send):
            for code in (WM_EXITSIZEMOVE, WM_CANCELMODE, WM_DPICHANGED, WM_SIZE):
                send.reset_mock()
                r.message(WM_ENTERSIZEMOVE)
                r.message(WM_SIZING)
                self.assertTrue(r.queue_size(0, size))
                if code == WM_SIZE:
                    self.assertFalse(r.queue_size(2, size))
                    send.assert_not_called()
                else:
                    r.message(code)
                    send.assert_called_once_with(int(w.winId()), WM_SIZE, 0, size)
                self.assertTrue(w.updatesEnabled())
                self.assertIsNone(r.queued_size)
                self.assertFalse(r.pending or r.delivering_size or r.armed)
                self.assertEqual(r.in_loop, code == WM_DPICHANGED)
                send.reset_mock()
                r.message(WM_RESIZE_LAYOUT)
                r.message(WM_EXITSIZEMOVE)
                send.assert_not_called()

    def test_scaled_bounds_snap_edges_and_support_the_previous_host(self):
        w = self.window()
        page = Surface(w.groups[0])
        page.setGeometry(3, 5, 317, 113)
        point = page.mapTo(w, QPoint())
        x, y = point.x(), point.y()
        plain, scaled = Mock(), Mock()
        page.handle = 1
        try:
            with patch.object(type(w), "devicePixelRatioF", return_value=1.25):
                edges = tuple(int(v * 1.25 + 0.5) for v in (x, y, x + 317, y + 113))
                page.api = SimpleNamespace(vs_webview_bounds=plain, vs_webview_scaled_bounds=scaled)
                page.bounds(hidden=True)
                scaled.assert_called_once_with(1, 0, *edges, 1.25)
                plain.assert_not_called()
                page.api = SimpleNamespace(vs_webview_bounds=plain)
                page.bounds(hidden=True)
                plain.assert_called_once_with(1, 0, *edges)
        finally:
            page.handle = None

    def test_many_native_notifications_share_one_delivery_timer(self):
        w = self.window()
        page = Surface(w.groups[0])
        page.api = Mock()
        page.handle = 1
        page.api.vs_webview_receive.return_value = None
        page.api.vs_webview_error.return_value = None
        for _ in range(80):
            page.notify_messages()
        self.assertTrue(page.delivery.isActive())
        until(lambda: not page.delivery.isActive())
        page.api.vs_webview_receive.assert_called_once_with(1)
        page.notify_messages()
        page.shutdown()
        self.assertFalse(page.delivery.isActive())
        self.assertFalse(page.bounds_pending)
        page.api.vs_webview_close.assert_called_once_with(1)
