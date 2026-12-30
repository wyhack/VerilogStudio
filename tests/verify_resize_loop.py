"""Check the editor under a nested Win32 resize loop without QTest inside the loop.

The test pumps only the current thread's Win32 messages. It does not interact
with the physical cursor, keyboard or other windows.
"""

from __future__ import annotations

import ctypes as ct
import faulthandler
import json
import os
import time
from ctypes import wintypes as win
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from studio.ui.files import example_directory
from studio.ui.resizing import LiveResize
from studio.ui.theme import initialize
from studio.ui.workbench import Studio
from tests.verify_monaco import snapshot, wait
from tests.verify_resize import Edges, dense, stats


def run(output, build):
    if not __debug__ or os.name != "nt":
        raise RuntimeError("Use Windows without -O")
    out = Path(output).resolve()
    out.mkdir(exist_ok=False, parents=True)
    os.environ["VERILOG_STUDIO_HOME"] = str(out / "blank")
    os.environ.pop("QT_QPA_PLATFORM", None)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    initialize(app)
    faulthandler.dump_traceback_later(180, exit=True)
    winapi = ct.WinDLL("user32", use_last_error=True)
    peek = winapi.PeekMessageW
    translate = winapi.TranslateMessage
    dispatch = winapi.DispatchMessageW
    peek.argtypes = [ct.POINTER(win.MSG), win.HWND, win.UINT, win.UINT, win.UINT]
    peek.restype = win.BOOL
    translate.argtypes = [ct.POINTER(win.MSG)]
    dispatch.argtypes = [ct.POINTER(win.MSG)]
    dispatch.restype = ct.c_ssize_t

    def raw_dispatch():
        msg = win.MSG()
        if not peek(ct.byref(msg), None, 0, 0, 1):
            time.sleep(0.0005)
            return
        if msg.message == 0x12:
            raise SystemExit("QUIT")
        translate(ct.byref(msg))
        dispatch(ct.byref(msg))

    draws = []
    original = LiveResize.draw

    def counted(self):
        original(self)
        if self.controls is not None and self.controls.image is not None:
            draws.append((self.win.width(), self.win.height()))

    LiveResize.draw = counted
    w = Studio(example_directory(True))
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.resize(1390, 880)
    w.show()
    a, b = [g.web for g in w.groups]
    c = w.results.wave.canvas
    report = {"build": build, "ok": False, "runs": []}

    def save():
        (out / "modal.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")

    def exercise(label, views):
        QTest.qWait(280)
        origin = driver.rect()
        expected = [snapshot(v)["text"] for v in views]
        group = {"name": label, "accepted": 0, "frames": 0, "max_ms": 0}
        report["runs"].append(group)
        driver.send(driver.window, 0x231, 0, 0)
        try:
            times = []
            for i in list(range(1, 11)) + list(range(9, -1, -1)):
                begin = time.perf_counter()
                before = len(draws)
                driver.step(origin, 18 * i, 10 * i, 8)
                # No QTest, QApplication.processEvents or Python/Qt event loop here.
                while len(draws) == before and time.perf_counter() - begin < 0.38:
                    raw_dispatch()
                elapsed = (time.perf_counter() - begin) * 1000
                group["accepted"] += 1
                group["frames"] += int(len(draws) > before)
                group["max_ms"] = max(group["max_ms"], round(elapsed, 3))
                times.append(elapsed)
                if len(draws) == before:
                    print("missing", label, i, w.size(), w.updatesEnabled(), flush=True)
                    save()
                    raise AssertionError("Preview did not advance inside Win32 nested loop")
                assert draws[-1] == (w.width(), w.height())
                driver.compare_rects(w, views)
            group["ms"] = stats(times)
        finally:
            driver.send(driver.window, 0x232, 0, 0)
        QTest.qWait(300)
        assert w.updatesEnabled() and not w.live_resize.armed
        assert w.live_resize.controls is None
        for v, old in zip(views, expected):
            s = snapshot(v)
            assert s["text"] == old == v.current().toPlainText()
            assert s["layout"] == s["viewport"]
        driver.compare_rects(w, views)
        print(group, flush=True)
        save()

    try:
        wait(lambda: w.project and a.live() and c.trace, 60)
        driver = Edges(w)
        exercise("single", (a,))
        twin = w.split_current()
        wait(lambda: b.live() and b.current() is twin, 50)
        exercise("split", (a, b))
        c.set_trace(dense(out))
        c.show_time(15432)
        wait(c.has_frame)
        exercise("dense", (a, b))
        assert c.a == 15432
        report["ok"] = True
        save()
    finally:
        for ed in w.all_editors():
            ed.document().setModified(False)
        w.close()
        QTest.qWait(150)
        LiveResize.draw = original
        faulthandler.cancel_dump_traceback_later()
