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

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from studio.jobqueue import _times
from studio.ui.files import example_directory
from studio.ui.resizing import LiveResize
from studio.ui.theme import initialize
from studio.ui.workbench import Studio
from tests.verify_monaco import snapshot, wait
from tests.verify_resize import Edges, dense, stats


def presented_pixels(w, driver, views):
    """Compare the test client's actual control pixels, excluding live editor HWNDs."""
    page = views[0].page
    read = getattr(page.api, "vs_webview_controls", None)
    if not read:
        return {"available": False}
    client = win.RECT()
    assert ct.windll.user32.GetClientRect(driver.window, ct.byref(client))
    width, height = client.right, client.bottom
    observed = QImage(width, height, QImage.Format_RGB32)
    assert not observed.isNull()
    for attempt in range(4):
        if attempt:
            # Moving the second native pane may invalidate the exposed
            # strip. Pump only this application's events, outside timing.
            QTest.qWait(12)
        if w.live_resize.controls is None:
            return {"available": False}
        if read(page.handle, int(observed.bits()), width, height):
            break
    else:
        # Native copying is optional, e.g. on a remote display or while an
        # invalidated Qt area is waiting for repaint.
        return {"available": False}
    editors = driver.compare_rects(w, views)
    expected = w.live_resize.controls.image
    samples = matches = 0
    for y in range(5, height, 17):
        for x in range(5, width, 19):
            if any(a <= x < b and c <= y < d for a, c, b, d in editors):
                continue
            samples += 1
            matches += observed.pixel(x, y) == expected.pixel(x, y)
    assert samples > 100 and matches >= samples * 0.995, (samples, matches)
    return {"available": True, "samples": samples, "matches": matches, "retries": attempt}


def run(output, build, *, reference_client=None):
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
    report = {"build": build, "ok": False, "runs": [], "bursts": [], "dpi": w.devicePixelRatioF()}

    def save():
        (out / "modal.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")

    def exercise(label, views, category="runs"):
        QTest.qWait(280)
        origin = driver.rect()
        client = [w.width(), w.height()]
        if reference_client:
            assert client == list(reference_client), (client, reference_client)
        # A/B runs may choose a common client and travel on both builds.
        low_w = max(w.minimumWidth(), 1010 if reference_client else 0)
        low_h = max(w.minimumHeight(), 640 if reference_client else 0)
        step_x = max(0, min(18, int((client[0] - low_w - 3) * report["dpi"] / 10)))
        step_y = max(0, min(10, int((client[1] - low_h - 3) * report["dpi"] / 10)))
        assert max(step_x, step_y) >= report["dpi"], "Insufficient room for distinct sizes"
        assert w.isVisible() and not w.isMinimized() and not w.isMaximized(), "Window not resizable"
        expected = [snapshot(v)["text"] for v in views]
        group = {"name": label, "accepted": 0, "frames": 0, "max_ms": 0,
                 "client": client, "step_pixels": [step_x, step_y]}
        report.setdefault(category, []).append(group)
        group["starts"] = dict(visible=w.isVisible(), minimized=w.isMinimized(),
                               maximized=w.isMaximized(), web=all(v.live() for v in views))
        if category == "hover":
            driver.send(driver.window, 0x00A0, 17, 0)  # Bottom-right non-client hover.
            QTest.qWait(100)
        start_cpu = _times()
        first = time.perf_counter()
        driver.send(driver.window, 0x231, 0, 0)
        try:
            times = []
            for i in list(range(1, 11)) + list(range(9, -1, -1)):
                begin = time.perf_counter() if times else first
                before = len(draws)
                driver.step(origin, step_x * i, step_y * i, 8)
                # No QTest, QApplication.processEvents or Python/Qt event loop here.
                while len(draws) == before and time.perf_counter() - begin < 0.38:
                    raw_dispatch()
                elapsed = (time.perf_counter() - begin) * 1000
                group["accepted"] += 1
                group["frames"] += int(len(draws) > before)
                group["max_ms"] = max(group["max_ms"], round(elapsed, 3))
                times.append(elapsed)
                if len(draws) == before:
                    group["missing"] = dict(size=[w.width(), w.height()], minimized=w.isMinimized(),
                                            armed=w.live_resize.armed, visible=w.isVisible(),
                                            enabled=w.updatesEnabled(), web=all(v.live() for v in views))
                    print("missing", label, i, group["missing"], flush=True)
                    save()
                    raise AssertionError("Preview did not advance inside Win32 nested loop")
                assert draws[-1] == (w.width(), w.height())
                driver.compare_rects(w, views)
            hint = getattr(w.live_resize, "priority", None)
            group["priority_hint"] = bool(hint and hint.active)
            group["hover_hit"] = bool(getattr(w.live_resize.controls, "hover_hit", False))
            group["first_ms"] = round(times[0], 3)
            group["over_50ms"] = sum(d > 50 for d in times)
            group["bulk"] = bool(getattr(w.live_resize.controls, "bulk", False))
            group["ms"] = stats(times)
            group["samples_ms"] = [round(v, 3) for v in times]
            end_cpu = _times()
            used = 1 - (end_cpu[0] - start_cpu[0]) / max(1, end_cpu[1] - start_cpu[1])
            group["system_cpu"] = round(100 * used, 1)
            group["display"] = presented_pixels(w, driver, views)
        finally:
            driver.send(driver.window, 0x232, 0, 0)
        QTest.qWait(300)
        assert w.updatesEnabled() and not w.live_resize.armed
        assert w.live_resize.controls is None
        if hint:
            assert not hint.active
        for v, old in zip(views, expected):
            s = snapshot(v)
            assert s["text"] == old == v.current().toPlainText()
            assert s["layout"] == s["viewport"]
        driver.compare_rects(w, views)
        print(label, group["ms"], "CPU", group["system_cpu"], flush=True)
        save()

    def burst(label, views):
        # Six sizes can arrive before a single idle callback. Check the last
        # physical rectangle of each burst, including a release with a frame
        # still pending. Do not require painting obsolete intermediate sizes.
        base = driver.rect()
        start_width, start_height = w.width(), w.height()
        original = [snapshot(v) for v in views]
        scale = w.devicePixelRatioF()
        steps = [1, 8, 3, 11, 6, 14, 4, 9, 2, 10, 5, 0]
        # At 150% a 1080p screen has less than 100 logical pixels of
        # vertical travel above the window minimum. Do not ask Windows for
        # an impossible size and mistake its minimum track size for lag.
        low_w = max(w.minimumWidth(), 1010 if reference_client else 0)
        low_h = max(w.minimumHeight(), 640 if reference_client else 0)
        tx = min(182, max(0, start_width - low_w - 4))
        ty = min(112, max(0, start_height - low_h - 4))
        assert max(tx, ty) >= 28, "Insufficient window travel"
        last_x, last_y = min(tx, 37), min(ty, 19)
        frames = len(draws)
        elapsed = []
        driver.send(driver.window, 0x231, 0, 0)
        previous = 0
        try:
            for goal in steps:
                t0 = time.perf_counter()
                start = len(draws)
                for i in range(1, 7):
                    progress = (previous * (6 - i) + goal * i) / (6 * max(steps))
                    dx, dy = round(progress * tx), round(progress * ty)
                    driver.step(base, round(dx * scale), round(dy * scale), 4)
                previous = goal
                target = driver.rect()
                dims = (target.right - target.left, target.bottom - target.top)
                expected = (base.right - base.left - round(dx * scale),
                            base.bottom - base.top - round(dy * scale))
                assert dims == expected, (goal, scale, dims, expected, start_width, start_height,
                                          w.minimumWidth(), w.minimumHeight())
                while time.perf_counter() - t0 < 2:
                    if len(draws) > start and draws[-1] == (w.width(), w.height()):
                        if (abs(w.width() - (start_width - dx)) <= 1 and
                                abs(w.height() - (start_height - dy)) <= 1):
                            break
                    raw_dispatch()
                else:
                    raise AssertionError("Latest window size did not reach the preview")
                elapsed.append(1000 * (time.perf_counter() - t0))
                driver.compare_rects(w, views)
            driver.step(base, round(last_x * scale), round(last_y * scale), 8)
        finally:
            driver.send(driver.window, 0x232, 0, 0)
        QTest.qWait(400)
        assert w.updatesEnabled() and not w.live_resize.armed and w.live_resize.controls is None
        assert abs(w.width() - start_width + last_x) <= 1 and abs(w.height() - start_height + last_y) <= 1
        driver.compare_rects(w, views)
        for v, old in zip(views, original):
            new = snapshot(v)
            assert all(new[key] == old[key] for key in ("text", "position", "anchor"))
            assert new["layout"] == new["viewport"]
        result = dict(name=label, changes=6 * len(steps) + 1, targets=len(steps),
                      samples_ms=[round(v, 3) for v in elapsed],
                      travel=[tx, ty], draws=len(draws) - frames, ms=stats(elapsed), release=True)
        report["bursts"].append(result)
        print("burst", result, flush=True)
        driver.step(base, 0, 0, 0)
        QTest.qWait(350)
        driver.compare_rects(w, views)
        save()

    def activation(views):
        # Deliver only to this test window, without activating or moving
        # another application. Exercise both sides of the first size event.
        base = driver.rect()
        before = [snapshot(v)["text"] for v in views]
        report["activation"] = []
        for phase in ("before_size", "pending_frame"):
            driver.send(driver.window, 0x231, 0, 0)
            initial = len(draws)
            try:
                if phase == "before_size":
                    app.sendEvent(w, QEvent(QEvent.ActivationChange))
                driver.step(base, 42, 20, 8)
                if phase == "pending_frame":
                    app.sendEvent(w, QEvent(QEvent.ActivationChange))
                deadline = time.perf_counter() + 1
                while len(draws) == initial and time.perf_counter() < deadline:
                    raw_dispatch()
                assert len(draws) > initial and draws[-1] == (w.width(), w.height()), phase
                driver.compare_rects(w, views)
            finally:
                driver.send(driver.window, 0x1F if phase == "pending_frame" else 0x232, 0, 0)
            assert w.updatesEnabled() and not w.live_resize.armed
            driver.step(base, 0, 0, 0)
            QTest.qWait(320)
            driver.compare_rects(w, views)
            assert [snapshot(v)["text"] for v in views] == before
            report["activation"].append(phase)
            save()

    try:
        wait(lambda: w.project and a.live() and c.trace, 60)
        # Windows may pass a minimized startup state to the first top-level
        # window. Establish a normal client once before taking any samples.
        report["initially_minimized"] = w.isMinimized()
        if w.isMinimized():
            w.showNormal()
            wait(lambda: not w.isMinimized() and a.live() and a.page.isVisible(), 15)
            QTest.qWait(350)
        if reference_client:
            w.resize(*reference_client)
            QTest.qWait(350)
        driver = Edges(w)
        exercise("single", (a,))
        if not reference_client:
            exercise("border_hover", (a,), "hover")
            w.find_bar.present(True)
            w.find_bar.query.setText("pulse")
            w.find_bar.repl.setText("backup")
            wait(lambda: w.find_bar.isVisible() and a.live(), 15)
            exercise("find_replace", (a,), "panels")
            assert w.find_bar.query.text() == "pulse" and w.find_bar.repl.text() == "backup"
            w.find_bar.dismiss()
            w.toggle_ai(True)
            w.ai.question.setPlainText("Local resize fixture")
            wait(lambda: w.ai.isVisible() and a.live(), 15)
            exercise("assistant", (a,), "panels")
            assert w.ai.question.toPlainText() == "Local resize fixture" and w.ai.job is None
            w.toggle_ai(False)
            wait(lambda: not w.ai.isVisible() and a.live(), 15)
        twin = w.split_current()
        wait(lambda: b.live() and b.current() is twin, 50)
        exercise("split", (a, b))
        c.set_trace(dense(out))
        c.show_time(15432)
        wait(c.has_frame)
        exercise("dense", (a, b))
        burst("reverse", (a, b))
        if not reference_client:
            activation((a, b))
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
