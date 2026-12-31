"""Exercise the real Windows workbench with a disposable fixture and no external AI."""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch


def run(out, lang, build=None):
    from studio.i18n import choose, configure, preferred, tr

    if not __debug__:
        raise RuntimeError("Assertions are required")
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    profile = out / "clean-profile"
    profile.mkdir()
    os.environ["VERILOG_STUDIO_HOME"] = str(profile)
    os.environ.pop("QT_QPA_PLATFORM", None)
    choose(profile, lang)
    configure(preferred(profile))
    from PyQt5.QtGui import QGuiApplication
    from PyQt5.QtWidgets import QMessageBox, QPushButton

    from studio import VERSION, layout
    from studio.diagnostics import Collection
    from studio.hdl import Issue
    from studio.ui.assistant import AiSettings
    from studio.ui.dialogs import Settings
    from studio.ui.navigator import QuickNavigator
    from tests.verify_monaco import (
        QApplication,
        Qt,
        QTest,
        Studio,
        example_directory,
        initialize,
        shot,
        snapshot,
        wait,
    )

    faulthandler.enable()
    faulthandler.dump_traceback_later(230, exit=True)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    if hasattr(QGuiApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([sys.argv[0]])
    initialize(app)
    app.setQuitOnLastWindowClosed(False)
    checks = []
    dims = []
    clipped = []

    def check(name, condition):
        if not condition:
            raise AssertionError(name)
        checks.append(name)
        print("ok", lang, name, flush=True)

    def inspect_buttons(widget, page):
        for b in widget.findChildren(QPushButton):
            if b.isVisible() and b.text() and b.fontMetrics().horizontalAdvance(b.text()) > b.width() - 4:
                clipped.append([page, b.text()[:38], b.width()])

    def show_dialog(d, name):
        d.setAttribute(Qt.WA_ShowWithoutActivating)
        d.show()
        QTest.qWait(200)
        inspect_buttons(d, name)
        assert d.grab().save(str(out / (name + ".png")))

    started = time.perf_counter()
    w = Studio(example_directory(True))
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.resize(1480, 936)
    w.show()
    if w.isMinimized():
        w.showNormal()
    en = lang == "en"
    try:
        left, right = [group.web for group in w.groups]
        wait(
            lambda: (
                w.project and w.current() and (left.live() or left.failed) and w.results.wave.canvas.trace
            ),
            65,
        )
        check("monaco", left.live() and not left.failed)
        current = w.current()
        initial = current.toPlainText()
        first = snapshot(left)
        check("exact_buffer", first["text"] == initial)
        check("monaco_language", first["monacoLanguage"].lower() == ("en" if en else "zh-cn"))
        check("page_language", first["uiLanguage"] == ("en" if en else "zh-CN"))
        check("menu_language", w.menus.actions()[0].text() == ("File" if en else "文件"))
        check("saved_locale", w.language_actions.checkedAction().data() == lang)
        check("radix", w.results.wave.radix.currentText() == ("Hex" if en else "十六进制"))
        check("no_external_tool", w.side.backend.currentText() == "Icarus")
        current.goto(16, 14)
        QTest.qWait(350)
        w.launch()
        wait(lambda: not w.running and w.batch_results, 75)
        check("icarus", len(w.batch_results) == 1 and w.batch_results[0].status == "passed")
        c = w.results.wave.canvas
        wait(lambda: c.trace and c.isVisible() and c.trace.file.name != "reference.vcd", 40)
        check("signals", len(c.signals) >= 5)
        carry = next(s for s in c.signals if s.name == "carry")
        c.a = next(t for t, value in zip(carry.track.t, carry.track.v) if value == "1")
        c.b = next(t for t in carry.track.t if t > c.a)
        check("carry_pulse", (c.b - c.a) * c.trace.ticks_fs == 10_000_000)
        c.moved.emit()
        c.viewport().update()
        original_layout = layout.capture(c)
        original_layout["marks_fs"] = [dict(label="carry ↑", tag="已确认", a=c.a * c.trace.ticks_fs)]
        layout.apply(c, original_layout)
        check("legacy_marks_localized", c.marks[0].tag == ("Confirmed" if en else "已确认"))
        check("legacy_marks_reversible", layout.capture(c)["marks_fs"][0]["tag"] == "已确认")
        # The only persisted input here is a synthetic local diagnostic, outside the project.
        issues = Collection()
        issues.add(Issue(tr("错误"), current.path, 7, "raw simulator output", 1, "Icarus"))
        issues.persist(out, w.project)
        restored = Collection.read(out, w.project)
        check("diagnostic_roundtrip", restored.counts == issues.counts)
        check(
            "diagnostic_format",
            json.loads((out / "diagnostics.json").read_text("utf8"))["items"][0]["kind"] == "错误",
        )
        for width, height in ((1010, 670), (1150, 756), (1280, 800), (1380, 836), (1480, 936)):
            w.resize(width, height)
            QTest.qWait(240)
            wait(left.live)
            meas = snapshot(left)
            dims.append([w.width(), w.height(), meas["layout"], meas["viewport"]])
            check(
                "alignment_" + str(width),
                all(abs(x - y) <= 1 for x, y in zip(meas["layout"], meas["viewport"])),
            )
            check(
                "header_" + str(width),
                w.stop_button.mapTo(w, w.stop_button.rect().topRight()).x() < w.width()
                and (w.quick.isVisible() or w.compact_search.isVisible()),
            )
            inspect_buttons(w, width)
            if width in (1010, 1480):
                shot(w, out / ("workspace.png" if width == 1480 else "compact.png"))
        chosen = QuickNavigator(w)
        chosen.query.setText("#")
        show_dialog(chosen, "navigate")
        chosen.query.setText("tb_pulse_counter.v:17:5")
        QTest.keyClick(chosen.query, Qt.Key_Return, Qt.ControlModifier)
        check("split_request", chosen.chosen and chosen.split)
        w.navigate_result(chosen)
        wait(lambda: left.live() and right.live(), 45)
        second = snapshot(right)
        check(
            "split_document",
            w.current().path.name == "tb_pulse_counter.v" and w.current().textCursor().blockNumber() == 16,
        )
        check("split_language", second["monacoLanguage"] == first["monacoLanguage"])
        check("split_render", second["text"] == w.current().toPlainText())
        w.hide_side()
        shot(w, out / "split.png")
        pos = w.current().textCursor().position()
        check("focus_shortcut", right.send("shortcut", code="F11"))
        wait(lambda: w.view_mode == "code")
        QTest.qWait(270)
        check("code_layout", not w.results.isVisible() and left.live() and right.live())
        shot(w, out / "code.png")
        check("wave_shortcut", right.send("shortcut", code="F11", shift=True))
        wait(lambda: w.view_mode == "wave")
        check("wave_layout", w.editor_area.isHidden() and w.results.tabs.currentIndex() == 0)
        shot(w, out / "wave.png")
        w.switch_view("wave")
        wait(lambda: left.live() and right.live() and w.editor_area.isVisible(), 30)
        check("return_from_wave", w.current().textCursor().position() == pos and w.side.isHidden())
        check(
            "cursor_interval",
            c.a * c.trace.ticks_fs == original_layout["a_fs"]
            and c.b * c.trace.ticks_fs == original_layout["b_fs"],
        )
        w.focus_group(0)
        w.join_groups()
        w.open_file(current.path, 16, 9)
        w.show_side(0)
        w.ai_action("debug")
        wait(lambda: left.live() and w.ai.isVisible())
        inspect_buttons(w.ai, "assistant")
        shot(w, out / "assistant.png")
        check("offline_preview", not w.ai.job and not w.ai.client)
        w.toggle_ai(False)
        w.show_side(2)
        w.side.filter.setText("carry")
        QTest.qWait(200)
        check("outline", w.side.outline.topLevelItemCount() > 0)
        shot(w, out / "symbols.png")
        w.show_side(0)
        dialog = Settings(w, w.project, w.index)
        show_dialog(dialog, "settings")
        check("simulation_settings", dialog.tabs.tabText(0) == ("Simulation" if en else "仿真选项"))
        dialog.tabs.setCurrentIndex(4)
        QTest.qWait(150)
        assert dialog.grab().save(str(out / "xsim.png"))
        dialog.reject()
        ai = AiSettings(w, w.ai.profiles)
        show_dialog(ai, "providers")
        check(
            "ai_choices",
            all(
                ai.service.findData(k) >= 0
                for k in ("openai", "kimi", "deepseek", "claude", "gemini", "custom")
            ),
        )
        ai.reject()
        check("document_untouched", current.toPlainText() == initial and not current.document().isModified())
        other = "zh" if en else "en"
        with patch.object(QMessageBox, "information"):
            w.select_language(other)
        check("next_launch", preferred(profile) == other and not w.ai.job)
        check("buttons_fit", not clipped)
        result = {
            "version": VERSION,
            "language": lang,
            "checks": checks,
            "build": build,
            "viewport": dims,
            "elapsed_s": round(time.perf_counter() - started, 2),
        }
        (out / "workbench.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    finally:
        print("clipped", clipped[:10], flush=True)
        w.close()
        QTest.qWait(240)
        faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--lang", choices=["zh", "en"], required=True)
    opts = parser.parse_args()
    run(opts.output, opts.lang)
