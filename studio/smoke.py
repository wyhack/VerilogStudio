"""Executable smoke checks use only a newly copied demo and no real API keys."""

import sys
import time
from dataclasses import asdict

from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QMessageBox

from .ai import ApiError, Profile
from .client import Client
from .filelist import export_text
from .runner import Tools
from .storage import read_source, save_json
from .ui.assistant import AiSettings, QuickPreview, ReviewPatch
from .ui.audit import AuditDialog
from .ui.dependencies import DependencyDialog
from .ui.dialogs import ListPreview, Settings
from .ui.files import example_directory
from .ui.measurement import WaveMeasurements
from .ui.monaco import capture_window
from .ui.snapshot import SnapshotDialog
from .ui.stream import HandshakeDialog
from .vcd import RADICES, compare, load_vcd
from .wave_data import Window


def _wave_reader_probe(out):
    """Exercise both bundled readers on generated data, including one-cycle X/Z."""
    from .segments import catalog, read_segment

    path = out / "dense-reader.vcd"
    with path.open("xb") as file:
        file.write(b"$timescale 1ns $end\n$var wire 16 ! word [15:0] $end\n$enddefinitions $end\n")
        for i in range(65536):
            bits = "10xz" * 4 if i == 63291 else format(i, "016b")
            file.write(f"#{i} b{bits} !\n".encode("ascii"))
    whole = load_vcd(path)
    part = read_segment(catalog(path), ["word"], 60000, 64500)
    a, b = whole.signals[0].track, part.signals[0].track
    assert len(a.t) == 65536 and whole.end == 65535 and len(b.t) == 4502
    assert b.t == a.t[59999:64501] and b.v == a.v[59999:64501]
    assert b.at(63291) == "10xz" * 4 and b.at(63292) == format(63292, "016b")
    assert a.activity is not None and b.activity is not None
    if getattr(sys, "frozen", False):
        assert whole.reader == part.reader == "native"
    return {"full": whole.reader, "segment": part.reader, "samples": len(a.t), "matched": len(b.t)}


def exercise(app, w, out, dual=False, port=None):
    report = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "platform": app.platformName(),
        "iverilog": Tools.discover().iverilog,
        "checks": [],
        "local_only": port is None,
        "ok": False,
    }
    if report["frozen"]:
        import studio

        report["native"] = studio.__file__.lower().endswith(".pyd") and __file__.lower().endswith(".pyd")
        assert report["native"], "Expected compiled workbench modules"
    results = out / "verify.json"
    save_json(results, report)

    def mark(msg):
        report["checks"].append(msg)
        save_json(results, report)

    def fail(title, text):
        raise AssertionError(str(title) + " " + str(text))

    QMessageBox.warning = lambda parent, title, text, *args, **kw: fail(title, text)

    def until(predicate, seconds=25):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                return
            QTest.qWait(25)
        raise AssertionError("Timeout at step " + str(report["checks"][-1:]))

    def image(name):
        if report.get("editor") == "Monaco" and w.current() and w.editor_area.isVisible():
            until(lambda: w.editors.web.live() and not w.editors.web.dirty, 35)
        QTest.qWait(250)
        if not capture_window(w).save(str(out / (name + ".png"))):
            raise AssertionError("Window image capture failed")

    def inspect(web=None):
        web = web or w.editors.web
        until(lambda: web.live() and not web.dirty, 45)
        web.last_snapshot = None
        assert web.send("inspect")
        until(lambda: web.last_snapshot, 10)
        return web.last_snapshot

    def run(checking=False):
        w.current().setFocus()
        if report.get("editor") == "Monaco":
            current = w.results.last
            until(lambda: w.editors.web.live() and not w.editors.web.dirty, 35)
            assert w.editors.web.send("shortcut", code="F7" if checking else "F5")
            until(lambda: w.running is not None or w.results.last is not current, 12)
        else:
            QTest.keyClick(w.current(), Qt.Key_F7 if checking else Qt.Key_F5)
            if not w.running:
                QTest.mouseClick(w.check_button if checking else w.run_button, Qt.LeftButton)
        until(lambda: w.running is None, 14400 if w.project.options.backend == "XSim" else 60)
        assert w.results.last
        return w.results.last

    w.setAttribute(Qt.WA_ShowWithoutActivating, True)
    w.resize(1440, 920)
    w.show()
    until(lambda: w.project and w.results.wave.canvas.trace)
    assert w.current().path.name == "pulse_counter.v" and len(w.index.modules) == 3
    assert w.isVisible() and w.winId()
    mark("GUI created, HDL parsed, editable sample loaded")
    report["editor"] = "classic"
    if app.platformName() == "windows":
        left, right = [g.web for g in w.groups]
        until(lambda: left.live() or left.failed, 48)
        assert left.live() and left.page.isVisible(), left.failed
        report["editor"] = "Monaco"
        content = w.current().toPlainText()
        snap = inspect(left)
        assert snap["language"] == "verilog" and snap["text"] == content
        QTest.qWait(220)
        layout = inspect(left)["layout"]
        assert layout[0] > 300 and layout[1] > 80, layout
        assert left.send("type", text="// 编辑器同步测试 🌊\n")
        assert w.save()
        assert "同步测试 🌊" in read_source(w.current().path) == w.current().toPlainText()
        assert left.send("shortcut", code="KeyZ", ctrl=True)
        until(lambda: w.current().toPlainText() == content)
        assert w.save() and read_source(w.current().path) == content == inspect()["text"]
        mark("WebView2 Monaco offline, immediate Unicode save and editor undo")
        # Save the same example through the real WebView, then restore it before compiling.
        root_file = w.current().path
        original_bytes = root_file.read_bytes()
        w.current().goto(1, 1)
        until(lambda: inspect(left)["position"] == 0)
        block = "// 波形 🌊\u00a0A\u2028B\u2029末\n"
        assert left.send("type", text=block)
        assert w.save() and inspect(left)["text"] == block + content
        prefix = block.replace("\n", w.current().source.eol).encode("utf8")
        assert root_file.read_bytes() == prefix + original_bytes
        w.current().undo()
        until(lambda: left.live() and not left.dirty and w.current().toPlainText() == content)
        assert w.save() and root_file.read_bytes() == original_bytes
        assert inspect(left)["text"] == content
        mark("Literal Unicode spaces and separators preserved byte for byte")
        twin = w.split_current()
        until(lambda: right.live() or right.failed, 45)
        assert right.live() and inspect(right)["text"] == content
        twin.goto(3, 1)
        QTest.qWait(150)
        assert right.send("type", text="// 两栏共享编辑\n")
        until(lambda: "两栏共享编辑" in w.current().toPlainText())
        assert inspect(left)["text"] == inspect(right)["text"] == twin.toPlainText()
        twin.undo()
        assert inspect(right)["text"] == inspect(left)["text"] == content
        w.focus_group(0)
        w.cycle(1)
        until(lambda: left.live() and left.current().path != right.current().path)
        assert inspect(left)["text"] == left.current().toPlainText()
        image("split")
        bench = left.current()
        old = bench.toPlainText()
        anchor = old.index(".count  (count") + 1
        begin = len(old[:anchor].encode("utf-16-le")) // 2
        bench.replace_range(begin, begin + 5, "")
        assert inspect(left)["text"] == bench.toPlainText()
        assert left.action("suggest")
        until(lambda: inspect(left)["suggest"], 10)
        choices = inspect(left)["choices"]
        assert any("count" in x and x.count("[2:0]") == 1 for x in choices), choices
        assert not any("enable" in x or "rst_n" in x for x in choices), choices
        image("completion")
        left.send("action", name="acceptSelectedSuggestion")
        until(lambda: bench.toPlainText() == old)
        bench.undo()
        bench.undo()
        assert inspect(left)["text"] == old
        bench.goto(21, 12)

        def position_match():
            seen = inspect(left)
            report["selection_probe"] = {
                "active": w.current().path.name,
                "view": left.current().path.name,
                "pos": seen.get("position"),
                "host": bench.textCursor().position(),
                "seq": seen.get("seq"),
                "hostseq": left.channel.seq,
                "epoch": seen.get("epoch"),
                "hostepoch": left.channel.epoch,
                "dirty": left.dirty,
                "pending": left.cursor_pending,
                "expected": bench is left.current(),
                "attached": bench.web is left,
                "active_group": w.editors.number,
                "focus": seen.get("focus"),
                "selection": seen.get("anchor"),
                "errors": left.errors,
            }
            return seen["position"] == bench.textCursor().position() and bench.word_here() == "count"

        try:
            until(position_match, 5)
        except AssertionError:
            save_json(results, report)
            image("selection_mismatch")
            raise AssertionError(report["selection_probe"])
        report.pop("selection_probe", None)
        assert left.send("shortcut", code="F12")
        until(lambda: w.current().path.name == "pulse_counter.v")
        assert w.current().textCursor().blockNumber() == 9
        w.back()
        until(lambda: w.current() is bench and left.live())
        mark("Monaco named port list, retained expression, jump to child definition and back")
        w.cycle(-1)
        until(lambda: left.live() and left.current().path == right.current().path)
        w.join_groups()
        assert inspect()["text"] == content
        w.switch_engine()
        assert w.current().updatesEnabled() and not left.live()
        w.switch_engine()
        assert inspect()["text"] == content
        mark("Two native editor panes, shared undo and classic fallback")
    image("workspace")
    w.current().goto(10, 25)
    w.find_references()
    until(lambda: w.side.results.topLevelItemCount() == 3)
    w.show_side(0)
    mark("Find references for a DUT signal in two testbenches")
    dependencies = DependencyDialog(w, w.project, w.side.top.currentText(), w.saved_text())
    dependencies.show()
    until(lambda: dependencies.job is None)
    assert dependencies.table.rowCount() == 2 and all(
        item.state == "rtl" for item in dependencies.report.rows
    )
    assert dependencies.grab().save(str(out / "dependencies.png"))
    dependencies.reject()
    dependencies.deleteLater()
    mark("Static top dependencies, two reachable modules in demo")
    audit = AuditDialog(w, w.project, w.side.top.currentText(), w.saved_text())
    audit.show()
    until(lambda: audit.job is None)
    assert audit.modules.rowCount() == 2 and not audit.report.pending and not audit.report.modified
    assert audit.grab().save(str(out / "audit.png"))
    audit.reject()
    audit.deleteLater()
    mark("Read-only project audit with active inputs and dependencies")
    w.semantic_check()
    until(lambda: w.running is None)
    assert not w.semantic_issues and "0 错误" in w.results.indicator.text() and not w.results.historical
    mark("In-memory semantic elaboration")
    w.current().goto(1)
    assert run(True).status == "checked"
    mark("F7 compile and elaborate")
    sim = run()
    assert sim.status == "passed" and "TEST_PASS 8 checks" in read_source(sim.log)
    until(lambda: w.results.wave.canvas.trace and w.results.wave.canvas.trace.file == sim.wave)
    assert w.results.tabs.currentIndex() == 0 and w.results.wave.isVisible()
    report.update(log=str(sim.log), wave=str(sim.wave))
    mark("F5 TEST_PASS 8 checks")
    c = w.results.wave.canvas
    s = {s.name: s for s in c.signals}
    assert c.trace.end * c.trace.ticks_fs == 200000000
    assert s["count"].value(c.a) == "0" and s["carry"].value(c.a) == "1"
    QTest.mouseClick(
        c.viewport(), Qt.RightButton, Qt.ControlModifier, pos=QPoint(round(c.px(66100)), c.header + 10)
    )
    assert c.b == c.trace.parse_time("65 ns") and c.a == c.trace.parse_time("120 ns")
    assert "55 ns" in w.results.wave.delta.text()
    report["cursor"] = {
        "A": c.trace.exact(c.a),
        "B": c.trace.exact(c.b),
        "count": s["count"].value(c.a),
        "carry": s["carry"].value(c.a),
    }
    mark("VCD readback, dual cursor and snap to nearest transition")
    image("simulation")
    clip = Window.from_canvas(c)
    assert clip.write_csv(out / "interval.csv") == 12
    assert "115000000,115,1,1,1,0,1" in clip.context()
    if port:
        w.ai_action("wave")
        assert (
            "115000000,115" in w.ai.request.toPlainText()
            and "module pulse_counter" not in w.ai.request.toPlainText()
        )
        w.toggle_ai(False)
    measure = WaveMeasurements(w, c)
    measure.show()
    measure.bounded.setChecked(False)
    until(lambda: measure.job is None)
    assert "100 MHz" in measure.timing.text() and measure.table.rowCount() == 40
    assert measure.grab().save(str(out / "measurement.png"))
    measure.reject()
    measure.deleteLater()
    mark("Wave interval CSV and 100 MHz measurement")
    w.inspect_xdc()
    assert not w.pin_issues and w.results.xdc.rowCount() == 7
    mark("XDC 7 port bits")
    w.show_side(3)
    QTest.mouseClick(w.side.run_batch, Qt.LeftButton)
    until(lambda: w.running is None)
    assert len(w.batch_results) == 2 and all(r.status == "passed" for r in w.batch_results)
    assert w.results.tabs.currentIndex() == 3
    baseline = {r.top: r for r in w.batch_results}
    mark("Batch simulation 2/2")
    image("regression")
    if dual:
        tools = Tools.discover()
        tools.validate("XSim")
        report.update(xsim=tools.xsim, comparisons=[])
        w.project.options.timeout = 120
        for top in baseline:
            w.launch(targets=[top], dual=True)
            until(lambda: w.running is None, 14400)
            assert len(w.batch_results) == 2
            ref, result = w.batch_results
            assert ref.backend == "Icarus" and ref.status == "passed"
            assert result.backend == "XSim"
            assert result.status == "passed" and result.wave, str(result.log) + " " + result.marker
            assert w.results.tabs.currentIndex() == 5 and w.results.differences.isVisible()
            assert w.results.cross_report.state == "matched", w.results.cross_report.note
            assert w.results.differences.rowCount() == 5
            assert (result.folder / "crosscheck.json").is_file()
            t1, t2 = load_vcd(ref.wave), load_vcd(result.wave)
            assert t1.end * t1.ticks_fs == t2.end * t2.ticks_fs
            rows = compare(
                t1, t2, [f"{result.top}.{key}" for key in ("clk", "rst_n", "enable", "count", "carry")]
            )
            report["comparisons"].append(
                {
                    "top": result.top,
                    "duration": t1.exact(t1.end),
                    "icarus_log": str(ref.log),
                    "xsim_log": str(result.log),
                    "points": sum(d.checked for d in rows),
                    "differences": sum(d.differences for d in rows),
                    "signals": [asdict(d) for d in rows],
                }
            )
            save_json(results, report)
            assert all(d.checked and not d.detail and not d.differences for d in rows)
            mark(result.top + " Icarus and XSim self-checks passed, 5 signals match")
        image("crosscheck")
        w.results.cross_wave("Icarus", 0)
        until(lambda: w.results.wave.canvas.trace and w.results.wave.canvas.trace.file == ref.wave)
        assert w.results.tabs.currentIndex() == 0
        mark("Crosscheck report and navigation")
    w.show_side(0)
    e = w.current()
    original = e.toPlainText()
    carry_at = original.index("carry <= 1'b1") + len("carry <= 1'b")
    e.replace_range(carry_at, carry_at + 1, "0")
    r = run()
    assert r.status == "failed" and r.failure_fs == 120000000 and r.wave, r.marker
    assert w.results.fail_button.isVisible()
    QTest.mouseClick(w.results.fail_button, Qt.LeftButton)
    until(lambda: c.trace and c.trace.file == r.wave and w.results.wave.job is None)
    assert c.a * c.trace.ticks_fs == 120000000
    assert next(s for s in c.signals if s.name == "carry").value(c.a) == "0"
    report["intentional_failure"] = {
        "marker": r.marker,
        "time": c.trace.exact(c.a),
        "log": str(r.log),
        "wave": str(r.wave),
    }
    image("first-failure")
    e.undo()
    assert e.toPlainText() == original
    inspector = SnapshotDialog(w, w.project, r, w.saved_text())
    inspector.show()
    until(lambda: inspector.job is None and inspector.go.isEnabled())
    assert inspector.table.data_at(0).state == "已改动"
    assert "carry <= 1'b1" in inspector.text.toPlainText()
    assert "carry <= 1'b0" in inspector.text.toPlainText()
    assert inspector.jump == (e.path, original[:carry_at].count("\n") + 1, 1)
    assert inspector.grab().save(str(out / "snapshot.png"))
    inspector.reject()
    inspector.deleteLater()
    assert w.save()
    mark("Intentional carry bug at 120 ns, first failure to waveform and undo")
    mark("Verified snapshot against unsaved editor, exact line and carry change")
    pos = original.index("count <= 3")
    e.replace_range(pos, pos + 5, "???")
    r = run()
    assert r.status == "failed" and r.issues[0].line == 18 and r.issues[0].path == e.path
    assert w.results.tabs.currentIndex() == 2 and w.results.problems.isVisible()
    w.results.navigate_problem(0, 0)
    assert w.current().textCursor().blockNumber() + 1 == 18
    mark("Compile error navigated to original file line 18")
    image("diagnostic")
    if port:
        w.results.reviewIssue.emit(r.issues[0])
        assert "第 18 行" in w.ai.request.toPlainText() and not w.ai.job
        assert not w.ai.include_log.isChecked() and not w.ai.include_dut.isChecked()
        mark("Diagnostic AI draft without unrelated logs or submodules")
        w.ai.reset()
        w.toggle_ai(False)
    e.goto(18)
    e.undo()
    assert e.toPlainText() == original and w.save()
    assert run().status == "passed"
    until(lambda: w.results.wave.canvas.trace is not None)
    mark("Undo, save and pass again")
    if port:
        w.ai_action("debug", True)
        assert w.ai.isVisible() and "TEST_PASS" in w.ai.request.toPlainText() and not w.ai.job
        image("assistant")
        mark("AI context preview, no external request")
        e.setTextCursor(e.document().find("count <= 3'd0;"))
        w.ai_action("fix")
        draft = w.ai.draft
        assert draft.selected == "count <= 3'd0;"
        preview = ReviewPatch(
            w, draft.selected, "count <= reset_count;", draft.name, proposal=w.proposal_context(draft)
        )
        preview.show()
        QTest.mouseClick(preview.checks.action, Qt.LeftButton)
        until(lambda: not preview.checks.job)
        assert preview.checks.outcome.after.errors and "reset_count" in preview.checks.detail.toPlainText()
        QTest.qWait(100)
        assert preview.grab().save(str(out / "ai-review.png"))
        preview.code.setPlainText(draft.selected)
        assert not preview.checks.outcome
        preview.checks.run()
        until(lambda: not preview.checks.job)
        assert preview.checks.outcome.after.errors == 0
        preview.reject()
        assert e.toPlainText() == original and not e.document().isModified()
        mark("Local AI proposal check catches undeclared signal and rechecks an edit without saving")
        e.goto(18)
        w.ai_action("bench")
        assert "tb_pulse_counter_ai" in w.ai.request.toPlainText() and not w.ai.job
        panel = AiSettings(w, w.ai.profiles)
        panel.show()
        panel.service.setCurrentIndex(panel.service.findData("kimi"))
        panel.model.setCurrentText("kimi-k3.1-pro")
        QTest.qWait(80)
        assert panel.level.findData("max") >= 0
        assert not panel.api_key.text()
        assert panel.grab().save(str(out / "ai-settings.png"))
        panel.reject()
        mark("AI testbench draft and offline Kimi effort menu")
    if port:
        origin = f"http://127.0.0.1:{port}"
        mock_key = "vs-test-key"
        report["protocols"] = []
        for service, model, path, level in [
            ("openai", "gpt-5.4", "/v1", "high"),
            ("kimi", "kimi-k3.1-pro", "/v1", "max"),
            ("kimi_global", "kimi-k2.6", "/v1", "disabled"),
            ("deepseek", "deepseek-v4-pro", "/v1", "max"),
            ("bailian", "qwen4-max", "/compatible-mode/v1", "xhigh"),
            ("gemini", "gemini-4-neon", "/v1beta/openai", "xhigh"),
            ("claude", "claude-mock", "/anthropic", "medium"),
        ]:
            p = Profile.default(service)
            p.url = origin + path
            p.key = mock_key
            p.models = Client(p).models()
            assert model in p.models
            p.model = model
            p.level = level
            for stream in (False, True):
                p.stream = stream
                assert Client(p).answer("Loopback test") == "assign dout = din;"
            report["protocols"].append(service)
        p.url = origin + "/limit"
        try:
            Client(p).answer("Truncated response")
        except ApiError:
            pass
        else:
            raise AssertionError("Truncated response accepted")
        mark("Loopback model lists and JSON/SSE for 7 profiles, incomplete answer rejected")
        settings = AiSettings(w, w.ai.profiles)
        settings.service.setCurrentIndex(settings.service.findData("custom"))
        settings.url.setText(origin + "/v1")
        settings.api_key.setText(mock_key)
        settings.fetch()
        until(lambda: settings.working is None)
        assert settings.model.count() == 5, settings.info.text()
        settings.model.setCurrentText("kimi-k3.1-pro")
        settings.level.setCurrentIndex(settings.level.findData("high"))
        QTest.mouseClick(settings.test_btn, Qt.LeftButton)
        until(lambda: settings.working is None)
        assert "测试通过" in settings.info.text(), settings.info.text()
        mark("Manual selected-model probe, no sources or logs attached")
        settings.apply()
        w.ai.refresh()
        assert mock_key not in read_source(w.ai.profiles.path)
        e = w.current()
        e.goto(14)
        previous = e.toPlainText()
        w.ai_action("complete")
        QTest.mouseClick(w.ai.send_btn, Qt.LeftButton)
        until(lambda: w.ai.job is None)
        assert e.toPlainText() == previous
        if report["editor"] == "Monaco":
            assert inspect()["offer"], w.ai.message.text()
            assert w.editors.web.send("shortcut", code="Tab")
            until(lambda: e.toPlainText() != previous)
        else:
            assert e.suggestion.isVisible(), w.ai.message.text()
            QTest.keyClick(e, Qt.Key_Tab)
        assert "assign dout = din;" in e.toPlainText()
        e.undo()
        assert e.toPlainText() == previous
        mark("Loopback API settings, editor Tab acceptance and undo")
        w.toggle_ai(False)
        e.goto(14)
        consent = []

        def preview_quick():
            ask = app.activeModalWidget()
            if isinstance(ask, QuickPreview):
                consent.append(ask.preview.toPlainText())
                ask.skip.setChecked(True)
                ask.accept()

        QTimer.singleShot(80, preview_quick)
        w.ai.quick_complete(w.project)
        until(lambda: w.ai.job is None)
        assert len(consent) == 1 and "module pulse_counter" in consent[0]
        assert w.quick_badge.isVisible()
        if report["editor"] == "Monaco":
            assert inspect()["offer"]
            image("quick-completion")
            assert w.editors.web.send("shortcut", code="Escape")
            until(lambda: not e.accept_suggestion)
            assert not inspect()["offer"]
        else:
            assert e.suggestion.isVisible()
            image("quick-completion")
            QTest.keyClick(e, Qt.Key_Escape)
        assert not e.suggestion.isVisible() and e.toPlainText() == previous
        mark("Explicit short completion, session scope, inline preview and Escape")
    w.toggle_ai(False)
    flist = out / "编译清单 示例.f"
    flist.write_text(export_text(w.project, flist, "tb_hold"), encoding="utf-8")
    w.open_project(flist)
    until(lambda: w.loading is None and w.project.filelist == flist)
    assert w.ai.quick_scope is None and w.quick_badge.isHidden()
    assert len(w.project.sources) == 3 and w.side.top.currentText() == "tb_hold"
    preview = ListPreview(w, w.project, w.index)
    preview.show()
    QTest.qWait(75)
    assert "pulse_counter.v" in preview.edit.toPlainText()
    assert preview.grab().save(str(out / "filelist.png"))
    preview.reject()
    preview.deleteLater()
    result = run()
    assert result.top == "tb_hold" and result.status == "passed"
    mark("Export and open a Chinese file list with spaces, execute listed top")
    mixed = example_directory(mixed=True)
    w.open_project(mixed)
    until(lambda: w.loading is None and w.project.root == mixed and w.current())
    assert w.side.backend.currentText() == "XSim" and w.side.top.currentText() == "tb_gated_word"
    model = mixed / "models/gated_word.vhd"
    tb = mixed / "sim/tb_gated_word.sv"
    w.open_file(tb, 15, 12)
    w.definition()
    assert w.current().highlighter.vhdl
    assert w.current().path == model and w.current().textCursor().blockNumber() == 8
    assert w.side.nested.topLevelItem(0).child(0).data(0, Qt.UserRole) == (model, 5)
    w.back()
    assert w.current().path == tb
    w.current().goto(15, 22)
    w.definition()
    assert w.current().path == tb and w.current().textCursor().blockNumber() == 7
    w.wave_jump("tb_gated_word.u_gated_word.data_out")
    assert w.current().path == model and w.current().textCursor().blockNumber() == 8
    mark("VHDL hierarchy, F12 across ports, parent signal and waveform-to-source")
    dlg = Settings(w, w.project, w.index, 4)
    dlg.show()
    QTest.qWait(90)
    assert "gated_word.vhd" in dlg.vhdl.toPlainText() and dlg.mode2008.isChecked()
    assert dlg.grab().save(str(out / "xsim-settings.png"))
    dlg.reject()
    dlg.deleteLater()
    mark("Mixed project, VHDL model and XSim option page")
    if dual:
        result = run()
        assert (
            result.top == "tb_gated_word"
            and result.status == "passed"
            and "TEST_PASS 4 checks" in result.marker
        )
        until(lambda: c.trace and c.trace.file == result.wave)
        assert c.trace.end * c.trace.ticks_fs == 20_000_000
        assert c.reveal("tb_gated_word.data_out", 11_000_000)
        w.results.wave.radix.setCurrentIndex(list(RADICES.values()).index(2))
        data = c.signals[c.active].value(c.a, 2)
        assert data == "1XZ1"
        report["mixed"] = {
            "log": str(result.log),
            "wave": str(result.wave),
            "marker": result.marker,
            "data_out_11ns": data,
        }
        image("mixed")
        mark("XSim mixed-language binding and four-state data through VHDL at 11 ns")
    stream = example_directory(stream=True)
    w.open_project(stream)
    until(lambda: w.loading is None and w.project.root == stream and w.current())
    assert w.side.top.currentText() == "tb_stream_stage" and w.side.backend.currentText() == "Icarus"
    report["stream"] = []
    for flag, expected in (("", 0), ("+BREAK_HOLD", 2), ("+BREAK_VALID", 1)):
        w.project.options.plusargs = [flag] if flag else []
        result = run()
        assert result.status == ("failed" if flag else "passed"), result.marker
        if flag:
            assert result.failure_fs == 45_000_000
            w.results.locate_failure()
        until(lambda path=result.wave: c.trace and c.trace.file == path)
        c.active = next(i for i, s in enumerate(c.signals) if s.name == "m_valid")
        d = HandshakeDialog(w, c, out)
        d.located.connect(w.say)
        d.show()
        until(lambda dialog=d: dialog.job is None)
        data = d.results
        assert data and data.violations == expected and not data.uncertain, d.finding.text()
        rows = data.samples["transfer"]
        assert [(b.tick * c.trace.ticks_fs, int(b.data, 2), b.extra) for b in rows] == [
            (55_000_000, 0x31, "0"),
            (65_000_000, 0x82, "0"),
            (85_000_000, 0xE7, "1"),
        ]
        assert d.table.rowCount() == 10
        proof = {
            "flag": flag,
            "log": str(result.log),
            "wave": str(result.wave),
            "counts": data.counts,
            "violations": data.violations,
            "uncertain": data.uncertain,
            "marker": result.marker,
            "transfer_ns": [c.trace.exact(b.tick) for b in rows],
            "bytes": [int(b.data, 2) for b in rows],
        }
        if flag:
            target = "m_data" if flag == "+BREAK_HOLD" else "m_valid"
            assert data.first_error.tick * c.trace.ticks_fs == result.failure_fs
            assert data.first_error.focus == "tb_stream_stage." + target
            if target == "m_data":
                d.pin.setChecked(True)
                assert d.grab().save(str(out / "handshake.png"))
                assert d.analysis.write_csv(out / "handshake-fault.csv") == 10
            else:
                d.filter.setCurrentIndex(d.filter.findData("problems"))
                assert d.table.rowCount() == 1
            QTest.mouseClick(d.first, Qt.LeftButton)
            assert c.a * c.trace.ticks_fs == 44_999_000 and c.b * c.trace.ticks_fs == 34_999_000
            assert c.signals[c.active].name == target
            proof.update(
                first_fs=result.failure_fs, first_signal=target, a=c.trace.exact(c.a), b=c.trace.exact(c.b)
            )
            if target == "m_data":
                assert [s.name for s in c.signals[:6]] == [
                    "clk",
                    "rst_n",
                    "m_valid",
                    "m_ready",
                    "m_data",
                    "m_last",
                ]
                assert c.signals[c.active].value(c.a) == "30" and c.signals[c.active].value(c.b) == "31"
                image("handshake-wave")
        else:
            assert data.held == 3 and data.counts["stall"] == 3 and data.counts["reset"] == 2
            assert d.analysis.write_csv(out / "handshake.csv") == 10
            d.filter.setCurrentIndex(d.filter.findData("transfer"))
            assert d.table.rowCount() == 3
            assert d.grab().save(str(out / "handshake-ok.png"))
            d.reject()
        d.deleteLater()
        report["stream"].append(proof)
        mark(
            "Stream handshake normal pre-edge sampling and CSV"
            if not flag
            else f"Stream handshake {flag}, first violation at 45 ns and pre-edge A/B"
        )
    w.project.options.plusargs = []
    w.close()
    w.deleteLater()
    QTest.qWait(100)
    report["wave_reader"] = _wave_reader_probe(out)
    mark("Dense VCD full and selected intervals, absolute time and X/Z transitions")
    report["ok"] = True
    save_json(results, report)
    return 0
