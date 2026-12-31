"""Offline WebView2 page. No user URL, file path or script can be passed by a document."""

from __future__ import annotations

import ctypes as ct
import json
import os
import sys
import time
from functools import lru_cache

from PyQt5.QtCore import QEvent, QPoint, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QApplication, QWidget

from .. import ROOT
from ..i18n import english, tr
from ..storage import app_home

RUNTIME = ROOT if getattr(sys, "frozen", False) else ROOT / "build"
DLL = RUNTIME / "native" / "vs_webview.dll"
ASSETS = RUNTIME / "webeditor"


def available():
    app = QApplication.instance()
    return (
        os.name == "nt"
        and app is not None
        and app.platformName() == "windows"
        and DLL.is_file()
        and all(
            (ASSETS / f).is_file()
            for f in ("index.html", "editor.js", "worker.js", "editor.css", "codicon.ttf")
        )
    )


@lru_cache(maxsize=1)
def library():
    api = ct.CDLL(str(DLL.resolve()))
    h, w, n = ct.c_void_p, ct.c_wchar_p, ct.c_int
    for name, args, ret in (
        ("abi", [], ct.c_uint),
        ("open", [h, w, w, ct.c_uint, ct.c_uint], h),
        ("bounds", [h, n, n, n, n, n], None),
        ("present", [h, h, n, n], n),
        ("send", [h, w], n),
        ("focus", [h], None),
        ("receive", [h], w),
        ("error", [h], w),
        ("preview", [h], n),
        ("png", [h, ct.POINTER(h)], ct.c_size_t),
        ("close", [h], None),
    ):
        f = getattr(api, "vs_webview_" + name)
        f.argtypes = args
        f.restype = ret
    if api.vs_webview_abi() != 5:
        raise ValueError(tr("WebView2 适配模块与界面版本不一致。"))
    # Hosts built before 2.1.1 have the same base ABI without this optional
    # fast path. Their editor still works with the Qt-only control frame.
    if hasattr(api, "vs_webview_controls"):
        api.vs_webview_controls.argtypes = [h, h, n, n]
        api.vs_webview_controls.restype = n
    if hasattr(api, "vs_webview_scaled_bounds"):
        api.vs_webview_scaled_bounds.argtypes = [h, n, n, n, n, n, ct.c_double]
        api.vs_webview_scaled_bounds.restype = None
    if hasattr(api, "vs_webview_blit"):
        api.vs_webview_blit.argtypes = [h, n, n, h, n, n, h, n]
        api.vs_webview_blit.restype = n
    return api


class Surface(QWidget):
    message = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        # Qt tracks the pane's geometry and visibility. The opaque, native
        # WebView itself is a direct child of the workbench HWND. Creating a
        # second HWND for this placeholder would also promote its Qt siblings.
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.CoarseTimer)
        self.timer.timeout.connect(self.drain)
        self.delivery = QTimer(self)
        self.delivery.setSingleShot(True)
        self.delivery.timeout.connect(self.drain)
        self.handle = None
        self.api = None
        self.busy = False
        self.loading = 0
        self.notifications = 0
        self.bounds_pending = False
        self.reposition = QTimer(self)
        self.reposition.setSingleShot(True)
        self.reposition.timeout.connect(self.bounds)

    def start(self):
        try:
            if not available():
                raise ValueError(tr("未找到本地 WebView2 编辑器资源。"))
            self.api = library()
            folder = app_home() / "webview2"
            folder.mkdir(parents=True, exist_ok=True)
            owner = self.window()
            self.handle = self.api.vs_webview_open(
                int(owner.winId()),
                str(ASSETS.resolve()),
                str(folder),
                self.parentWidget().number,
                int(english()),
            )
            if not self.handle:
                raise ValueError(tr("无法创建 WebView2 编辑区。"))
        except (OSError, ValueError, AttributeError) as exc:
            self.failed.emit(str(exc))
            return
        parent = self.parentWidget()
        while parent:
            parent.installEventFilter(self)
            if parent.isWindow():
                break
            parent = parent.parentWidget()
        owner.windowHandle().screenChanged.connect(self.request_bounds)
        self.loading = time.monotonic()
        self.timer.start(450)
        self.bounds()

    def notify_messages(self):
        # Drain JSON on the next Qt turn, after returning to WebView2.
        self.notifications += 1
        if self.handle and not self.delivery.isActive():
            self.delivery.start(0)

    def request_bounds(self, *_):
        if not self.handle:
            return
        if self.defer_bounds():
            return
        if not self.reposition.isActive():
            self.reposition.start(0)

    def defer_bounds(self):
        # A drag can resize a splitter, its tab group and the native editing
        # surface in one dispatch. Send only the final physical rectangle.
        drag = getattr(self.window(), "live_resize", None)
        if self.handle and drag is not None and drag.controls is not None and self.isVisible():
            self.reposition.stop()
            self.bounds_pending = True
            drag.schedule()
            return True
        return False

    def eventFilter(self, obj, event):
        # A splitter can move the entire group without moving this child
        # relative to its immediate parent. Coalesce those ancestor moves.
        if event.type() == QEvent.Move and self.isVisible():
            self.request_bounds()
        return False

    def shutdown(self):
        self.bounds_pending = False
        self.delivery.stop()
        self.reposition.stop()
        self.timer.stop()
        self.hide()
        if self.handle:
            handle, self.handle = self.handle, None
            self.api.vs_webview_close(handle)

    def drain(self):
        if not self.handle or self.busy:
            return
        self.delivery.stop()
        self.busy = True
        try:
            for _ in range(500):
                if not self.handle:
                    break
                data = self.api.vs_webview_receive(self.handle)
                if not data:
                    break
                msg = json.loads(data)
                if not isinstance(msg, dict):
                    raise ValueError(tr("无效的编辑器消息。"))
                if msg.get("kind") == "ready":
                    self.loading = 0
                self.message.emit(msg)
            else:
                self.delivery.start(0)
            if self.handle:
                err = self.api.vs_webview_error(self.handle)
                if err:
                    self.failed.emit(err)
                elif self.loading and time.monotonic() - self.loading > 32:
                    self.failed.emit(tr("WebView2 初始化时间过长。"))
        except (ValueError, RecursionError, OSError) as exc:
            self.failed.emit(str(exc))
        finally:
            self.busy = False

    def send(self, payload):
        if not self.handle:
            return False
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if not self.api.vs_webview_send(self.handle, raw):
            self.failed.emit(tr("编辑器连接中断，已保留同步到本地的内容。"))
            return False
        return True

    def focus_editor(self):
        if self.handle and self.isVisible():
            self.api.vs_webview_focus(self.handle)

    def bounds(self, *, hidden=False):
        self.bounds_pending = False
        if not self.handle:
            return
        self.reposition.stop()
        # WebView2 uses physical client coordinates. Snap the edges, not the
        # width in isolation, so adjacent panes align at fractional DPI.
        owner = self.window()
        point = self.mapTo(owner, QPoint())
        ratio = owner.devicePixelRatioF()
        x, y = point.x(), point.y()
        rect = (
            self.handle,
            int(not hidden and self.isVisible() and not owner.isMinimized()),
            int(x * ratio + 0.5),
            int(y * ratio + 0.5),
            int((x + self.width()) * ratio + 0.5),
            int((y + self.height()) * ratio + 0.5),
        )
        scaled = getattr(self.api, "vs_webview_scaled_bounds", None)
        if scaled is not None:
            scaled(*rect, ratio)
        else:
            self.api.vs_webview_bounds(*rect)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self.defer_bounds():
            self.bounds()

    def moveEvent(self, e):
        super().moveEvent(e)
        if self.isVisible():
            self.request_bounds()

    def showEvent(self, e):
        super().showEvent(e)
        self.bounds()
        QTimer.singleShot(20, self.bounds)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.bounds(hidden=True)

    def grab_editor(self, timeout=3):
        """Read the composited child, which QWidget.grab() cannot see on Windows."""
        from PyQt5.QtTest import QTest

        if self.handle and self.api.vs_webview_preview(self.handle):
            start = time.monotonic()
            while self.handle and time.monotonic() - start < timeout:
                buf = ct.c_void_p()
                size = self.api.vs_webview_png(self.handle, ct.byref(buf))
                if size:
                    return QImage.fromData(ct.string_at(buf, size), "PNG")
                QTest.qWait(20)
        return QImage()
