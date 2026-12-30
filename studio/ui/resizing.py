"""Keep WebViews and the Qt layout live during a Win32 non-client border drag.

Only the static controls are cached, in process memory, for the duration of the
gesture. Each control is clipped to its real Qt geometry, never stretched. Qt
resumes normal painting on release, cancellation, timeout or any failed blit.
"""

from __future__ import annotations

import logging
import math

from PyQt5 import sip
from PyQt5.QtCore import QObject, QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QWidget

MAX_PIXELS = 12 * 1024 * 1024
WM_ENTERSIZEMOVE = 0x231
WM_SIZING = 0x214
WM_EXITSIZEMOVE = 0x232
WM_CANCELMODE = 0x1F
WM_DPICHANGED = 0x2E0


def _box(widget, owner):
    return QRect(widget.mapTo(owner, QPoint()), widget.size())


class _Controls:
    """Map static pixels to widgets. Splitters, heights and buttons remain under Qt's control."""

    def __init__(self, win):
        self.win = win
        self.source = win.grab()
        self.ratio = self.source.devicePixelRatioF()
        self.items = []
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
            src = _box(widget, self.win)
            source = QRect(
                round(src.x() * self.ratio),
                round(src.y() * self.ratio),
                round(src.width() * self.ratio),
                round(src.height() * self.ratio),
            )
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
            self.image.setDevicePixelRatio(ratio)
        p = QPainter(self.image)
        try:
            p.fillRect(w.rect(), QColor("#2b3645"))
            p.fillRect(_box(w.editor_area, w), QColor("#151d28"))
            for widget, src, bg, rule, mode in self.items:
                if sip.isdeleted(widget) or not widget.isVisible():
                    continue
                d = _box(widget, w)
                if bg is not None:
                    p.fillRect(d, bg)
                if rule is not None:
                    if mode == "rail":
                        p.fillRect(d.right(), d.top(), 1, d.height(), rule)
                    else:
                        p.fillRect(d.left(), d.top() if mode == "status" else d.bottom(), d.width(), 1, rule)
                if mode == "wave":
                    p.save()
                    try:
                        p.translate(d.topLeft())
                        p.setClipRect(widget.rect())
                        if not w.results.wave.canvas.paint_preview(p):
                            return False
                    finally:
                        p.restore()
                elif mode == "copy":
                    size = src.size().boundedTo(d.size() * ratio)
                    p.drawPixmap(d.topLeft(), self.source, QRect(src.topLeft(), size))
        finally:
            p.end()
        return True


class LiveResize(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.win = window
        self.controls = None
        self.armed = False
        self.repaint = QTimer(self)
        self.repaint.setSingleShot(True)
        self.repaint.timeout.connect(self.draw)
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.timeout.connect(self.finish)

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

    def message(self, code):
        if code == WM_ENTERSIZEMOVE:
            self.armed = True
        elif code in (WM_EXITSIZEMOVE, WM_CANCELMODE, WM_DPICHANGED):
            self.armed = False
            self.finish()
        elif code == WM_SIZING and self.armed:
            if self.controls is None:
                w = self.win
                if not w.updatesEnabled() or not self._visible_page():
                    self.armed = False
                    return
                if w.width() * w.height() * w.devicePixelRatioF() ** 2 > MAX_PIXELS:
                    self.armed = False
                    return
                try:
                    self.controls = _Controls(w)
                    w.setUpdatesEnabled(False)
                except Exception:
                    logging.exception("Resize preparation failed")
                    self.abort()
                    return
            self.idle.start(165)

    def schedule(self):
        if self.controls is not None:
            if not self.repaint.isActive():
                self.repaint.start(0)
            self.idle.start(165)

    def draw(self):
        controls = self.controls
        if controls is None:
            return
        try:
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

    def abort(self):
        self.armed = False
        self.finish()

    def finish(self):
        self.idle.stop()
        self.repaint.stop()
        if self.controls is None:
            return
        self.controls = None
        w = self.win
        w.setUpdatesEnabled(True)
        w.results.wave.canvas.finish_resize()
        w.update()
