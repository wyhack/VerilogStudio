"""Cold startup, editor handoff and directory delivery."""

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest

from studio.storage import json_data, log_tail, read_source, save_json
from studio.ui.assistant import AiPane
from studio.ui.monaco import Channel
from studio.ui.panels import CONSOLE_LINES, Console, LogRelay
from studio.ui.workbench import Studio
from studio.ui.theme import GOLD, MINT, RED
from tests.base import TempCase
from tests.test_ui import GuiCase, until
from tools import runtime_manifest


class Preparation(GuiCase):
    def test_input_and_draft_scheduling_do_not_wait_for_history(self):
        from studio.ui.history import _open_history

        release, entered = Event(), Event()

        def slow_open():
            entered.set()
            if not release.wait(15):
                raise OSError("Timeout in test")
            return _open_history()

        try:
            with patch("studio.ui.history._open_history", side_effect=slow_open):
                w = self.view(Studio(fresh_demo=True))
                until(lambda: entered.is_set() and w.current(), 8)
                ed = w.current()
                ed.insertPlainText("// 启动输入 🌊")
                self.assertIn(ed.path, w.pending_drafts)
                w.sync_drafts(False)
                self.assertTrue(w.force_timer.isActive())
                self.assertTrue(w.history_check.isActive())
                self.assertTrue(w.recovery_badge.isHidden())
        finally:
            release.set()
        until(lambda: w.history_open is None)
        self.assertTrue(w.lock.isLocked())
        w.sync_drafts()
        from studio.history import History

        observer = History("observer")
        try:
            entries = observer.records(drafts=True)
            self.assertEqual([ed.path], [r.path for r in entries])
            self.assertIn(ed.toPlainText(), observer.read(entries[0]))
        finally:
            observer.close()
        self.assertNotIn("// 启动输入", read_source(ed.path))
        self.assertFalse(w.recoverable())

    def test_history_error_does_not_prevent_open_or_edit(self):
        with patch("studio.ui.history._open_history", side_effect=OSError("test busy")):
            w = self.window()
            until(lambda: w.history_open is None)
        self.assertIsNone(w.history)
        self.assertTrue(w.recovery_badge.isVisible())
        self.assertIn("test busy", w.recovery_badge.toolTip())
        w.current().insertPlainText("// local")
        self.assertTrue(w.current().document().isModified())

    def test_close_before_initial_open_cancels_example_and_releases_lock(self):
        w = Studio(fresh_demo=True)
        self.windows.append(w)
        self.assertTrue(w.initial_open.isActive())
        self.assertTrue(w.close())
        QTest.qWait(100)
        self.assertFalse(w.initial_open.isActive())
        self.assertFalse(w.history_check.isActive())
        self.assertIsNone(w.history_open)
        self.assertIsNone(w.loading)
        self.assertIsNone(w.project)
        self.assertFalse(w.initial_location.exists())
        self.assertFalse(w.lock.isLocked())

    def test_ime_keeps_editor_until_commit_and_current_epoch(self):
        w = self.window()
        web, ed = w.editors.web, w.current()
        ed.use_renderer(True)
        ed.goto(1, 1)
        source = ed.toPlainText()
        size = ed.document().characterCount() - 1
        web.channel = Channel(ed, 1, size=size)
        web.load_timer.start()
        self.app.sendEvent(ed, QInputMethodEvent("shuru", []))
        web.local_quiet_at = 0
        self.assertTrue(web.local_input(ed))
        web.on_message(dict(kind="opened", id=ed.view_id, epoch=1, size=size))
        self.assertTrue(web.channel.waiting)
        self.assertTrue(ed.updatesEnabled())
        self.assertIsNone(ed.web)
        self.assertFalse(web.load_timer.isActive())
        self.assertEqual(ed.toPlainText(), source)
        event = QInputMethodEvent()
        event.setCommitString("// 输入🌊")
        self.app.sendEvent(ed, event)
        self.assertEqual(ed.toPlainText(), "// 输入🌊" + source)
        self.assertTrue(web.local_input(ed))
        web.local_quiet_at = 0
        self.assertFalse(web.local_input(ed))
        self.assertTrue(web.dirty)
        web.channel = Channel(ed, 2, size=ed.document().characterCount() - 1)
        web.dirty = False
        web.on_message(dict(kind="opened", id=ed.view_id, epoch=2, size=web.channel.size))
        self.assertIs(ed.web, web)
        web.reset_view()
        ed.undo()
        self.assertEqual(ed.toPlainText(), source)

    def test_equal_size_replacement_during_open_beats_stale_page(self):
        w = self.window()
        web, ed = w.editors.web, w.current()
        ed.use_renderer(True)
        size = ed.document().characterCount() - 1
        web.channel = Channel(ed, 4, size=size)
        ed.replace_range(0, 2, "AB")
        web.local_quiet_at = 0
        self.assertTrue(web.dirty)
        web.on_message(dict(kind="opened", id=ed.view_id, epoch=4, size=size))
        self.assertIsNone(ed.web)
        self.assertTrue(ed.updatesEnabled() and ed.toPlainText().startswith("AB"))

    def test_assistant_created_only_on_first_command(self):
        w = self.window()
        self.assertIsNone(w._assistant)
        w.switch_view("code")
        w.switch_view("work")
        w.current().stopQuick.emit()
        w.toggle_ai(False)
        self.assertIsNone(w._assistant)
        self.assertTrue(w.assistant_slot.isHidden())
        with patch.object(AiPane, "quick_complete") as complete:
            command = next(a for a in w.commands if a.shortcut().toString() == "Ctrl+Alt+Space")
            command.trigger()
            complete.assert_called_once_with(w.project)
        pane = w.ai
        self.assertIs(pane, w.workspace.widget(2))
        self.assertTrue(pane.isHidden())
        w.toggle_ai(True)
        until(pane.isVisible)
        pane.question.setPlainText("offline draft")
        w.switch_view("code")
        self.assertTrue(pane.isHidden())
        w.leave_focus()
        until(pane.isVisible)
        self.assertEqual(pane.question.toPlainText(), "offline draft")
        w.toggle_ai(False)
        self.assertIs(w.ai, pane)
        pane.quickChanged.emit(True)
        self.assertFalse(w.quick_badge.isHidden())
        pane.quickChanged.emit(False)
        self.assertTrue(w.quick_badge.isHidden())

    def test_preview_retains_find_and_assistant_controls(self):
        from studio.ui.resizing import _Controls

        w = self.window()
        w.toggle_ai(True)
        w.find_bar.present(True)
        QTest.qWait(80)
        visible = _Controls(w)
        widgets = [row[0] for row in visible.items]
        self.assertIn(w.assistant_slot, widgets)
        self.assertIn(w.find_bar.query, widgets)
        self.assertIn(w.find_bar.repl, widgets)
        w.find_bar.dismiss()
        self.assertFalse(visible.paint())
        w.toggle_ai(False)

    def test_border_hover_is_bounded_and_invalidated_by_repaint(self):
        import ctypes
        from PyQt5.QtCore import QEvent

        w = self.window()
        drag = w.live_resize
        attempts = []

        def capture(handle, pixels, width, height):
            attempts.append(handle)
            ctypes.memset(pixels, 55, width * height * 4)
            return 1

        page = SimpleNamespace(api=SimpleNamespace(vs_webview_controls=capture), handle=12)
        with patch.object(type(drag), "_visible_page", return_value=page):
            drag.border_hover(2)
            self.assertFalse(drag.hover_timer.isActive())
            drag.border_hover(17)
            self.assertTrue(drag.hover_timer.isActive())
            drag.border_hover(0)
            self.assertFalse(drag.hover_timer.isActive())
            drag.prepare_hover()
            self.assertFalse(drag.take_hover(page).isNull())
            self.assertIsNone(drag.take_hover(page))
            drag.prepare_hover()
            drag.eventFilter(w, QEvent(QEvent.UpdateRequest))
            self.assertIsNone(drag.take_hover(page))
            drag.prepare_hover()
            self.assertIsNone(drag.take_hover(object()))
            drag.prepare_hover()
            drag.abort()
            self.assertIsNone(drag.take_hover(page))
            self.assertEqual(attempts, [12] * 4)
            w.toggle_ai(True)
            drag.prepare_hover()
            self.assertIsNone(drag.take_hover(page))
            self.assertEqual(attempts, [12] * 4)

    def test_priority_lifetime_is_limited_to_actual_resize(self):
        from PyQt5.QtCore import QEvent
        from studio.ui import resizing

        w = self.window()
        drag = w.live_resize
        page = SimpleNamespace(api=None, handle=1)
        with patch.object(resizing, "_thread", PriorityStub()) as api, patch.object(
            type(drag), "_visible_page", return_value=page
        ):
            for reason in ("release", "cancel", "dpi", "idle", "hide", "deactivate", "close"):
                drag.message(resizing.WM_ENTERSIZEMOVE)
                self.assertEqual(api.level, 0)
                drag.message(resizing.WM_SIZING)
                drag.message(resizing.WM_SIZING)
                self.assertEqual(api.level, 1)
                if reason == "idle":
                    drag.settle()
                elif reason in ("hide", "deactivate", "close"):
                    event = {"hide": QEvent.Hide, "deactivate": QEvent.WindowDeactivate, "close": QEvent.Close}
                    drag.eventFilter(w, QEvent(event[reason]))
                else:
                    drag.message({"release": resizing.WM_EXITSIZEMOVE, "cancel": resizing.WM_CANCELMODE,
                                  "dpi": resizing.WM_DPICHANGED}[reason])
                self.assertEqual(api.level, 0)
                drag.abort()
                self.assertFalse(drag.priority.active)
                self.assertTrue(w.updatesEnabled())
            self.assertEqual(api.changes, [1, 0] * 7)

    def test_priority_released_if_control_snapshot_fails(self):
        from studio.ui import resizing

        drag = self.window().live_resize
        with patch.object(resizing, "_thread", PriorityStub()) as api, patch.object(
            type(drag), "_visible_page", return_value=object()
        ), patch.object(resizing, "_Controls", side_effect=MemoryError), patch.object(
            resizing.logging, "exception"
        ):
            drag.message(resizing.WM_ENTERSIZEMOVE)
            drag.message(resizing.WM_SIZING)
            self.assertEqual(api.changes, [1, 0])
            self.assertFalse(drag.priority.active or drag.armed)
            self.assertTrue(drag.win.updatesEnabled())

    def test_restore_priority_retries_a_transient_refusal(self):
        from studio.ui import resizing

        drag = self.window().live_resize
        with patch.object(resizing, "_thread", PriorityStub()) as api:
            drag.priority.begin()
            api.reject = True
            drag.release_priority()
            self.assertTrue(drag.priority.active)
            api.reject = False
            until(lambda: not drag.priority.active, 2)
            self.assertEqual(api.level, 0)

    def test_clipped_overlay_matches_qt_and_falls_back(self):
        import os
        from PyQt5.QtGui import QImage, QColor
        from studio.ui import webview
        from studio.ui.resizing import _Controls

        controls = _Controls(self.window())
        controls.source = QImage(8, 5, QImage.Format_RGB32)
        controls.source.fill(QColor("#153859"))
        controls.source.setPixelColor(1, 2, QColor("#AACCEE"))
        controls.image = QImage(12, 7, QImage.Format_RGB32)
        controls.image.fill(0xFF102030)
        operations = [
            0, 0, 12, 7, 0, 0, 0x123456,
            -3, -1, 6, 5, 0, 0, 0x54789A,
            2, 1, 8, 5, 0, 0, 0,
            10, 4, 16, 18, 0, 0, -1,
        ]
        self.assertFalse(controls._compose(operations))
        self.assertEqual(controls.image.pixel(0, 0), 0xFF54789A)
        self.assertEqual(controls.image.pixel(3, 3), 0xFFAACCEE)
        self.assertEqual(controls.image.pixel(11, 6), 0xFFFFFFFF)
        expected = controls.image.copy()
        controls.api = SimpleNamespace(vs_webview_blit=lambda *args: 0)
        controls.image.fill(0)
        self.assertFalse(controls._compose(operations))
        self.assertEqual(controls.image, expected)
        if os.name == "nt" and webview.DLL.is_file():
            controls.api = webview.library()
            if hasattr(controls.api, "vs_webview_blit"):
                controls.image.fill(0)
                self.assertTrue(controls._compose(operations))
                self.assertEqual(controls.image, expected)

    def test_slow_disk_does_not_block_input_and_last_session_wins(self):
        w = self.window()
        w.recent_finished(wait=True)
        started, release = Event(), Event()
        writes = []

        def hold(path, state):
            writes.append(state)
            started.set()
            assert release.wait(12)
            return save_json(path, state)

        with patch("studio.ui.history.save_json", side_effect=hold):
            try:
                w.state["recent"] = ["a"]
                w.queue_recent()
                self.assertTrue(started.wait(4))
                w.state["recent"].append("b")
                w.queue_recent()
                w.state["recent"].append("c")
                w.queue_recent()
                self.assertEqual(writes[0]["recent"], ["a"])
                edit = w.current()
                original = edit.toPlainText()
                edit.insertPlainText("// local edit\n")
                QTest.qWait(20)
                self.assertFalse(w.recent_task.done())
                self.assertNotEqual(original, edit.toPlainText())
                edit.undo()
                self.assertEqual(original, edit.toPlainText())
            finally:
                release.set()
            until(lambda: w.recent_task is None, 12)
            self.assertEqual([s["recent"] for s in writes], [["a"], ["a", "b", "c"]])
        w.state["recent"] = ["d"]
        w.queue_recent()
        w.state["recent"] = ["latest"]
        w.save_session()
        self.assertEqual(json_data(w.state_path)["recent"], ["latest"])
        self.assertFalse(w.recent_check.isActive())


class PriorityStub:
    def __init__(self):
        self.changes = []
        self.level = 0
        self.reject = False

    def GetCurrentThread(self):
        return 14

    def GetThreadPriority(self, thread):
        assert thread == 14
        return self.level

    def SetThreadPriority(self, thread, level):
        assert thread == 14
        if self.reject:
            return False
        self.changes.append(level)
        self.level = level
        return True


class Scheduling(TempCase):
    def test_leave_other_priorities_and_unavailable_apis_alone(self):
        from studio.ui import resizing

        hint = resizing._ResizePriority()
        with patch.object(resizing, "_thread", None):
            hint.begin()
            self.assertFalse(hint.active)
        with patch.object(resizing, "_thread", PriorityStub()) as api:
            for api.level in (-2, -1, 1, 2, 0x7FFFFFFF):
                hint.begin()
                self.assertFalse(hint.active)
                self.assertTrue(hint.restore())
            api.level, api.reject = 0, True
            hint.begin()
            self.assertFalse(hint.active)
            self.assertEqual(api.changes, [])

    def test_priority_owned_by_calling_thread_only(self):
        from concurrent.futures import ThreadPoolExecutor
        from studio.ui import resizing

        hint = resizing._ResizePriority()
        with patch.object(resizing, "_thread", PriorityStub()) as api, ThreadPoolExecutor(1) as pool:
            pool.submit(hint.begin).result()
            self.assertEqual(api.changes, [])
            hint.begin()
            self.assertFalse(pool.submit(hint.restore).result())
            self.assertEqual(api.level, 1)
            api.level = -1
            self.assertTrue(hint.restore())
            self.assertEqual(api.level, -1)
            self.assertFalse(hint.active)
            self.assertEqual(api.changes, [1])


class ClientPixels(TempCase):
    def client(self, width, height):
        import ctypes
        from ctypes import wintypes

        def query(handle, buffer):
            self.assertEqual(handle, 21)
            box = ctypes.cast(buffer, ctypes.POINTER(wintypes.RECT)).contents
            box.right, box.bottom = width, height
            return 1

        return query

    def test_round_trip_uses_real_client_at_fractional_and_integer_dpi(self):
        from studio.ui import resizing

        win = SimpleNamespace(width=lambda: 1100, height=lambda: 646, winId=lambda: 21)
        for scale, real in [(1.25, (1374, 807)), (1.5, (1649, 968)), (2.0, (2199, 1293))]:
            with self.subTest(scale=scale), patch.object(resizing, "_client_rect", self.client(*real)):
                self.assertEqual(resizing._frame_pixels(win, scale), real)
        with patch.object(resizing, "_client_rect", None):
            self.assertEqual(resizing._frame_pixels(win, 1.25), (1375, 808))

    def test_layout_mismatch_never_triggers_speculative_read(self):
        from studio.ui import resizing

        win = SimpleNamespace(width=lambda: 1100, height=lambda: 646, winId=lambda: 21,
                              devicePixelRatioF=lambda: 1.5)
        page = SimpleNamespace(api=SimpleNamespace(vs_webview_controls=lambda *_: self.fail("unexpected read")),
                               handle=16)
        for size in ((1648, 969), (1650, 972), (0, 0)):
            with self.subTest(size=size), patch.object(resizing, "_client_rect", self.client(*size)):
                self.assertIsNone(resizing._control_frame(win, page, fallback=False))

    def test_physical_change_invalidates_hover_even_when_qt_size_is_unchanged(self):
        from PyQt5.QtCore import QSize
        from PyQt5.QtGui import QImage
        from studio.ui import resizing

        win = SimpleNamespace(width=lambda: 240, height=lambda: 120, winId=lambda: 21,
                              size=lambda: QSize(240, 120), devicePixelRatioF=lambda: 2.0,
                              assistant_slot=SimpleNamespace(isVisible=lambda: False))
        page = object()
        frame = QImage(480, 240, QImage.Format_RGB32)
        drag = SimpleNamespace(win=win, forget_hover=lambda: None)
        for actual, expected in [((480, 240), True), ((479, 240), False)]:
            drag.hover = (page, frame, win.size(), 2.0, resizing.time.monotonic())
            with patch.object(resizing, "_client_rect", self.client(*actual)):
                self.assertEqual(resizing.LiveResize.take_hover(drag, page) is frame, expected)


class BackgroundChecks(TempCase):
    def test_refuse_default_or_unrelated_desktop(self):
        from tools import verify_background as qa

        name = "StudioQA_" + "d" * 32
        kernel = SimpleNamespace(GetCurrentThreadId=lambda: 12)
        user = SimpleNamespace(GetThreadDesktop=lambda tid: tid)
        with patch.object(qa, "_label", return_value="Default"):
            for requested in ("Default", "StudioQA_", name):
                with self.assertRaises(RuntimeError):
                    qa._verify(user, kernel, requested)
        with patch.object(qa, "_label", return_value=name):
            qa._verify(user, kernel, name)
            with self.assertRaises(RuntimeError):
                qa._verify(user, kernel, "StudioQA_" + "e" * 32)


class RuntimeInventory(TempCase):
    def stage(self):
        exe = self.write("dist/VerilogStudio/VerilogStudio.exe", "test")
        part = self.write("dist/VerilogStudio/_internal/engine/unit.dll", "unit")
        toc = [("VerilogStudio.exe", "", "EXECUTABLE"), ("engine/unit.dll", "", "BINARY")]
        runtime_manifest.record_build(exe.parent, toc)
        return exe, part

    def test_runtime_changes_are_detected_without_exe_changes(self):
        exe, part = self.stage()
        self.assertEqual(len(runtime_manifest.runtime_id(exe)), 64)
        part.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            runtime_manifest.runtime_id(exe)

    def test_unplanned_file_rejected_before_open(self):
        exe, part = self.stage()
        (part.parent / "extra.dll").touch()
        with patch.object(runtime_manifest, "_hash") as read:
            with self.assertRaises(ValueError):
                runtime_manifest.runtime_id(exe)
            with self.assertRaises(ValueError):
                runtime_manifest.record_build(exe.parent, [("engine/unit.dll", "", "BINARY")])
            read.assert_not_called()

    def test_missing_component_rejected(self):
        exe, part = self.stage()
        self.assertEqual(runtime_manifest.runtime_id(Path(self.root / "portable.exe")), "")
        part.rename(part.with_name("other.dll"))
        with self.assertRaises(ValueError):
            runtime_manifest.runtime_id(exe)

class TranscriptPaths(TempCase):
    def snapshot(self):
        from studio.runner import Snapshot

        project = SimpleNamespace(includes=[], rel=lambda p: p.name, path=Path)
        snap = Snapshot(project, self.root)
        snap.names["vs01.sv"] = self.root / "流水线.sv"
        return snap

    def test_plain_binary_vectors_do_not_invoke_path_matching(self):
        snap = self.snapshot()
        vector = "data " + "10xz" * 32000
        with patch("studio.runner._SOURCE_PATH") as pattern:
            self.assertIs(snap.display(vector), vector)
            pattern.sub.assert_not_called()
        self.assertIsNone(snap.parse_issue(vector, "Icarus"))

    def test_long_vectors_and_real_source_references_on_same_line(self):
        snap = self.snapshot()
        data = "0" * 65536 + "src/vsignal"
        self.assertEqual(snap.display(data + " [run/src/vs01.sv:7]"), data + " [流水线.sv:7]")
        self.assertEqual(snap.display(data + "src/vs01.sv"), data + "流水线.sv")
        self.assertEqual(snap.display(data + " /src/vs99.sv"), data + " /src/vs99.sv")

    def test_both_simulator_locations_are_mapped_after_fast_path(self):
        snap = self.snapshot()
        for backend, raw in [
            ("Icarus", "src/vs01.sv:77: trouble"),
            ("XSim", r"ERROR: message [work\src\vs01.sv:77:4]"),
        ]:
            finding = snap.parse_issue(raw, backend)
            self.assertEqual((finding.path, finding.line), (snap.names["vs01.sv"], 77))
            self.assertEqual(finding.source, backend)
        self.assertIsNone(snap.parse_issue("src/vs01.sv:3: $finish called", "Icarus"))
        self.assertIsNotNone(snap.parse_issue("FATAL: terminated", "XSim"))

    def test_path_substitutions_preserve_previous_format(self):
        import re
        from itertools import product

        snap = self.snapshot()
        pattern = re.compile(r'(?:[^\s\["]*[/\\])?src[/\\](vs\d+\.\w+)')
        for parts in product(
            ["", '"', "ERROR: [", "  (", "前缀 ", "foo/", "v = ", "a\tb:"],
            ["src/vs01.sv", "src/vs00.v", r"work\src\vs01.sv", "absrc/vs01.sv", "src/vs_bad"],
            ["", " ", "/", "\\", ";", "\t", '[', '"', "]["],
            ["", "src/vs01.sv", "dump/src/vs01.sv:1: problem", "work/src/vs02.sv"],
        ):
            raw = "".join(parts)
            expected = pattern.sub(lambda m: "流水线.sv" if m[1] in snap.names else m[0], raw)
            self.assertEqual(snap.display(raw), expected, raw)


class ConsolePressure(GuiCase):
    def test_dense_transcript_yields_only_while_previewing(self):
        signal = Event()
        entries = []
        relay = LogRelay(entries.append, signal)
        with patch("studio.ui.panels.time.sleep") as pause:
            for i in range(128):
                relay.write(i)
            pause.assert_not_called()
            signal.set()
            for i in range(128, 256):
                relay.write(i)
            pause.assert_called_once_with(0.0005)
            signal.clear()
            for i in range(256, 512):
                relay.write(i)
            self.assertEqual(pause.call_count, 1)
        self.assertEqual(entries, [("lines", relay)])
        self.assertEqual(list(relay.take()), list(range(512)))

    def test_console_can_drain_while_simulation_worker_yields(self):
        signal = Event()
        signal.set()
        relay = LogRelay(lambda _: None, signal)
        with patch("studio.ui.panels.time.sleep", side_effect=lambda _: self.assertFalse(relay.lock.locked())):
            for i in range(128):
                relay.write(i)
        self.assertEqual(len(relay.take()), 128)

    def test_one_notification_per_burst_and_bounded_visible_history(self):
        events = []
        relay = LogRelay(events.append)
        for i in range(5000):
            relay.write(str(i))
        self.assertEqual(events, [("lines", relay)])
        first = relay.take()
        self.assertEqual(list(first), list(map(str, range(5000))))
        for i in range(7500):
            relay.write(i)
        self.assertEqual(len(events), 2)
        tail = relay.take()
        self.assertEqual(len(tail), CONSOLE_LINES)
        self.assertEqual((tail[0], tail[-1]), (7500 - CONSOLE_LINES, 7499))
        self.assertEqual(first[-1], "4999")

    def test_future_notifications_and_cross_thread_order(self):
        from queue import Queue
        from threading import Thread

        out = Queue()
        relay = LogRelay(out.put)
        def produce():
            for i in range(4200):
                relay.write(i)
            out.put(None)

        producer = Thread(target=produce)
        producer.start()
        received = []
        while True:
            batch = out.get(timeout=8)
            if batch is None:
                break
            received.extend(batch[1].take())
        producer.join(3)
        self.assertFalse(producer.is_alive())
        self.assertEqual(received, list(range(4200)))

    def test_transcript_preserves_messages_and_colors_after_drag(self):
        box = self.view(Console())
        box.live_resize = SimpleNamespace(controls=object())
        all_lines = ["begin", "ERROR first", "WARNING second", "TEST_PASS end", "调试 🌊"] + [
            "sample " + str(i) for i in range(2300)
        ]
        box.extend(all_lines)
        QTest.qWait(100)
        self.assertEqual(box.toPlainText(), "")
        self.assertEqual(box.contents(), "\n".join(all_lines))
        box.live_resize.controls = None
        until(lambda: not box.buffer, 12)
        self.assertEqual(box.toPlainText(), "\n".join(all_lines))
        self.assertFalse(box.timer.isActive())
        for n, color in ((1, RED), (2, GOLD), (3, MINT)):
            part = box.document().findBlockByNumber(n).begin().fragment()
            self.assertEqual(part.charFormat().foreground().color().name().lower(), color.lower())
        box.log("cleared")
        box.clear()
        self.assertFalse(box.timer.isActive())
        self.assertEqual(box.contents(), "")

    def test_tail_matches_full_decode_with_partial_utf8_or_crlf(self):
        for suffix in ("", "尾", "一二", "xyz", "🌊", "\r\n"):
            data = ("校验 🌊🚦ABC\r\n" * 400 + "结果\r\nTEST_PASS" + suffix).encode("utf8")
            path = self.root / "synthetic.txt"
            path.write_bytes(data)
            complete = read_source(path)
            for size in (1, 7, 120, 1041, 10000):
                self.assertEqual(log_tail(path, size), complete[-size:])
        self.assertEqual(log_tail(path, 0), "")
