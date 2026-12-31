"""Exercise a native Windows workbench with repeated edits on a fresh example."""

from __future__ import annotations

import argparse
import ctypes as ct
import faulthandler
import gc
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def resources():
    """Track the host process separately from its WebView2 subprocesses."""
    class Memory(ct.Structure):
        _fields_ = [
            ("cb", ct.c_uint32), ("faults", ct.c_uint32),
            ("peak", ct.c_size_t), ("working", ct.c_size_t),
            ("pool_peak", ct.c_size_t), ("pool", ct.c_size_t),
            ("nonpaged_peak", ct.c_size_t), ("nonpaged", ct.c_size_t),
            ("pagefile", ct.c_size_t), ("pagefile_peak", ct.c_size_t),
            ("private", ct.c_size_t),
        ]

    process = ct.c_void_p(-1)
    handles = ct.c_uint32()
    mem = Memory()
    mem.cb = ct.sizeof(mem)
    assert ct.windll.kernel32.GetProcessHandleCount(process, ct.byref(handles))
    assert ct.windll.psapi.GetProcessMemoryInfo(process, ct.byref(mem), mem.cb)
    return dict(
        user=ct.windll.user32.GetGuiResources(process, 1),
        gdi=ct.windll.user32.GetGuiResources(process, 0),
        handles=handles.value, working_bytes=mem.working, private_bytes=mem.private,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New folder under outputs/")
    parser.add_argument("--lang", choices=("zh", "en"), required=True)
    parser.add_argument("--rounds", type=int, default=200)
    args = parser.parse_args()
    if not __debug__ or os.name != "nt" or not 2 <= args.rounds <= 2000:
        parser.error("Use Windows without -O and choose 2 to 2000 rounds")
    target = args.output.resolve()
    if not target.is_relative_to(ROOT / "outputs") or target == ROOT / "outputs":
        parser.error("Use a new folder inside outputs/")
    target.mkdir(parents=True, exist_ok=False)
    os.environ.update(VERILOG_STUDIO_HOME=str(target / "profile"), TEMP=str(target), TMP=str(target))
    os.environ.pop("QT_QPA_PLATFORM", None)
    native = ROOT / "build/native"
    sys.path[:0] = [str(native), str(ROOT / ".deps"), str(ROOT)]
    import studio

    assert Path(studio.__file__).resolve().is_relative_to(native)
    studio.ROOT = ROOT
    from studio.i18n import configure

    configure(args.lang)
    from tests.verify_monaco import QApplication, Qt, QTest, Studio, example_directory, initialize, snapshot, wait
    from tests.verify_resize import Edges
    from PyQt5.QtWidgets import QMessageBox

    faulthandler.enable()
    faulthandler.dump_traceback_later(max(600, args.rounds * 8), exit=True)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    initialize(app)
    app.setQuitOnLastWindowClosed(False)

    def fail(*_):
        raise AssertionError("Unexpected dialog during isolated workflow")

    QMessageBox.warning = QMessageBox.critical = fail
    w = Studio(example_directory(True))
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.prefer_monaco = True
    w.resize(1420, 880)
    w.show()
    if w.isMinimized():
        w.showNormal()
    left, right = [group.web for group in w.groups]
    report = dict(
        version=studio.VERSION, language=args.lang,
        manifest=hashlib.sha256((native / "modules.json").read_bytes()).hexdigest(),
        requested=args.rounds, rounds=0, splits=0, edits=0, undos=0,
        switches=0, edge_pairs=0, drags=0, tab_cycles=0, checkpoints=[], ok=False,
    )
    start = time.perf_counter()

    def record():
        (target / "checks.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    def synced():
        return all(web.live() and not web.dirty and not web.cursor_pending for web in (left, right))

    def identical(text):
        return snapshot(left)["text"] == text == snapshot(right)["text"]

    record()
    try:
        wait(lambda: w.project and w.current() and left.live() and w.results.wave.canvas.trace, 85)
        editor = w.current()
        assert editor.path.name == "pulse_counter.v" and editor.path.resolve().is_relative_to(target)
        original = editor.toPlainText()
        source = editor.path.read_bytes()
        extra = editor.path.parent / "辅助视图 tab cycle.vh"
        content = "// 临时视图 · repeated document switching\n"
        with extra.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        assert snapshot(left)["text"] == original
        assert snapshot(left)["monacoLanguage"].lower() == ("en" if args.lang == "en" else "zh-cn")
        canvas = w.results.wave.canvas
        signal = next(s for s in canvas.signals if s.name == "carry")
        ticks = 115000000 // canvas.trace.ticks_fs, 125000000 // canvas.trace.ticks_fs
        canvas.b = ticks[1]
        assert canvas.reveal(signal.path, 115000000)
        assert (canvas.a, canvas.b) == ticks
        driver = Edges(w)
        for i in range(args.rounds):
            if i % 10 == 0:
                if i:
                    w.focus_group(0)
                    w.join_groups()
                    wait(lambda: left.live() and left.current() is editor, 30)
                other = w.open_file(extra)
                wait(lambda tab=other: left.live() and left.current() is tab, 25)
                assert snapshot(left)["text"] == content
                assert w.close_view(other)
                w.activate_view(editor)
                wait(lambda: left.live() and left.current() is editor, 25)
                assert snapshot(left)["text"] == original
                report["tab_cycles"] += 1
                twin = w.split_current()
                wait(synced, 55)
                assert identical(original)
                report["splits"] += 1
            twin.goto(16, 1)
            wait(synced, 15)
            text = f"// {i:04} 双栏 · RTL\n"
            assert right.send("type", text=text)
            wait(lambda typed=text: typed in editor.toPlainText() and synced(), 15)
            assert identical(editor.toPlainText())
            report["edits"] += 1
            if i % 5 == 0:
                # Drag in both directions with unsaved changes in the shared document.
                origin = driver.rect()
                driver.send(driver.window, 0x231, 0, 0)
                try:
                    for step in (1, 3, 5, 4, 2, 0):
                        driver.step(origin, 14 * step, 7 * step, 4 if i % 10 else 8)
                        QTest.qWait(12)
                finally:
                    driver.send(driver.window, 0x232, 0, 0)
                QTest.qWait(100)
                wait(synced, 15)
                assert w.updatesEnabled() and w.live_resize.controls is None
                driver.compare_rects(w, (left, right))
                assert text in editor.toPlainText() and identical(editor.toPlainText())
                report["drags"] += 1
            editor.undo()
            wait(lambda: editor.toPlainText() == original and synced(), 15)
            assert identical(original)
            report["undos"] += 1
            w.switch_view("code")
            wait(lambda: w.view_mode == "code" and w.results.isHidden() and synced())
            area = w.windowHandle().screen().availableGeometry()
            w.resize(min(area.width() - 32, 1140 + ((i * 7) % 11) * 30),
                     min(area.height() - 48, 715 + (i % 8) * 18))
            QTest.qWait(45)
            w.switch_view("wave")
            wait(lambda: w.view_mode == "wave" and w.editor_area.isHidden() and canvas.isVisible())
            canvas.zoom(.6)
            canvas.edge(1)
            assert canvas.a == ticks[1]
            canvas.edge(-1)
            assert (canvas.a, canvas.b) == ticks
            report["edge_pairs"] += 1
            canvas.fit()
            w.switch_view("work")
            wait(lambda: w.view_mode == "work" and synced() and w.editor_area.isVisible() and w.results.isVisible(), 30)
            report["switches"] += 3
            assert identical(original) and (canvas.a, canvas.b) == ticks
            assert editor.path.read_bytes() == source and not editor.document().isModified()
            assert not (left.errors or right.errors or left.failed or right.failed)
            report["rounds"] += 1
            if i == 0 or (i + 1) % 10 == 0 or i == args.rounds - 1:
                gc.collect()
                QTest.qWait(180)
                stat = dict(round=i + 1, seconds=round(time.perf_counter() - start, 3), **resources())
                report["checkpoints"].append(stat)
                print(stat, flush=True)
                record()
        w.focus_group(0)
        w.join_groups()
        wait(left.live)
        assert w.flush_editor() and snapshot(left)["text"] == original and editor.path.read_bytes() == source
        report.update(ok=True, unchanged=True, seconds=round(time.perf_counter() - start, 3))
    finally:
        record()
        for view in w.all_editors():
            view.document().setModified(False)
        w.close()
        QTest.qWait(260)
        faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
