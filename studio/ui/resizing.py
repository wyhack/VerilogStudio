"""Keep WebViews and the Qt layout live during a Win32 non-client border drag.

Only the static controls are cached, in process memory, for the duration of the
gesture. Each control is clipped to its real Qt geometry, never stretched. Qt
resumes normal painting on release, cancellation, timeout or any failed blit.
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
from ctypes import wintypes

from PyQt5 import sip
from PyQt5.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QImage, QPainter, QRegion
from PyQt5.QtWidgets import QWidget

MAX_PIXELS = 12 * 1024 * 1024
WM_SIZE = 0x05
WM_ENTERSIZEMOVE = 0x231
WM_SIZING = 0x214
WM_EXITSIZEMOVE = 0x232
WM_CANCELMODE = 0x1F
WM_DPICHANGED = 0x2E0
WM_RESIZE_FRAME = 0x8000 + 0x31A
WM_RESIZE_LAYOUT = 0x8000 + 0x31B


def _messenger(name, result):
    if os.name != "nt":
        return None
    fn = getattr(ctypes.WinDLL("user32", use_last_error=True), name)
    fn.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    fn.restype = result
    return fn


_post = _messenger("PostMessageW", wintypes.BOOL)
_send = _messenger("SendMessageW", ctypes.c_ssize_t)


def fitted_window(area, frame, client, initial):
    """Compute client size and frame origin in the screen's Qt coordinates."""
    chrome = (frame.size() - client).expandedTo(QSize(0, 0))
    # Leave a pixel on either side for rounding at fractional DPI. On a
    # small display allow the compact layout instead of hiding the status bar.
    limit = (area.size() - chrome - QSize(2, 2)).expandedTo(QSize(800, 450))
    # Retain room to grab all four borders even on a scaled laptop panel.
    minimum = (limit - QSize(128, 96)).boundedTo(QSize(1010, 640)).expandedTo(QSize(800, 450))
    size = client.boundedTo(limit).expandedTo(minimum)
    pos = frame.topLeft()
    if initial or size != client or not area.intersects(frame):
        outer = size + chrome
        x = min(pos.x(), area.x() + area.width() - outer.width())
        y = min(pos.y(), area.y() + area.height() - outer.height())
        pos = QPoint(max(area.left(), x), max(area.top(), y))
    return minimum, size, pos


def _box(widget, owner, ratio):
    point = widget.mapTo(owner, QPoint())
    if ratio == 1:
        return QRect(point, widget.size())
    # Use the same edge rounding as Surface.bounds. Two adjacent widgets
    # share a physical boundary even for an odd logical width at 125/150%.
    x, y = point.x(), point.y()
    left = int(x * ratio + 0.5)
    top = int(y * ratio + 0.5)
    return QRect(left, top, int((x + widget.width()) * ratio + 0.5) - left,
                 int((y + widget.height()) * ratio + 0.5) - top)


def _control_frame(win, page):
    read = getattr(getattr(page, "api", None), "vs_webview_controls", None)
    if read and page.handle:
        ratio = win.devicePixelRatioF()
        width, height = (int(v * ratio + 0.5) for v in (win.width(), win.height()))
        if 0 < width * height <= MAX_PIXELS:
            image = QImage(width, height, QImage.Format_RGB32)
            if not image.isNull() and read(page.handle, int(image.bits()), width, height):
                # Some virtual displays return all black even on success.
                if image.pixel(2, 2) & 0xFFFFFF:
                    image.setDevicePixelRatio(ratio)
                    return image
    return win.grab().toImage()


class _Controls:
    """Map static pixels to widgets. Splitters, heights and buttons remain under Qt's control."""

    def __init__(self, win, page=None):
        self.win = win
        self.source = _control_frame(win, page)
        if self.source.isNull():
            raise RuntimeError("No control frame available")
        self.ratio = self.source.devicePixelRatioF()
        self.source.setDevicePixelRatio(1)
        self.items = []
        self.opaque = []
        self.image = None
        self.bar(win.top, "#161e29", "#283341")
        self.bar(win.rail_buttons[0][0].parentWidget(), "#101620", "#283341", "rail")
        self.bar(win.errors.parentWidget(), "#15202b", "#293747", "status")
        if win.side.isVisible():
            self.sidebar(win.side)
        for group in win.groups:
            if group.isVisible():
                self.add(group.tabBar())
                self.bar(group.cornerWidget(), "#151d28")
                self.bar(group.crumb_bar, "#10151e", "#212b39")
        if win.results.isVisible():
            self.bottom(win.results)

    def add(self, widget, background="", border="", mode="copy"):
        if widget.isVisible() and not widget.size().isEmpty():
            source = _box(widget, self.win, self.ratio)
            if background:
                self.opaque.append(widget)
            self.items.append(
                (
                    widget,
                    source,
                    QColor(background) if background else None,
                    QColor(border) if border else None,
                    mode,
                )
            )

    def bar(self, bar, background, border="", mode="fill"):
        self.add(bar, background, border, mode)
        for item in bar.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            self.add(item)

    def sidebar(self, side):
        self.add(side, "#141b25", mode="fill")
        if side.panes.isVisible():
            for item in side.stack.currentWidget().findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
                if item is not side.panes:
                    self.add(item)
            for i in range(side.panes.count()):
                self.add(side.panes.widget(i))
                if i:
                    self.add(side.panes.handle(i))
        else:
            self.add(side.stack)
        for item in side.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            if item is not side.stack:
                self.add(item)

    def bottom(self, results):
        self.bar(results.tabs.parentWidget(), "#131a24", "#25303e")
        wave = results.wave
        if not wave.isVisible():
            self.add(results.stack, "#10151e")
            return
        self.bar(wave.selector.parentWidget(), "#131a24", "#25303e")
        c = wave.canvas
        self.add(c.viewport(), "#10151e", mode="wave" if c.has_frame() else "copy")
        self.add(c.verticalScrollBar())
        self.add(c.horizontalScrollBar())

    def paint(self):
        w = self.win
        ratio = self.ratio
        if ratio != w.devicePixelRatioF():
            return False
        width, height = math.ceil(w.width() * ratio) + 1, math.ceil(w.height() * ratio) + 1
        if self.image is None or self.image.width() < width or self.image.height() < height:
            # Leave room for the next several sizes. Never create an unbounded backing store.
            x, y = (width + 255) // 256 * 256, (height + 127) // 128 * 128
            if x * y > MAX_PIXELS:
                return False
            self.image = QImage(x, y, QImage.Format_RGB32)
            if self.image.isNull():
                return False
            self.image.fill(QColor("#131a24"))
        # Blit the static controls at a 1:1 pixel ratio. At fractional DPI,
        # scaling each small icon separately forces a resampling pass.
        self.image.setDevicePixelRatio(1)
        p = QPainter(self.image)
        try:
            # WebView2 already owns the two largest rectangles. The native
            # blit clips child windows, so never clear those pixels twice.
            p.setCompositionMode(QPainter.CompositionMode_Source)
            client = QRect(0, 0, width, height)
            editor = _box(w.editor_area, w, ratio)
            gaps = QRegion(client).subtracted(QRegion(editor))
            # The side tree, toolbars and waveform cover nearly the rest of
            # the client. Clear just the separators and uncovered gaps.
            for widget in self.opaque:
                if not sip.isdeleted(widget) and widget.isVisible():
                    gaps = gaps.subtracted(QRegion(_box(widget, w, ratio)))
            surface = QRegion(editor)
            for group in w.groups:
                if group.isVisible():
                    surface = surface.subtracted(QRegion(_box(group.web.page, w, ratio)))
            for region, color in ((gaps, "#2b3645"), (surface, "#151d28")):
                p.setClipRegion(region)
                p.fillRect(client, QColor(color))
            p.setClipping(False)
            for widget, src, bg, rule, mode in self.items:
                if sip.isdeleted(widget) or not widget.isVisible():
                    continue
                d = _box(widget, w, ratio)
                if bg is not None and mode != "wave":
                    p.fillRect(d, bg)
                if rule is not None:
                    if mode == "rail":
                        p.fillRect(d.right(), d.top(), 1, d.height(), rule)
                    else:
                        p.fillRect(d.left(), d.top() if mode == "status" else d.bottom(), d.width(), 1, rule)
                if mode == "wave":
                    p.save()
                    try:
                        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
                        p.translate(d.topLeft())
                        p.setClipRect(0, 0, d.width(), d.height())
                        p.scale(ratio, ratio)
                        if not w.results.wave.canvas.paint_preview(p):
                            return False
                    finally:
                        p.restore()
                elif mode == "copy":
                    size = src.size().boundedTo(d.size())
                    p.drawImage(d.topLeft(), self.source, QRect(src.topLeft(), size))
        finally:
            p.end()
            self.image.setDevicePixelRatio(ratio)
        return True


class LiveResize(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.controls = None
        self.armed = False
        self.pending = False
        self.queued_size = None
        self.delivering_size = False
        self.in_loop = False
        self.screen = None
        self.first_fit = True
        self.fit_due = False
        self.fit_timer = QTimer(self)
        self.fit_timer.setSingleShot(True)
        self.fit_timer.timeout.connect(self.fit_screen)
        self.repaint = QTimer(self)
        self.repaint.setSingleShot(True)
        self.repaint.timeout.connect(self.draw)
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.settle)

    def activation_changed(self):
        # Qt may deliver the activation of a background window *after*
        # WM_ENTERSIZEMOVE. It does not mean that Windows ended the drag.
        # Let an actual cancel, state change or idle timeout end the preview.
        if self.in_loop:
            if not self.idle.isActive():
                self.idle.start(165)
        else:
            self.abort()

    def settle(self):
        self.finish()
        # When an application switch swallows the final native message,
        # do not keep a deferred monitor change waiting indefinitely.
        if not self.win.isActiveWindow():
            self.in_loop = False
            if self.fit_due:
                self.request_fit()

    def watch_screen(self, screen):
        if self.screen is not screen:
            if self.screen is not None and not sip.isdeleted(self.screen):
                self.screen.availableGeometryChanged.disconnect(self.request_fit)
            self.screen = screen
            if screen is not None:
                screen.availableGeometryChanged.connect(self.request_fit)
        self.request_fit()

    def request_fit(self, *_):
        self.fit_due = True
        if not self.in_loop:
            self.fit_timer.start(0 if self.first_fit else 80)

    def fit_screen(self):
        w = self.win
        if self.in_loop or not self.fit_due or not w.isVisible():
            return
        if w.isMinimized() or w.isMaximized() or w.isFullScreen():
            return
        screen = w.windowHandle().screen()
        if not screen:
            return
        area = screen.availableGeometry()
        if area.isEmpty():
            return
        minimum, size, pos = fitted_window(area, w.frameGeometry(), w.size(), self.first_fit)
        self.first_fit = self.fit_due = False
        if w.minimumSize() != minimum:
            w.setMinimumSize(minimum)
        if size != w.size():
            w.resize(size)
        if pos != w.frameGeometry().topLeft():
            w.move(pos)
        if w.height() < 680 and w.editor_area.isVisible() and w.results.isVisible():
            # The lower pane normally keeps a fixed height. On a short desktop
            # this can leave just one line of code below the tab strip.
            available = sum(w.vertical.sizes())
            bottom = max(170, round(available * 0.43))
            if available > 0 and w.editor_area.height() < 235 and w.results.height() > bottom:
                w.vertical.setSizes([available - bottom, bottom])

    def _visible_page(self):
        w = self.win
        if w.isMinimized() or w.isMaximized() or w.ai.isVisible() or not w.web_available:
            return None
        target = None
        for group in w.groups:
            if group.isVisible():
                if (
                    not group.web.live()
                    or not group.web.page.isVisible()
                    or not group.web.page.handle
                    or group.find.isVisible()
                ):
                    return None
                target = group.web.page
        return target

    def queue_size(self, kind, size):
        # Keep the native window under the mouse. Only combine intermediate
        # SIZE_RESTORED client layouts, never moves, maximizes or minimizes.
        if self.delivering_size or self.controls is None or not _post or not _send:
            return False
        if kind or not (size & 0xFFFF) or not (size & 0xFFFF0000):
            self.queued_size = None
            self.abort()
            return False
        if self.queued_size is None and not _post(int(self.win.winId()), WM_RESIZE_LAYOUT, 0, 0):
            return False
        self.queued_size = size & 0xFFFFFFFF
        return True

    def _apply_size(self):
        if self.queued_size is None:
            return
        size, self.queued_size = self.queued_size, None
        self.delivering_size = True
        try:
            _send(int(self.win.winId()), WM_SIZE, 0, size)
        finally:
            self.delivering_size = False

    def message(self, code):
        if code == WM_RESIZE_FRAME:
            if self.pending and self.queued_size is None:
                self.draw()
            elif self.pending:
                # A layout is already in the queue behind this frame. Keep
                # one repaint after it, even if a fast reversal lands on the
                # previous Qt size and no new resizeEvent is delivered.
                self.pending = False
                self.schedule()
        elif code == WM_RESIZE_LAYOUT:
            self._apply_size()
        elif code == WM_ENTERSIZEMOVE:
            self.in_loop = True
            self.armed = True
        elif code in (WM_EXITSIZEMOVE, WM_CANCELMODE, WM_DPICHANGED):
            self.armed = False
            self.finish()
            if code != WM_DPICHANGED:
                self.in_loop = False
            if self.fit_due or code == WM_DPICHANGED:
                self.request_fit()
        elif code == WM_SIZING and self.armed:
            self.in_loop = True
            if self.controls is None:
                w = self.win
                page = self._visible_page()
                if not w.updatesEnabled() or not page:
                    self.armed = False
                    return
                if w.width() * w.height() * w.devicePixelRatioF() ** 2 > MAX_PIXELS:
                    self.armed = False
                    return
                try:
                    self.controls = _Controls(w, page)
                    w.setUpdatesEnabled(False)
                except Exception:
                    logging.exception("Resize preparation failed")
                    self.abort()
                    return
            self.idle.start(165)

    def schedule(self):
        if self.controls is None or self.pending:
            return
        # Windows owns the event loop while the mouse holds a frame edge.
        # Post one payload-free message to this window. Read the latest Qt
        # geometry after layout, even if several sizes arrive before dispatch.
        self.pending = True
        if not _post or not _post(int(self.win.winId()), WM_RESIZE_FRAME, 0, 0):
            self.repaint.start(0)

    def draw(self):
        self.pending = False
        controls = self.controls
        if controls is None:
            return
        try:
            self._flush_bounds()
            if self.controls is not controls:
                return
            page = self._visible_page()
            if page and controls.paint():
                image = controls.image
                if page.api.vs_webview_present(
                    page.handle, int(image.constBits()), image.width(), image.height()
                ):
                    return
        except Exception:
            logging.exception("Resize preview failed")
        self.abort()

    def _flush_bounds(self):
        for group in self.win.groups:
            page = group.web.page
            if page is not None and page.bounds_pending:
                page.bounds()

    def abort(self):
        self.in_loop = self.armed = False
        self.finish()
        if self.fit_due:
            self.request_fit()

    def finish(self):
        self.idle.stop()
        self._apply_size()
        self.repaint.stop()
        self.pending = False
        if self.controls is None:
            return
        self.controls = None
        w = self.win
        w.setUpdatesEnabled(True)
        self._flush_bounds()
        w.results.wave.canvas.finish_resize()
        w.update()
