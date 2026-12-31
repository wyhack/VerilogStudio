"""Drive live Win32 sizing messages on this process's Qt window only.

No desktop cursor movement, keyboard injection or display setting changes.
Times are the host-side cost of a size change and Qt event processing,
not a measurement of DWM presentation rate.
"""

from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as win
from collections import defaultdict
import faulthandler
import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
import traceback

from PyQt5.QtCore import Qt, QEvent, QPoint, QRect
from PyQt5.QtGui import QPainter
from studio.jobqueue import _times
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
from studio.ui.workbench import Studio
from studio.ui.resizing import _Controls, LiveResize
from studio.ui.files import example_directory
from studio.ui.theme import initialize
from studio.ui.panes import EditorTabs
from studio.ui.panels import Results
from studio.ui.wave import Canvas, WaveView
from studio.ui.monaco import WebEditor, capture_window
from studio.ui.webview import Surface
from studio.ui.editor import Editor
from studio.vcd import Signal, Trace, Track
from tests.verify_monaco import wait, snapshot


def stats(values):
    times = sorted(values)
    return {
        "n": len(times),
        "median_ms": round(statistics.median(times), 3),
        "p95_ms": round(times[math.ceil(len(times) * .95) - 1], 3),
        "max_ms": round(max(times), 3),
        "sum_ms": round(sum(times), 3),
        "over_16ms": sum(t > 16.67 for t in times),
        "over_33ms": sum(t > 33.33 for t in times),
    }


def dense(folder):
    # A deliberately dense but small trace. No external RTL is executed.
    bits = Track()
    word = Track()
    for i in range(32001):
        bits.push(i, str(i % 2))
        word.push(i, format(i % 256, "08b"))
    signals = []
    for i in range(60):
        name = f"sig_{i:02d}"
        signals.append(Signal("tb." + name, name, 8 if i%2 else 1, word if i%2 else bits))
    return Trace(folder / "local.vcd", signals, 1000, 32000, segmented=True)


def instrument():
    sample = defaultdict(list)
    def timed(fn, label):
        def dispatch(self, *args, **kwargs):
            start = time.perf_counter()
            try:
                return fn(self, *args, **kwargs)
            finally:
                sample[label].append(1000 * (time.perf_counter() - start))
        return dispatch
    for component, names in (
        (_Controls, ["paint"]),
        (LiveResize, ["draw"]),
        (Canvas, ["paintEvent", "paint_preview", "_scale", "adjust_bars", "resizeEvent"]),
        (WaveView, ["update_state", "compact_tools"]),
        (Results, ["resizeEvent"]),
        (Editor, ["resizeEvent", "_resize"]),
        (EditorTabs, ["place_bars", "update_crumb"]),
        (WebEditor, ["refresh", "place"]),
        (Surface, ["resizeEvent", "bounds"]),
        (Studio, ["resizeEvent"]),
    ):
        for name in names:
            fn = getattr(component, name)
            setattr(component, name, timed(fn, component.__name__ + "." + name))
    return sample


class Edges:
    def __init__(self, w):
        user = ct.WinDLL("user32", use_last_error=True)
        self.window = win.HWND(int(w.winId()))
        self.send = user.SendMessageW
        self.send.argtypes = [win.HWND, win.UINT, ct.c_size_t, ct.c_ssize_t]
        self.send.restype = ct.c_ssize_t
        self.get = user.GetWindowRect
        self.get.argtypes = [win.HWND, ct.POINTER(win.RECT)]
        self.get.restype = win.BOOL
        self.client = user.GetClientRect
        self.client.argtypes = [win.HWND, ct.POINTER(win.RECT)]
        self.client.restype = win.BOOL
        self.resize = user.SetWindowPos
        self.resize.argtypes = [win.HWND, win.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, win.UINT]
        self.resize.restype = win.BOOL

    def rect(self):
        r = win.RECT()
        assert self.get(self.window, ct.byref(r))
        return r

    def check_layout(self, window, app):
        # A posted layout can schedule another native event. Two turns of
        # processEvents() need not deliver both, especially during startup.
        # Include the complete wait in each sample and check the *actual*
        # Win32 client, even during reversal or above 100 percent scaling.
        start = time.perf_counter()
        state = window.live_resize
        rect = win.RECT()
        passes = 0
        while True:
            app.processEvents()
            QApplication.sendPostedEvents(None, QEvent.UpdateRequest)
            app.processEvents()
            assert self.client(self.window, ct.byref(rect))
            scale = window.devicePixelRatioF()
            difference = max(abs(window.width() * scale - rect.right),
                             abs(window.height() * scale - rect.bottom))
            if difference <= max(1.0, scale) and getattr(state, "queued_size", None) is None and not state.pending:
                return passes
            if time.perf_counter() - start > 0.6:
                raise AssertionError(("Client layout did not settle", rect.right, rect.bottom,
                                      window.width(), window.height(), scale, state.armed,
                                      state.pending, getattr(state, "queued_size", None)))
            passes += 1
            QTest.qWait(1)

    def compare_rects(self, window, views):
        # Only this test process's direct child windows. No desktop capture,
        # global enumeration, focus calls or inspection of other applications.
        api = ct.WinDLL("user32", use_last_error=True)
        callback = ct.WINFUNCTYPE(win.BOOL, win.HWND, ct.c_ssize_t)
        api.EnumChildWindows.argtypes = [win.HWND, callback, ct.c_ssize_t]
        api.GetParent.argtypes = [win.HWND]
        api.GetParent.restype = win.HWND
        api.IsWindowVisible.argtypes = [win.HWND]
        api.ClientToScreen.argtypes = [win.HWND, ct.POINTER(win.POINT)]
        origin = win.POINT()
        assert api.ClientToScreen(self.window, ct.byref(origin))
        observed = []

        @callback
        def read(hwnd, unused):
            if api.GetParent(hwnd) == self.window.value and api.IsWindowVisible(hwnd):
                r = win.RECT()
                if self.get(hwnd, ct.byref(r)) and r.right > r.left and r.bottom > r.top:
                    observed.append((r.left - origin.x, r.top - origin.y,
                                     r.right - origin.x, r.bottom - origin.y))
            return 1

        api.EnumChildWindows(self.window, read, 0)
        observed.sort()
        expected = []
        scale = window.devicePixelRatioF()
        for v in views:
            view, ed = v.page, v.current()
            start = ed.mapTo(window, QPoint())
            assert start == view.mapTo(window, QPoint()) and ed.size() == view.size()
            x,y = start.x(),start.y()
            expected.append(tuple(int(k * scale + .5) for k in (x, y, x + ed.width(), y + ed.height())))
        expected.sort()
        assert len(observed) == len(expected), (expected, observed)
        for native, model in zip(observed, expected):
            assert all(abs(a - b) <= 1 for a,b in zip(native,model)), (expected, observed)
        return observed

    def step(self, r, dx, dy, edge):
        pos = win.RECT(r.left, r.top, r.right-dx, r.bottom-dy)
        if edge == 4:
            pos = win.RECT(r.left+dx, r.top+dy, r.right, r.bottom)
        if edge:
            self.send(self.window, 0x0214, edge, ct.addressof(pos))
        # Preserve Z-order, activation and owner order.
        ok = self.resize(self.window, None, pos.left, pos.top, pos.right-pos.left, pos.bottom-pos.top, 0x214)
        if not ok:
            raise ct.WinError(ct.get_last_error())


def run(out, build=None):
    if not __debug__ or os.name != "nt":
        raise RuntimeError("Use Windows without -O")
    faulthandler.enable()
    faulthandler.dump_traceback_later(600, exit=True)
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    os.environ["VERILOG_STUDIO_HOME"] = str(out/"blank")
    os.environ.pop("QT_QPA_PLATFORM", None)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    initialize(app)
    def fail(t, v, tb):
        traceback.print_exception(t, v, tb)
        sys.stderr.flush()
        os._exit(40)
    sys.excepthook = fail
    counters = instrument()
    report = {"build":build, "scenarios":{}, "ok":False}
    def record():
        (out/"resize.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf8")
    w = Studio(example_directory(True))
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.resize(1440, 900)
    w.show()
    if w.isMinimized():
        w.showNormal()
    a,b = [g.web for g in w.groups]
    c = w.results.wave.canvas

    def drive(name, edge=8, hops=24):
        QTest.qWait(200)
        assert a.live() and w.isVisible()
        visible = [s for s in (a,b) if s.live() and s.g.isVisible()]
        texts = [snapshot(v)["text"] for v in visible]
        old_cursor = [(v.current().textCursor().position(), v.current().textCursor().anchor()) for v in visible]
        original = driver.rect()
        dpr = w.devicePixelRatioF()
        width = round(max(40, min(354, w.width() - 1020)) * dpr)
        height = round(max(20, min(184, w.height() - 652)) * dpr)
        if edge==2:
            height=0
        elif edge==6:
            width=0
        wall, host, native, moves = [], [], [], set()
        active = delayed = 0
        counts0 = _times()
        counters.clear()
        if edge:
            driver.send(driver.window,0x0231,0,0)
        for index in list(range(1,hops+1))+list(range(hops-1,-1,-1)):
            dx,dy=round(index*width/hops),round(index*height/hops)
            start = time.perf_counter()
            thread = time.thread_time()
            driver.step(original,dx,dy,edge)
            native.append((time.perf_counter()-start)*1000)
            delayed += int(driver.check_layout(w, app) != 0)
            moves.add((w.width(),w.height()))
            host.append((time.thread_time()-thread)*1000)
            wall.append((time.perf_counter()-start)*1000)
            if hasattr(w, "live_resize") and w.live_resize.controls is not None:
                active += 1
        counts1 = _times()
        raw_counters = {key:stats(t) for key,t in counters.items() if t}
        released = time.perf_counter()
        if edge:
            driver.send(driver.window,0x0232,0,0)
        app.processEvents()
        end_ms=(time.perf_counter()-released)*1000
        QTest.qWait(320)
        views=[]
        for view, expected, caret in zip(visible, texts, old_cursor):
            wait(lambda page=view: page.live() and not page.dirty, 15)
            s = snapshot(view)
            assert s["text"]==expected==view.current().toPlainText(), name
            assert (s["position"],s["anchor"])==caret, (name,caret,s["position"],s["anchor"])
            assert s["layout"]==s["viewport"], (name,s["layout"],s["viewport"])
            views.append(s["layout"])
        assert len(moves)>=min(hops,15),len(moves)
        data = dict(steps=len(wall), distinct=len(moves), ms=stats(wall), native=stats(native),
                    thread_cpu=stats(host), end_ms=round(end_ms,3), calls=raw_counters, views=views)
        data["preview_steps"] = active
        data["extra_dispatch_steps"] = delayed
        data["first_ms"] = round(wall[0],3)
        data["system_cpu"] = round(100 * (1 - (counts1[0]-counts0[0])/max(1,counts1[1]-counts0[1])),1)
        if hasattr(w,"live_resize"):
            assert w.updatesEnabled() and w.live_resize.controls is None
            data["physical"] = driver.compare_rects(w, visible)
            if edge:
                assert active, name
        report["scenarios"][name]=data
        record()
        print(name,len(wall),"events",stats(wall), "paint",raw_counters.get("Canvas.paintEvent",{}).get("sum_ms"),flush=True)

    def extra_checks():
        state = w.live_resize
        results = report["recovery"] = {}

        def assert_live(key, views=(a,b)):
            wait(lambda: all(v.live() and v.page.isVisible() for v in views), 30)
            QTest.qWait(255)
            assert w.updatesEnabled() and state.controls is None
            assert all(not v.current().updatesEnabled() for v in views)
            assert all(not v.errors for v in views)
            results[key] = driver.compare_rects(w, views)
            for v in views:
                s = snapshot(v)
                host = v.current().toPlainText()
                assert s["text"] == host, (key,v.g.number,len(s["text"]),len(host))
                assert all(abs(x-y) <= 1 for x,y in zip(s["layout"],s["viewport"]))
            if c.isVisible():
                wait(lambda:c.has_frame() and c._frame[1] == c.viewport().size(),15)
            record()

        original = driver.rect()
        ratio = w.devicePixelRatioF()
        start = (c.trace,c.a,c.b,c.left,c.span,len(c.signals))
        for title,dx,dy,edge,release in (
            ("smaller", 307, 122, 8, 0x0232),
            ("cancelled", 155, 74, 4, 0x001F),
            ("idle", 147, 62, 8, None),
            ("restored", 0, 0, 8, 0x0232),
        ):
            driver.send(driver.window, 0x0231, 0, 0)
            driver.step(original, round(dx * ratio), round(dy * ratio), edge)
            driver.check_layout(w, app)
            layer = state.controls
            assert layer is not None and layer.image is not None, title
            results[title + "_during"] = driver.compare_rects(w, (a,b))
            if title == "smaller":
                image = layer.image.copy(0,0,round(w.width()*ratio),round(w.height()*ratio))
                rects = [(QRect(v.page.mapTo(w,QPoint()),v.page.size()), v.page) for v in (a,b)]
            if release:
                driver.send(driver.window,release,0,0)
                assert w.updatesEnabled() and state.controls is None, title
            else:
                wait(lambda:w.updatesEnabled() and state.controls is None,3)
            assert not state.priority.active, title
            if release != 0x0232:
                driver.send(driver.window,0x0232,0,0)
            assert_live(title)
            if title == "smaller":
                # The preview excludes the two live WebViews. Use only the
                # local test editors captured at the matching final geometry.
                pixels = [(r,page.grab_editor()) for r,page in rects]
                painter = QPainter(image)
                try:
                    for r, bitmap in pixels:
                        assert not bitmap.isNull()
                        painter.drawImage(r,bitmap)
                finally:
                    painter.end()
                assert image.save(str(out/"during.png"))
                assert capture_window(w).save(str(out/"released.png"))

        assert (c.trace,c.a,c.b,c.left,c.span,len(c.signals)) == start
        w.rotate_groups()
        assert_live("vertical_split")
        w.hide_side()
        assert_live("side_hidden")
        w.show_side(0)
        assert_live("side_restored")
        w.rotate_groups()
        # Exercise a synchronous host edit while the web refresh cannot
        # deliver. Do not rely on a later index scan to bring a pane up to date.
        editor = b.current()
        previous = editor.toPlainText()
        before = editor.path.read_bytes()
        w.editor_splitter.hide()
        QTest.qWait(125)
        editor.insertPlainText("// 隐藏更新 🌊")
        w.analysis_timer.stop()
        QTest.qWait(160)
        assert a.dirty and b.dirty
        assert all(not v.g.isVisible() for v in (a,b))
        expected = editor.toPlainText()
        assert previous != expected
        w.editor_splitter.show()
        wait(lambda: all(v.live() and not v.dirty for v in (a,b)), 12)
        assert_live("synchronized_after_hidden_edit")
        assert all(snapshot(v)["text"] == expected for v in (a,b))
        editor.undo()
        wait(lambda: all(v.live() and not v.dirty for v in (a,b)), 12)
        assert all(snapshot(v)["text"] == previous for v in (a,b))
        assert editor.path.read_bytes() == before
        results["hidden_undo_kept_original"] = True
        w.showMinimized()
        wait(w.isMinimized)
        QTest.qWait(220)
        assert w.updatesEnabled() and state.controls is None
        w.showNormal()
        wait(lambda: not w.isMinimized() and not a.dirty and not b.dirty)
        assert_live("after_minimize")
        w.showMaximized()
        wait(w.isMaximized)
        assert_live("maximized")
        w.showNormal()
        wait(lambda: not w.isMaximized())
        assert_live("after_maximize")
        w.join_groups()
        assert_live("joined", (a,))
        assert (c.trace,c.a,c.b,c.left,c.span,len(c.signals)) == start

    try:
        wait(lambda:w.project and a.live() and c.trace,50)
        driver=Edges(w)
        report["dpi"]=w.devicePixelRatioF()
        report["initial"]=[w.width(),w.height()]
        w.current().goto(5, 8)
        QTest.qWait(250)
        drive("normal")
        drive("right",2)
        drive("bottom",6)
        drive("top_left",4)
        twin=w.split_current()
        wait(lambda:b.live() and b.current() is twin,45)
        drive("split")
        trace=dense(out)
        c.set_trace(trace)
        c.show_time(15432)
        wait(lambda: c.trace is trace)
        QTest.qWait(350)
        drive("dense",8,18)
        drive("programmatic",0,14)
        assert c.a==15432 and len(c.signals)==60 and c.trace is trace
        report["wave"]={"a":c.a,"span":c.span,"signals":len(c.signals)}
        assert capture_window(w).save(str(out/"restored.png"))
        old=snapshot(b)["text"]
        assert b.send("type",text="// 缩放后 🌊")
        assert w.flush_editor()
        wait(lambda:"缩放后 🌊" in twin.toPlainText())
        twin.undo()
        wait(lambda:not a.dirty and not b.dirty and a.live() and b.live())
        assert snapshot(a)["text"]==old==snapshot(b)["text"]
        assert not a.errors and not b.errors
        report["input_after_resize"]=True
        if hasattr(w,"live_resize"):
            extra_checks()
        report["ok"]=True
        record()
    finally:
        for ed in w.all_editors():
            ed.document().setModified(False)
        w.close()
        QTest.qWait(120)
        faulthandler.cancel_dump_traceback_later()


if __name__=="__main__":
    run(sys.argv[1])

