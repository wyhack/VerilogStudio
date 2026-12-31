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
import time
from array import array
from ctypes import wintypes
from threading import Event, get_ident

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PyQt5.QtGui import QColor, QImage, QPainter, QRegion
from PyQt5.QtWidgets import QLineEdit, QWidget

MAX_PIXELS = 12 * 1024 * 1024
WM_NCMOUSEMOVE = 0xA0
WM_MOUSEMOVE = 0x200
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


def _client_api():
    if os.name == "nt":
        try:
            fn = ctypes.WinDLL("user32", use_last_error=True).GetClientRect
            fn.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            fn.restype = wintypes.BOOL
            return fn
        except (AttributeError, OSError):
            pass
    return None


_client_rect = _client_api()


def _frame_pixels(win, ratio):
    # Rounding a physical size to Qt units and back can lose one pixel,
    # even at 200%. Match the actual client before allocating the capture.
    width, height = (int(v * ratio + 0.5) for v in (win.width(), win.height()))
    if ratio > 1 and _client_rect is not None:
        rect = wintypes.RECT()
        if _client_rect(int(win.winId()), ctypes.byref(rect)):
            if abs(rect.right - width) > 1 or abs(rect.bottom - height) > 1:
                # The client and Qt are in different layout states.
                return 0, 0
            return rect.right, rect.bottom
    return width, height


def _thread_api():
    if os.name == "nt":
        try:
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.GetCurrentThread.argtypes = []
            api.GetCurrentThread.restype = wintypes.HANDLE
            api.GetThreadPriority.argtypes = [wintypes.HANDLE]
            api.GetThreadPriority.restype = ctypes.c_int
            api.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            api.SetThreadPriority.restype = wintypes.BOOL
            return api
        except (AttributeError, OSError):
            pass
    return None


_thread = _thread_api()


class _ResizePriority:
    """Give the GUI thread one extra scheduling level only during a live drag."""

    def __init__(self):
        self.owner = get_ident()
        self.active = False

    def begin(self):
        if _thread is None or self.active or get_ident() != self.owner:
            return
        # Leave custom priorities alone. Use only the calling thread pseudo-handle.
        thread = _thread.GetCurrentThread()
        if _thread.GetThreadPriority(thread) == 0:
            self.active = bool(_thread.SetThreadPriority(thread, 1))

    def restore(self):
        if not self.active:
            return True
        if get_ident() != self.owner:
            return False
        thread = _thread.GetCurrentThread()
        level = _thread.GetThreadPriority(thread)
        if level == 0x7FFFFFFF:  # THREAD_PRIORITY_ERROR_RETURN
            return False
        if level == 1 and not _thread.SetThreadPriority(thread, 0):
            return False
        self.active = False
        return True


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


def _control_frame(win, page, *, fallback=True):
    read = getattr(getattr(page, "api", None), "vs_webview_controls", None)
    if read and page.handle:
        ratio = win.devicePixelRatioF()
        width, height = _frame_pixels(win, ratio)
        if width > 2 and height > 2 and width * height <= MAX_PIXELS:
            image = QImage(width, height, QImage.Format_RGB32)
            if not image.isNull() and read(page.handle, int(image.bits()), width, height):
                # Some virtual displays return all black even on success.
                if image.pixel(2, 2) & 0xFFFFFF:
                    image.setDevicePixelRatio(ratio)
                    return image
    return win.grab().toImage() if fallback else None


class _Controls:
    """Map static pixels to widgets. Splitters, heights and buttons remain under Qt's control."""

    def __init__(self, win, page=None, source=None):
        self.win = win
        self.api = getattr(page, "api", None)
        self.bulk = False
        self.hover_hit = source is not None
        self.source = source if self.hover_hit else _control_frame(win, page)
        if self.source.isNull():
            raise RuntimeError("No control frame available")
        self.ratio = self.source.devicePixelRatioF()
        self.source.setDevicePixelRatio(1)
        self.items = []
        self.image = None
        self.assistant = win.assistant_slot.isVisible()
        self.searches = [g.find for g in win.groups if g.isVisible() and g.find.isVisible()]
        self.bar(win.top, "#161e29", "#283341")
        self.bar(win.rail_buttons[0][0].parentWidget(), "#101620", "#283341", "rail")
        self.bar(win.errors.parentWidget(), "#15202b", "#293747", "status")
        if win.side.isVisible():
            self.sidebar(win.side)
        if self.assistant:
            self.bar(win.assistant_slot, "#141b25")
        for group in win.groups:
            if group.isVisible():
                self.add(group.tabBar())
                self.bar(group.cornerWidget(), "#151d28")
                self.bar(group.crumb_bar, "#10151e", "#212b39")
                if group.find in self.searches:
                    self.bar(group.find, "#131a24", "#25303e")
        if win.results.isVisible():
            self.bottom(win.results)

    def add(self, widget, background="", border="", mode="copy"):
        if widget.isVisible() and not widget.size().isEmpty():
            source = _box(widget, self.win, self.ratio)
            self.items.append(
                (
                    widget,
                    source,
                    QColor(background).rgb() - 0x100000000 if background else 0,
                    QColor(border).rgb() - 0x100000000 if border else 0,
                    mode,
                )
            )

    def bar(self, bar, background, border="", mode="fill"):
        self.add(bar, background, border, mode)
        for item in bar.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            if isinstance(item, QLineEdit):
                self.add(item, "#10151e")
            elif hasattr(bar, "rep_box") and item is bar.rep_box:
                self.bar(item, background)
            else:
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

    def _compose(self, commands):
        # Seven integers per rectangle. A zero color means copy from the
        # original control layer. Signed colors keep the opaque alpha byte.
        image, source = self.image, self.source
        blit = getattr(self.api, "vs_webview_blit", None)
        if (blit and source.format() == QImage.Format_RGB32
                and source.bytesPerLine() == source.width() * 4 and len(commands) <= 16384 * 7):
            buf = array("i", commands)
            if buf.itemsize == 4 and blit(
                int(image.bits()), image.width(), image.height(),
                int(source.constBits()), source.width(), source.height(),
                buf.buffer_info()[0], len(commands) // 7,
            ):
                return True
        # Remote displays, older DLLs and other image formats use Qt.
        p = QPainter(image)
        try:
            p.setCompositionMode(QPainter.CompositionMode_Source)
            rows = iter(commands)
            for x, y, width, height, sx, sy, color in zip(*([rows] * 7), strict=True):
                if color:
                    p.fillRect(x, y, width, height, QColor.fromRgb(color & 0xFFFFFF))
                else:
                    p.drawImage(QPoint(x, y), source, QRect(sx, sy, width, height))
        finally:
            p.end()
        return False

    def present(self, page):
        image = self.image
        return page.api.vs_webview_present(
            page.handle, int(image.constBits()), image.width(), image.height()
        )

    def paint(self):
        w = self.win
        ratio = self.ratio
        if (ratio != w.devicePixelRatioF() or self.assistant != w.assistant_slot.isVisible()
                or self.searches != [g.find for g in w.groups if g.isVisible() and g.find.isVisible()]):
            return False
        width, height = math.ceil(w.width() * ratio) + 1, math.ceil(w.height() * ratio) + 1
        if self.image is None or self.image.width() < width or self.image.height() < height:
            # Leave headroom for a growing window, bounded even at high DPI.
            x, y = (width + 255) // 256 * 256, (height + 127) // 128 * 128
            if x * y > MAX_PIXELS:
                return False
            self.image = QImage(x, y, QImage.Format_RGB32)
            if self.image.isNull():
                return False
            self.image.fill(QColor("#131a24"))
        # Compose only the controls and gaps. WebView2 owns its child windows.
        self.image.setDevicePixelRatio(1)
        editor = _box(w.editor_area, w, ratio)
        gaps = QRegion(0, 0, width, height).subtracted(QRegion(editor))
        surface = QRegion(editor)
        for group in w.groups:
            if group.isVisible():
                surface -= QRegion(_box(group.web.page, w, ratio))
        controls = []
        wave = None
        for widget, src, bg, rule, mode in self.items:
            if sip.isdeleted(widget) or not widget.isVisible():
                continue
            d = _box(widget, w, ratio)
            x, y, dw, dh = d.getRect()
            if bg:
                gaps -= QRegion(d)
                if mode != "wave" and (mode != "copy" or dw > src.width() or dh > src.height()):
                    controls.extend((x, y, dw, dh, 0, 0, bg))
            if rule:
                if mode == "rail":
                    controls.extend((d.right(), y, 1, dh, 0, 0, rule))
                else:
                    controls.extend((x, y if mode == "status" else d.bottom(), dw, 1, 0, 0, rule))
            if mode == "copy":
                controls.extend((x, y, min(dw, src.width()), min(dh, src.height()), src.x(), src.y(), 0))
            elif mode == "wave":
                wave = d
        under = []
        for region, color in ((gaps, 0x2B3645), (surface, 0x151D28)):
            for r in region.rects():
                under.extend((*r.getRect(), 0, 0, color))
        self.bulk = self._compose(under + controls)
        if wave is not None:
            p = QPainter(self.image)
            try:
                p.translate(wave.topLeft())
                p.setClipRect(0, 0, wave.width(), wave.height())
                p.scale(ratio, ratio)
                if not w.results.wave.canvas.paint_preview(p):
                    return False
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
        self.priority = _ResizePriority()
        # Only this signal crosses to the simulation worker, never a QWidget.
        self.preview_active = Event()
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
        self.hover = None
        self.hover_timer = QTimer(self)
        self.hover_timer.setSingleShot(True)
        self.hover_timer.timeout.connect(self.prepare_hover)
        self.hover_expiry = QTimer(self)
        self.hover_expiry.setSingleShot(True)
        self.hover_expiry.timeout.connect(self.forget_hover)
        window.installEventFilter(self)

    def border_hover(self, hit):
        # Only a brief pause over an actual resize edge merits a speculative
        # read. Never render the widget tree or load an editor during hover.
        if not 10 <= hit <= 17:
            self.forget_hover()
        elif (not self.in_loop and not self.armed and self.controls is None
              and not self.hover_timer.isActive() and not self.hover_expiry.isActive()):
            self.hover_timer.start(45)

    def prepare_hover(self):
        w = self.win
        if self.in_loop or self.controls or not w.updatesEnabled() or w.assistant_slot.isVisible():
            return
        page = self._visible_page()
        if page is None or not w.isVisible():
            return
        self.hover_expiry.start(500)
        try:
            source = _control_frame(w, page, fallback=False)
            if source is not None:
                self.hover = (page, source, w.size(), w.devicePixelRatioF(), time.monotonic())
        except (RuntimeError, MemoryError, OSError, ValueError):
            self.hover = None

    def forget_hover(self):
        self.hover_timer.stop()
        self.hover_expiry.stop()
        self.hover = None

    def release_priority(self):
        self.preview_active.clear()
        if not self.priority.restore():
            QTimer.singleShot(35, self.priority.restore)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.WindowDeactivate, QEvent.Hide, QEvent.Close) and (
            self.priority.active or self.preview_active.is_set()
        ):
            self.release_priority()
        if self.hover is not None and event.type() in (
            QEvent.UpdateRequest, QEvent.Paint, QEvent.LayoutRequest, QEvent.Resize,
            QEvent.Hide, QEvent.WindowStateChange, QEvent.Close
        ):
            # Keep the expiry running to limit reads even for a busy UI.
            self.hover = None
        return False

    def take_hover(self, page):
        hint = self.hover
        self.forget_hover()
        if hint is not None:
            prior, source, size, scale, stamp = hint
            if (prior is page and size == self.win.size() and scale == self.win.devicePixelRatioF()
                    and time.monotonic() - stamp <= 0.5 and not self.win.assistant_slot.isVisible()
                    and (source.width(), source.height()) == _frame_pixels(self.win, scale)):
                return source
        return None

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
        if w.isMinimized() or w.isMaximized() or not w.web_available:
            return None
        target = None
        for group in w.groups:
            if group.isVisible():
                if (
                    not group.web.live()
                    or not group.web.page.isVisible()
                    or not group.web.page.handle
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
        elif code == WM_MOUSEMOVE and not self.in_loop:
            if self.hover_timer.isActive() or self.hover_expiry.isActive():
                self.forget_hover()
        elif code == WM_ENTERSIZEMOVE:
            self.hover_timer.stop()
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
                    self.preview_active.set()
                    self.priority.begin()
                    self.controls = _Controls(w, page, self.take_hover(page))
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
            if page and controls.paint() and controls.present(page):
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
        self.release_priority()
        self.forget_hover()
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
