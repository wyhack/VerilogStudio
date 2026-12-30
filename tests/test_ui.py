"""Exercise the actual Qt widgets against local files and a loopback HTTP server."""

from __future__ import annotations

import os
from pathlib import Path
import time
from unittest.mock import patch

from studio import ROOT
from studio.storage import Document, read_source
from studio.project import Project
from studio.hdl import Index, Issue
from tests.base import TempCase
from tests.mock_api import server

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt5.QtCore import Qt, QTimer, QPoint
from PyQt5.QtWidgets import QApplication, QLineEdit
from PyQt5.QtGui import QFontDatabase, QTextCursor
from PyQt5.QtTest import QTest
from studio.ui.theme import initialize
from studio.ui.workbench import Studio
from studio.ui.files import example_directory
from studio.ui.assistant import AiSettings, ReviewPatch, QuickPreview
from studio.ui.editor import Editor, FindBar
from studio.ui.sidebar import Explorer


def until(check, limit=10):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        QApplication.processEvents()
        if check():
            return
        QTest.qWait(20)
    raise AssertionError("UI did not reach expected state")


class GuiCase(TempCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if os.name == "nt" and not QFontDatabase().families():
            for family in ("CascadiaMono.ttf", "consola.ttf", "msyh.ttc", "msyhbd.ttc"):
                QFontDatabase.addApplicationFont(str(Path(os.environ["SystemRoot"]) / "Fonts" / family))
        initialize(cls.app)
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        super().setUp()
        profile = patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "profile")})
        profile.start()
        self.addCleanup(profile.stop)
        self.windows = []

    def view(self, widget, width=1100, height=780):
        self.windows.append(widget)
        widget.resize(width, height)
        widget.show()
        QTest.qWait(50)
        return widget

    def window(self):
        w = self.view(Studio(example_directory()), 1480, 920)
        until(lambda: w.project and w.results.wave.canvas.trace)
        return w

    def tearDown(self):
        for win in reversed(self.windows):
            if isinstance(win, Studio):
                for e in win.all_editors():
                    e.document().setModified(False)
            win.close()
            win.deleteLater()
        QTest.qWait(75)


class EditorTests(GuiCase):
    def test_folding_and_comment(self):
        e = self.view(Editor(Document.load(ROOT / "examples/pulse_counter/rtl/pulse_counter.v")))
        self.assertIn(2, e.ranges)
        e.toggle_fold(2)
        self.assertFalse(e.document().findBlockByNumber(5).isVisible())
        e.goto(6)
        self.assertTrue(e.document().findBlockByNumber(5).isVisible())
        self.assertFalse(e.document().isModified())
        e.change_lines("comment")
        self.assertIn("// input", e.toPlainText())
        e.undo()
        self.assertEqual(e.toPlainText(), e.source.text)

    def test_chinese_selection_and_replace(self):
        e = self.view(Editor(Document.load(self.write("example.sv", "// 注释 🔧\nwire a;\nwire a;\n"))))
        f = self.view(FindBar(lambda: e), 820, 95)
        f.present(True)
        f.query.setText("wire a")
        f.step(1)
        self.assertEqual(e.textCursor().blockNumber() + 1, 2)
        self.assertEqual(e.context()[1], "wire a")
        f.repl.setText("wire data")
        f.replace_all()
        self.assertEqual(e.toPlainText().count("wire data"), 2)
        e.undo()
        self.assertEqual(e.toPlainText(), e.source.text)

    def test_completion_and_undo(self):
        e = self.view(Editor(Document.load(self.write("t.v", "alw"))))
        e.goto(1, 4)
        e.insert_completion("always")
        self.assertTrue(e.toPlainText().startswith("always @(posedge clk"))
        e.undo()
        self.assertEqual(e.toPlainText(), "alw")

    def test_search_in_memory(self):
        p = self.write("rtl/a.sv", "module sample;\nendmodule\n")
        project = Project.open(self.root)
        ex = self.view(Explorer(), 300, 720)
        ex.set_project(project, Index(project).scan())
        ex.saved_text = lambda: {p: "// 内存改动\n"}
        ex.query.setText("内存")
        ex.search()
        until(lambda: ex.results.topLevelItemCount() > 0)
        self.assertIn("1 处", ex.count.text())
        self.assertNotIn("内存", read_source(p))


class InteractionTests(GuiCase):
    def test_custom_thinking_styles_follow_api(self):
        ai = self.window().ai
        s = self.view(AiSettings(ai, ai.profiles), 740, 620)
        s.service.setCurrentIndex(s.service.findData("custom"))
        s.model.setCurrentText("my-test-model")
        s.style.setCurrentIndex(s.style.findData("bool"))
        self.assertGreater(s.level.findData("enabled"), 0)
        s.protocol.setCurrentIndex(s.protocol.findData("messages"))
        self.assertEqual(s.style.currentData(), "auto")
        self.assertFalse(s.style.model().item(s.style.findData("bool")).isEnabled())
        self.assertFalse(s.level.isEnabled())
        s.style.setCurrentIndex(s.style.findData("effort"))
        self.assertIn("output_config.effort", s.hint.text())
        s.protocol.setCurrentIndex(s.protocol.findData("responses"))
        self.assertIn("reasoning.effort", s.hint.text())
        s.protocol.setCurrentIndex(s.protocol.findData("chat"))
        self.assertIn("reasoning_effort", s.hint.text())
        self.assertTrue(s.style.model().item(s.style.findData("switch")).isEnabled())

    def test_audit_paths_and_library_preview(self):
        from tests.test_audit import make_export
        from studio.ui.audit import AuditDialog
        from studio.ui.dialogs import Settings

        w = self.window()
        xpr, tb, model, manifest = make_export(self)
        before = {f: f.read_bytes() for f in (xpr, tb, model, manifest)}
        w.open_project(xpr)
        until(lambda: w.loading is None)
        dlg = self.view(AuditDialog(w, w.project, "tb_check", w.saved_text()), 1080, 700)
        until(lambda: dlg.job is None)
        self.assertEqual(dlg.paths.rowCount(), 5)
        self.assertEqual(dlg.tabs.currentIndex(), 1)
        self.assertIn("路径失效 2", dlg.heading.text())
        dlg.filter.setText("old directory")
        self.assertEqual(dlg.paths.rowCount(), 1)
        self.assertIn("同名线索", dlg.detail.toPlainText())
        self.assertFalse(dlg.jump.isEnabled())
        dlg.filter.clear()
        dlg.pending.setChecked(True)
        self.assertEqual(dlg.paths.rowCount(), 3)
        self.assertEqual(dlg.modules.rowCount(), 1)
        file = self.root / "review.html"
        with patch("studio.ui.audit.QFileDialog.getSaveFileName", return_value=(str(file), "")):
            dlg.save()
        self.assertIn("tb_check_vhdl.prj", read_source(file))
        self.assertTrue(dlg.libs.isEnabled())
        QTest.mouseClick(dlg.libs, Qt.LeftButton)
        self.assertEqual(dlg.intent, "libraries")
        fields = []

        def dismiss(settings):
            fields.extend(settings.lines(settings.libs))
            return 0

        with patch.object(Settings, "exec_", dismiss):
            w.settings(4, suggested=dlg.report.libraries)
        self.assertEqual(fields, ["fifo_v1", "filter_v2"])
        self.assertFalse(w.project.options.xsim_libraries)
        self.assertFalse(w.project.config.exists())
        for f, body in before.items():
            self.assertEqual(f.read_bytes(), body)

    def test_netlist_bind_and_data_alias(self):
        from studio.ui.dependencies import DependencyDialog
        from studio.ui.dialogs import Settings
        from tests.test_dependencies import make_xpr, RTL
        from tests.netlist_case import GLOBAL

        w = self.window()
        xpr, tb, wrapper = make_xpr(self)
        old = xpr.read_bytes()
        wrapper.write_text("module unrelated;\nendmodule\n", encoding="utf8")
        path = wrapper.with_name("sample_ip_sim_netlist.v")
        path.write_text(RTL + "\n" + GLOBAL, encoding="utf8")
        data = self.write("subfolder/sample.mif", "123\n")
        w.open_project(xpr)
        until(lambda: w.loading is None)
        dialog = self.view(DependencyDialog(w, w.project, "tb_check", w.saved_text()), 1024, 620)
        until(lambda: dialog.job is None)
        self.assertEqual(dialog.table.data_at().state, "netlist")
        self.assertIn("XSim", dialog.attach.text())
        self.assertTrue(dialog.attach.isEnabled())
        QTest.mouseClick(dialog.attach, Qt.LeftButton)
        w.attach_dependency(dialog.target)
        self.assertEqual(w.side.backend.currentText(), "XSim")
        self.assertTrue(Project.open(xpr).options.xsim_glbl)
        self.assertIn(path, w.project.sources)
        settings = self.view(Settings(w, w.project, w.index, 3), 908, 660)
        with patch("studio.ui.dialogs.QFileDialog.getOpenFileNames", return_value=([str(data)], "")):
            settings.add_resources(True)
        self.assertEqual(settings.resources.toPlainText().strip(), "subfolder/sample.mif => sample.mif")
        settings.apply()
        self.assertEqual(settings.options.resources, ["subfolder/sample.mif => sample.mif"])
        self.assertEqual(old, xpr.read_bytes())

    def test_dependency_preview_attach_and_simulate(self):
        from studio.ui.dependencies import DependencyDialog
        from tests.test_dependencies import make_xpr

        w = self.window()
        xpr, tb, model = make_xpr(self)
        before = xpr.read_bytes()
        w.open_project(xpr)
        until(lambda: w.loading is None)
        self.assertEqual(w.project.xpr, xpr)
        d = self.view(DependencyDialog(w, w.project, "tb_check", w.saved_text()), 1010, 620)
        until(lambda: d.job is None)
        self.assertTrue(d.attach.isEnabled())
        d.pending.setChecked(True)
        self.assertEqual(d.table.rowCount(), 1)
        self.assertIn("u_sample_ip", d.sites.currentText())
        csvfile = self.root / "deps.csv"
        with patch("studio.ui.dependencies.QFileDialog.getSaveFileName", return_value=(str(csvfile), "")):
            d.save_csv()
        self.assertIn("sample_ip", read_source(csvfile))
        QTest.mouseClick(d.attach, Qt.LeftButton)
        self.assertEqual(d.intent, "add")
        w.attach_dependency(d.target)
        self.assertEqual(w.current().path, model)
        self.assertIn(model, Project.open(xpr).sources)
        self.assertEqual(before, xpr.read_bytes())
        w.launch()
        until(lambda: w.running is None)
        self.assertEqual(w.results.last.status, "passed")

    def test_xsim_add_model_and_settings(self):
        from studio.ui.dependencies import DependencyDialog
        from studio.ui.dialogs import Settings
        from tests.test_dependencies import make_xpr

        w = self.window()
        xpr, _, model = make_xpr(self)
        before = xpr.read_bytes()
        model.write_text("module another;\nendmodule\n", encoding="utf-8")
        path = model.with_suffix(".vhdl")
        path.write_text("entity sample_ip is\nend sample_ip;\n", encoding="utf-8")
        w.open_project(xpr)
        until(lambda: w.loading is None)
        d = self.view(DependencyDialog(w, w.project, "tb_check", w.saved_text()), 1010, 620)
        until(lambda: d.job is None)
        self.assertIn("XSim", d.attach.text())
        QTest.mouseClick(d.attach, Qt.LeftButton)
        w.attach_dependency(d.target)
        self.assertEqual(w.side.backend.currentText(), "XSim")
        self.assertEqual(Project.open(xpr).options.vhdl, [w.project.rel(path)])
        self.assertTrue(w.current().highlighter.vhdl)
        e = w.current()
        e.goto(1)
        e.change_lines("comment")
        self.assertTrue(e.toPlainText().startswith("--"))
        e.undo()
        e.selectAll()
        e.insert_completion("if")
        self.assertEqual(e.toPlainText(), "if")
        e.undo()
        w.change_config("tb_check", "Icarus")
        self.assertEqual(w.project.options.backend, "XSim")
        settings = self.view(Settings(w, w.project, w.index, 4), 720, 580)
        self.assertEqual(settings.tabs.tabText(settings.tabs.currentIndex()), "XSim 模型")
        settings.libs.setPlainText("xil_defaultlib\nxil_defaultlib")
        settings.mode2008.setChecked(True)
        settings.glbl.setChecked(True)
        settings.apply()
        self.assertTrue(settings.result())
        self.assertEqual(settings.options.xsim_libraries, ["xil_defaultlib"])
        self.assertTrue(settings.options.xsim_glbl and settings.options.vhdl_2008)
        self.assertEqual(before, xpr.read_bytes())

    def test_quick_completion_is_explicit_and_scoped(self):
        w = self.window()
        ai = w.ai
        e = w.current()
        with server() as (url, seen):
            ai.profiles.active = "custom"
            p = ai.profiles.current()
            p.url = url + "/v1"
            p.model = "kimi-k3.1-pro"
            p.level = "high"
            p.key = "vs-test-key"
            ai.refresh()
            ai.question.setPlainText("private question")
            ai.include_log.setChecked(True)
            ai.include_dut.setChecked(True)
            e.insertPlainText("// not transmitted " + "-" * 3000 + "\n")
            until(lambda: not ai.job)
            self.assertEqual(seen, [])
            with patch.object(QuickPreview, "exec_", return_value=0):
                ai.quick_complete(w.project)
            self.assertFalse(seen)
            self.assertIsNone(ai.quick_scope)
            e.setFocus()
            captured = []

            def allow():
                window = QApplication.activeModalWidget()
                if isinstance(window, QuickPreview):
                    captured.append(window.preview.toPlainText())
                    window.skip.setChecked(True)
                    window.accept()

            QTimer.singleShot(75, allow)
            QTest.keyClick(e, Qt.Key_Space, Qt.ControlModifier | Qt.AltModifier)
            until(lambda: not ai.job)
            self.assertEqual(len(captured), 1)
            self.assertEqual(len(seen), 1)
            prompt = seen[0][2]["messages"][1]["content"]
            self.assertEqual(seen[0][2]["reasoning_effort"], "high")
            self.assertEqual(prompt, captured[0])
            for token in (
                "private question",
                "not transmitted",
                "最近一次仿真输出",
                "附加的参考模块",
                str(w.project.root),
            ):
                self.assertNotIn(token, prompt)
            self.assertEqual(len(prompt.split("上下文\n")[-1].split("<CURSOR>")[0]), 2600)
            self.assertTrue(w.quick_badge.isVisible())
            self.assertTrue(e.accept_suggestion)
            QTest.keyClick(e, Qt.Key_Escape)
            self.assertFalse(e.accept_suggestion)
            with patch.object(QuickPreview, "exec_", side_effect=AssertionError("preview repeated")):
                ai.quick_complete(w.project)
                until(lambda: not ai.job)
            self.assertEqual(len(seen), 2)
            QTest.keyClick(e, Qt.Key_Tab)
            self.assertIn("assign dout = din;", e.toPlainText())
            e.undo()
            ai.model.setCurrentText("new-model")
            self.assertFalse(w.quick_badge.isVisible())
            with patch.object(QuickPreview, "exec_", return_value=0):
                ai.quick_complete(w.project)
            self.assertEqual(len(seen), 2)
            self.assertNotIn("vs-test-key", read_source(ai.profiles.path))

    def test_quick_cancel_and_stale(self):
        w = self.window()
        ai = w.ai
        e = w.current()
        with server() as (url, seen):
            ai.profiles.active = "custom"
            p = ai.profiles.current()
            p.url = url + "/slow"
            p.model = "test-model"
            ai.refresh()
            with patch.object(QuickPreview, "exec_", return_value=1):
                ai.quick_complete(w.project)
                until(lambda: bool(seen))
                QTest.keyClick(e, Qt.Key_Escape)
                self.assertIsNone(ai.job)
                ai.quick_complete(w.project)
                e.goto(7, 1)
                until(lambda: not ai.job)
            self.assertIsNone(e.accept_suggestion)
            self.assertFalse(ai.apply_btn.isEnabled())
            self.assertIn("失效", ai.message.text())

    def test_preview_proposal_and_modify(self):
        w = self.window()
        e = w.current()
        original = e.toPlainText()
        cursor = e.document().find("count <= 3'd0;")
        self.assertTrue(cursor.hasSelection())
        e.setTextCursor(cursor)
        w.ai_action("fix")
        draft = w.ai.draft
        dlg = self.view(
            ReviewPatch(
                w,
                draft.selected,
                "count <= undeclared_value;",
                draft.name,
                proposal=w.proposal_context(draft),
            ),
            890,
            640,
        )
        panel = dlg.checks
        QTest.mouseClick(panel.action, Qt.LeftButton)
        until(lambda: not panel.job)
        self.assertGreater(panel.outcome.after.errors, 0)
        self.assertTrue(panel.detail.isVisible())
        self.assertIn("undeclared_value", panel.detail.toPlainText())
        dlg.code.setPlainText("count <= 3'd0;")
        self.assertIsNone(panel.outcome)
        self.assertFalse(panel.detail.isVisible())
        panel.run()
        until(lambda: not panel.job)
        self.assertEqual(panel.outcome.after.errors, 0)
        self.assertEqual(e.toPlainText(), original)
        self.assertFalse(e.document().isModified())
        panel.run()
        dlg.reject()
        self.assertIsNone(panel.job)

    def test_preview_list_export_and_reload(self):
        from studio.ui.dialogs import ListPreview

        w = self.window()
        old = w.project.location
        target = self.root / "工程 清单.f"
        with patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            w.export_list()
        self.assertTrue(target.is_file())
        with patch.object(ListPreview, "exec_", return_value=False):
            w.open_project(target, preview_list=True)
            until(lambda: w.loading is None)
            self.assertEqual(w.project.location, old)
        with patch.object(ListPreview, "exec_", return_value=True):
            w.open_project(target, preview_list=True)
            until(lambda: w.loading is None)
            self.assertEqual(w.project.location, target)
            self.assertEqual(w.side.top.currentText(), "tb_pulse_counter")
        editor = w.open_file(target)
        editor.setPlainText(editor.toPlainText().replace("-s tb_pulse_counter", "-s tb_hold"))
        editor.document().setModified(True)
        w.semantic_check()
        self.assertIsNone(w.running)
        self.assertIn("清单", w.state_text.text())
        w.launch()
        until(lambda: w.loading is None and w.running is None)
        self.assertEqual(w.results.last.top, "tb_hold")
        self.assertEqual(w.results.last.status, "passed")

    def test_compact_wave_toolbar(self):
        from studio.ui.wave import WaveView
        from studio.vcd import load_vcd

        panel = self.view(WaveView(), 1010, 350)
        c = panel.canvas
        c.set_trace(load_vcd(ROOT / "assets/reference.vcd"))
        for width in (420, 460, 575, 596, 633, 780, 960, 1100):
            panel.resize(width, 350)
            for b in (None, 65123):
                c.b = b
                c.show_time(123456)
                QTest.qWait(20)
                self.assertEqual(panel.width(), width)
                bar = panel.selector.parentWidget()
                cols = sorted(
                    (w for w in bar.children() if hasattr(w, "isVisible") and w.isVisible() and w.width()),
                    key=lambda w: w.x(),
                )
                self.assertTrue(
                    all(a.geometry().right() < b.geometry().left() for a, b in zip(cols, cols[1:])), width
                )
                self.assertLess(cols[-1].geometry().right(), width)

    def test_wave_layout_roundtrip_and_rerun(self):
        from studio.layout import capture

        w = self.window()
        panel = w.results.wave
        c = panel.canvas
        c.reorder(0, 1)
        c.active = 3
        c.set_radix(2, c.signals[3].path)
        c.show_time(123456)
        c.b = 50123
        c.zoom(0.5)
        c.rh = 42
        config = capture(c)
        path = self.root / "count.wave.json"
        with patch("studio.ui.wave.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            panel.save_view()
        self.assertTrue(path.is_file())
        panel.defaults()
        self.assertNotEqual(capture(c), config)
        with patch("studio.ui.wave.QFileDialog.getOpenFileName", return_value=(str(path), "")):
            panel.open_view()
        self.assertEqual(capture(c), config)
        w.launch()
        until(lambda: not w.running and c.trace and not panel.job)
        self.assertEqual(capture(c), config)
        self.assertIn("跳过 1", panel.apply_view({**config, "signals": config["signals"] + [["gone", None]]}))
        self.assertRaises(ValueError, panel.apply_view, {**config, "signals": [["missing", 2]]})
        self.assertRaises(ValueError, panel.apply_view, {**config, "row_height": "invalid"})
        self.assertEqual(capture(c), config)
        c.trace.ticks_fs = 10000
        c.trace.end = 20000
        self.assertIn("调整游标", panel.apply_view(config))
        self.assertEqual((c.a, c.b, c.span), (12345, 5012, 10000))

    def test_handshake_choices_jump_and_export(self):
        from studio.ui.stream import HandshakeDialog
        from studio.vcd import Signal, Track, Trace

        w = self.window()
        c = w.results.wave.canvas
        t = Trace(self.root / "sample.vcd", end=4000, ticks_fs=1000)
        for name, width, changes in [
            ("clk", 1, [(5 * i, str(i % 2)) for i in range(9)]),
            ("rst_n", 1, [(0, "1")]),
            ("valid", 1, [(0, "1")]),
            ("ready", 1, [(0, "0"), (20, "1")]),
            ("data", 4, [(0, "11"), (10, "10")]),
            ("last", 1, [(0, "0")]),
        ]:
            signal = Signal("tb." + name, name, width, Track())
            for tick, value in changes:
                signal.track.push(tick, value)
            t.signals.append(signal)
        c.set_trace(t)
        c.a = 15
        c.b = 15
        d = self.view(HandshakeDialog(w, c, self.root), 935, 626)
        until(lambda: d.job is None)
        self.assertEqual(d.results.first_error.tick, 15)
        self.assertEqual(d.table.rowCount(), 4)
        d.bound.setChecked(True)
        self.assertIsNone(d.results)
        self.assertFalse(d.export_button.isEnabled())
        QTest.mouseClick(d.run_button, Qt.LeftButton)
        until(lambda: d.job is None)
        self.assertEqual(d.table.rowCount(), 1)
        dest = self.root / "沿前 采样.csv"
        with patch("studio.ui.stream.QFileDialog.getSaveFileName", return_value=(str(dest), "")):
            QTest.mouseClick(d.export_button, Qt.LeftButton)
            until(lambda: d.job is None)
        self.assertIn("15000,14000", dest.read_text(encoding="utf-8-sig"))
        self.assertTrue(d.first.isEnabled())
        d.pin.setChecked(True)
        QTest.mouseClick(d.first, Qt.LeftButton)
        self.assertEqual([s.name for s in c.signals[:4]], ["clk", "rst_n", "valid", "ready"])
        self.assertEqual((c.a, c.b, c.span, c.signals[c.active].name), (14, 4, 80, "data"))
        tapped = []

        def close_modal():
            widget = QApplication.activeModalWidget()
            if isinstance(widget, HandshakeDialog):
                tapped.append(widget.windowTitle())
                widget.reject()

        QTimer.singleShot(100, close_modal)
        w.show_handshake()
        self.assertEqual(len(tapped), 1)
        self.assertEqual(w.results.tabs.currentIndex(), 0)

    def test_measure_and_navigate(self):
        from studio.ui.measurement import WaveMeasurements

        w = self.window()
        c = w.results.wave.canvas
        d = self.view(WaveMeasurements(w, c), 870, 600)
        until(lambda: d.job is None)
        self.assertIn("100 MHz", d.timing.text())
        self.assertEqual(d.table.rowCount(), 40)
        d.step(1)
        self.assertEqual(c.a, 125000)
        d.which.setCurrentIndex(3)
        d.condition.setCurrentIndex(d.condition.findData("equal"))
        d.text.setText("3'd7")
        QTest.keyClick(d.text, Qt.Key_Return)
        until(lambda: d.job is None)
        self.assertEqual(d.table.rowCount(), 1)
        d.goto(0, 0)
        self.assertEqual(c.a, 105000)
        self.assertEqual(c.signals[c.active].name, "count")

    def test_wave_to_ai_csv_and_source(self):
        w = self.window()
        w.current().goto(10, 24)
        w.trace_symbol()
        wave = w.results.wave
        c = wave.canvas
        self.assertEqual(c.signals[c.active].path, "tb_pulse_counter.u_pulse_counter.count")
        c.b = 65000
        c.show_time(120000)
        wave.analyzeRange.emit()
        self.assertIsNone(w.ai.job)
        text = w.ai.request.toPlainText()
        self.assertIn("115000000,115", text)
        self.assertNotIn("module pulse_counter(", text)
        self.assertFalse(w.ai.include_dut.isChecked())
        self.assertFalse(w.ai.include_log.isChecked())
        out = self.root / "window.csv"
        with patch("studio.ui.wave.QFileDialog.getSaveFileName", return_value=(str(out), "")):
            wave.export_csv()
            until(lambda: wave.export_job is None)
        self.assertEqual(len(read_source(out).splitlines()), 13)
        self.assertIn("u_pulse_counter.count", read_source(out))

    def test_ai_bench_preview_new_file_and_real_simulation(self):
        from studio.ui.dialogs import Preview

        w = self.window()
        design = w.current().path
        before = design.read_bytes()
        target = w.project.root / "sim/tb_pulse_counter_ai.sv"
        ai = w.ai
        ai.profiles.active = "custom"
        with server() as (url, seen):
            p = ai.profiles.current()
            p.url = url + "/bench"
            p.model = "custom-model"
            p.stream = False
            ai.refresh()
            w.ai_action("bench")
            self.assertFalse(seen)
            self.assertIn("tb_pulse_counter_ai", ai.request.toPlainText())
            ai.send()
            until(lambda: not ai.job)
            self.assertTrue(ai.apply_btn.isEnabled())
            with patch.object(Preview, "exec_", return_value=0):
                ai.review()
            self.assertFalse(target.exists())
            with (
                patch.object(Preview, "exec_", return_value=1),
                patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(target), "")),
            ):
                ai.review()
            self.assertTrue(target.exists())
            self.assertEqual(w.current().path, target)
            self.assertEqual(w.side.top.currentText(), "tb_pulse_counter_ai")
            self.assertEqual(design.read_bytes(), before)
            self.assertIsNone(w.running)
            self.assertFalse(w.results.historical)
            w.launch()
            until(lambda: not w.running, 15)
            self.assertEqual(w.results.last.status, "passed")
            self.assertIn("TEST_PASS 8 checks", read_source(w.results.last.log))

    def test_semantic_check_from_unsaved_editor(self):
        w = self.window()
        w.definition("tb_pulse_counter")
        e = w.current()
        source = e.toPlainText()
        e.setPlainText(source.replace(".count  ", ".wrong  "))
        e.document().setModified(True)
        w.semantic_check()
        until(lambda: w.running is None)
        self.assertEqual(w.results.tabs.currentIndex(), 2)
        bad = w.results.problems.data_at(0)
        self.assertEqual((bad.source, bad.line, bad.column), ("语义检查", 21, 10))
        self.assertEqual(read_source(e.path), source)
        self.assertTrue(e.document().isModified())
        self.assertEqual(w.results.history.rowCount(), 0)

    def test_reference_navigation(self):
        w = self.window()
        w.definition("tb_pulse_counter")
        ed = w.current()
        ed.goto(21, 11)
        w.definition()
        self.assertEqual(
            (w.current().path.name, w.current().textCursor().blockNumber() + 1), ("pulse_counter.v", 10)
        )
        w.back()
        ed.goto(21, 19)
        w.definition()
        self.assertEqual(
            (w.current().path.name, w.current().textCursor().blockNumber() + 1), ("tb_pulse_counter.v", 12)
        )
        ed.goto(21, 11)
        QTest.keyClick(ed, Qt.Key_F12, Qt.ShiftModifier)
        until(lambda: w.side.results.topLevelItemCount() == 3)
        self.assertIn("代码引用", w.side.count.text())
        child = w.side.results.topLevelItem(0).child(0)
        w.side.jump(child, 0)
        self.assertEqual(w.current().path.name, "pulse_counter.v")

    def test_format_preview_and_undo(self):
        from tests.test_formatting import RAW

        w = self.window()
        editor = w.current()
        editor.setPlainText(RAW)
        editor.goto(4)
        inspected = []

        def accept(dlg):
            inspected.append(dlg.code.isReadOnly())
            return 1

        with patch.object(ReviewPatch, "exec_", accept):
            w.format_current()
        self.assertEqual(inspected, [True])
        self.assertIn("    old_instance(\n", editor.toPlainText())
        self.assertIn("    ); // 末尾\n", editor.toPlainText())
        editor.undo()
        self.assertEqual(editor.toPlainText(), RAW)

    def test_issue_ai_local_preview(self):
        w = self.window()
        editor = w.current()
        editor.setPlainText("\n".join(f"// 语句 {x}。" for x in range(1, 101)))
        issue = Issue("错误", editor.path, 50, "语法错误定位测试", source="Icarus")
        w.results.set_problems([issue])
        w.results.reviewIssue.emit(w.results.problems.data_at(0))
        text = w.ai.request.toPlainText()
        self.assertIn("语法错误定位测试", text)
        self.assertIn("第 50 行", text)
        self.assertIn("// 语句 26。", text)
        self.assertIn("// 语句 74。", text)
        self.assertNotIn("// 语句 25。", text)
        self.assertNotIn("// 语句 75。", text)
        self.assertFalse(w.ai.include_log.isChecked())
        self.assertIsNone(w.ai.job)

    def test_exact_time_and_snap(self):
        w = self.window()
        wave = w.results.wave
        can = wave.canvas
        can.show_time(0)
        QTest.mouseClick(
            can.viewport(), Qt.LeftButton, Qt.ControlModifier, QPoint(round(can.px(66200)), can.header + 12)
        )
        self.assertEqual(can.a, 65000)
        QTest.mouseClick(
            can.viewport(), Qt.RightButton, Qt.ControlModifier, QPoint(round(can.px(119000)), can.header + 12)
        )
        self.assertEqual(can.b, 120000)

        def enter():
            d = QApplication.activeModalWidget()
            a, b = d.findChildren(QLineEdit)
            a.setText("65.5 ns")
            b.setText("0.12 us")
            QTest.keyClick(a, Qt.Key_Return)

        QTimer.singleShot(50, enter)
        wave.position_cursors()
        self.assertEqual((can.a, can.b), (65500, 120000))
        self.assertIn("54.5 ns", wave.delta.text())

    def test_jump_and_ai_layout(self):
        w = self.window()
        self.assertEqual(w.current().path.name, "pulse_counter.v")
        w.wave_jump("tb_pulse_counter.u_pulse_counter.count")
        self.assertEqual(w.current().textCursor().blockNumber() + 1, 10)
        w.definition("tb_pulse_counter")
        self.assertEqual(w.current().path.name, "tb_pulse_counter.v")
        w.back()
        self.assertEqual(w.current().path.name, "pulse_counter.v")
        w.resize(1100, 720)
        w.ai_action("debug")
        QTest.qWait(50)
        self.assertTrue(w.side.isHidden())
        self.assertTrue(w.ai.isVisible())
        w.toggle_ai(False)
        self.assertTrue(w.side.isVisible())

    def test_wave_interaction(self):
        w = self.window()
        can = w.results.wave.canvas
        can.show_time(120000)
        can.active = 4
        can.edge(1)
        self.assertEqual(can.a, 125000)
        can.edge(-1)
        self.assertEqual(can.a, 115000)
        can.zoom(0.5)
        self.assertEqual(can.span, 100000)
        can.fit()
        self.assertEqual(can.span, 200000)
        QTest.mouseClick(can.viewport(), Qt.RightButton, pos=QPoint(round(can.px(70000)), 60))
        self.assertIsNotNone(can.b)
        self.assertIn("Δ", w.results.wave.delta.text())
        w.results.wave.clear_b()
        self.assertIsNone(can.b)
        can.reorder(0, 1)
        self.assertEqual(can.signals[1].name, "clk")

    def test_ui_model_completion_and_stale_patch(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            settings = self.view(AiSettings(ai, ai.profiles), 740, 620)
            settings.service.setCurrentIndex(settings.service.findData("custom"))
            settings.url.setText(url + "/v1")
            settings.api_key.setText("unit-test-only")
            QTest.mouseClick(settings.refresh, Qt.LeftButton)
            until(lambda: not settings.working)
            self.assertEqual(settings.model.count(), 5)
            self.assertEqual(len(seen), 2)
            settings.model.setCurrentText("kimi-k3.1-pro")
            settings.level.setCurrentIndex(settings.level.findData("high"))
            QTest.mouseClick(settings.test_btn, Qt.LeftButton)
            until(lambda: not settings.working)
            self.assertIn("测试通过", settings.info.text())
            self.assertEqual(seen[-1][2]["messages"], [{"role": "user", "content": "请只回复 OK"}])
            self.assertEqual(seen[-1][2]["reasoning_effort"], "high")
            settings.apply()
            ai.refresh()
            self.assertNotIn("unit-test-only", read_source(ai.profiles.path))
            e = w.current()
            e.goto(14)
            original = e.toPlainText()
            ai.choose("complete")
            self.assertEqual(len(seen), 3)
            self.assertEqual(ai.model.completer().filterMode(), Qt.MatchContains)
            QTest.keyClick(ai.request, Qt.Key_Return, Qt.ControlModifier)
            until(lambda: ai.job is None)
            self.assertEqual(seen[-1][2]["reasoning_effort"], "high")
            self.assertEqual(e.toPlainText(), original)
            self.assertTrue(e.suggestion.isVisible())
            QTest.keyClick(e, Qt.Key_Escape)
            self.assertFalse(e.suggestion.isVisible())
            self.assertEqual(e.toPlainText(), original)
            ai.send()
            until(lambda: not ai.job)
            QTest.keyClick(e, Qt.Key_Tab)
            self.assertIn("assign dout = din;", e.toPlainText())
            e.undo()
            self.assertEqual(e.toPlainText(), original)
            e.goto(13)
            ai.choose("complete")
            ai.send()
            until(lambda: ai.job is None)
            e.insertPlainText("// changed")
            ai.review()
            self.assertIn("拒绝", ai.message.text())
            self.assertNotIn("assign dout", e.toPlainText())
            e.undo()
            ai.choose("debug")
            ai.send()
            until(lambda: ai.job is None)
            self.assertFalse(ai.apply_btn.isEnabled())
            self.assertEqual(e.toPlainText(), original)

    def test_edit_preview_guard(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            ai.profiles.active = "custom"
            ai.profiles.items["openai"].key = "other-provider-test-secret"
            p = ai.profiles.current()
            p.url = url + "/v1"
            p.model = "custom-model"
            ai.refresh()
            ai.choose("debug")
            ai.request.setPlainText("other-provider-test-secret")
            ai.send()
            self.assertIsNone(ai.job)
            self.assertIn("密钥", ai.message.text())
            ai.request.setPlainText("x" * 60001)
            ai.send()
            self.assertIsNone(ai.job)
            self.assertIn("60,000", ai.message.text())
            self.assertFalse(seen)

    def test_ui_review_and_abort(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            ai.profiles.active = "custom"
            p = ai.profiles.current()
            p.url = url + "/v1"
            p.model = "custom-model"
            ai.refresh()
            e = w.current()
            e.goto(2)
            cur = e.textCursor()
            cur.select(QTextCursor.LineUnderCursor)
            e.setTextCursor(cur)
            original = e.toPlainText()
            ai.choose("fix")
            ai.send()
            until(lambda: not ai.job)
            self.assertTrue(ai.apply_btn.isEnabled())
            self.assertEqual(e.toPlainText(), original)

            def confirm():
                dlg = QApplication.activeModalWidget()
                if isinstance(dlg, ReviewPatch):
                    dlg.accept()

            QTimer.singleShot(60, confirm)
            ai.review()
            self.assertIn("assign dout = din;", e.toPlainText())
            e.undo()
            self.assertEqual(e.toPlainText(), original)
            p.url = url + "/slow"
            ai.choose("debug")
            ai.send()
            QTest.qWait(100)
            self.assertTrue(ai.job)
            ai.abort()
            self.assertIsNone(ai.job)
            self.assertFalse(ai.apply_btn.isEnabled())

    def test_persistence_and_external_change(self):
        w = self.window()
        p = w.project.root
        e = w.current()
        e.goto(10)
        e.path.write_text(e.toPlainText().replace("脉冲计数器", "示例计数器"), encoding="utf-8")
        w.check_external()
        self.assertIn("示例计数器", e.toPlainText())
        self.assertFalse(e.document().isModified())
        e.goto(9)
        w.close()
        w2 = self.view(Studio(p), 1320, 800)
        until(lambda: w2.project and w2.current())
        self.assertEqual(w2.current().path.name, "pulse_counter.v")
        self.assertEqual(w2.current().textCursor().blockNumber() + 1, 9)
