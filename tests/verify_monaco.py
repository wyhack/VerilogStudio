"""Native Windows integration check; all writes are confined to a disposable demo."""

from __future__ import annotations

import faulthandler
import json
import os
import sys
import time
import traceback
from unittest.mock import patch

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from studio import ROOT
from studio.storage import read_source
from studio.ui.monaco import capture_window
from studio.ui.theme import initialize
from studio.ui.workbench import Studio, example_directory


def wait(test, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        QTest.qWait(25)
        result = test()
        if result:
            return result
    raise AssertionError("Operation timed out")


def snapshot(web):
    web.last_snapshot = None
    assert web.live()
    assert web.send("inspect")
    return wait(lambda: web.last_snapshot, 6)


def wait_for_suggestions(web):
    # WebView2 renders the suggestion rows asynchronously after receiving the
    # command. A visible widget alone can still be empty on a busy machine.
    def ready():
        state = snapshot(web)
        if state["suggest"] and state["choices"]:
            return state

    return wait(ready, 6)


def shot(w, out):
    QTest.qWait(330)
    assert capture_window(w).save(str(out))


def main(out=None, *, build=None):
    faulthandler.enable()
    faulthandler.dump_traceback_later(240, exit=True)
    out = out or ROOT / "outputs/v2/web-native"
    out.mkdir(parents=True, exist_ok=True)
    os.environ["VERILOG_STUDIO_HOME"] = str(out / "profile")
    os.environ.pop("QT_QPA_PLATFORM", None)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    initialize(app)

    def die(kind, value, tb):
        traceback.print_exception(kind, value, tb)
        sys.stderr.flush()
        os._exit(37)

    sys.excepthook = die
    started = time.perf_counter()
    w = Studio(example_directory(True))
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.prefer_monaco = True
    w.resize(1460, 895)
    w.show()
    if w.isMinimized():
        w.showNormal()
    checks = []
    measures = {}

    def check(key, ok):
        print(key, bool(ok), flush=True)
        assert ok, key
        checks.append(key)

    def check_viewport(name, view):
        # The native child is positioned in device pixels. Its CSS viewport
        # must follow the workbench's logical size even with extra Qt scaling.
        wait(view.live)
        QTest.qWait(135)
        seen = snapshot(view)
        layout, viewport = seen["layout"], seen["viewport"]
        record = {"layout": layout, "viewport": viewport, "qt": [view.page.width(), view.page.height()]}
        measures.setdefault("layout", {})[name] = record
        print(name, record, flush=True)
        check(name, min(viewport) > 40 and layout == viewport)
        if hasattr(view.page.api, "vs_webview_scaled_bounds"):
            check(name + "_logical_size", all(abs(a - b) <= 1 for a, b in zip(record["qt"], viewport)))

    try:
        wait(lambda: w.project and w.current(), 20)
        left, right = [g.web for g in w.groups]
        wait(lambda: left.live() or left.failed, 45)
        check("web_ready", left.live() and left.page.isVisible())
        check("native_delivery", left.page.notifications > 0)
        measures["start_seconds"] = round(time.perf_counter() - started, 3)
        e = w.current()
        check("no_duplicate_highlighting", e.highlighter.document() is None and not e.ranges)
        original = e.toPlainText()
        start = snapshot(left)
        print("first", {k: v for k, v in start.items() if k != "text"}, flush=True)
        check("initial_buffer", start["text"] == original and start["language"] == "verilog")
        shot(w, out / "workspace.png")
        print(
            "sizing",
            left.page.geometry(),
            e.geometry(),
            snapshot(left)["layout"],
            e.document().characterCount(),
            flush=True,
        )
        check("correct_size", snapshot(left)["layout"][0] > 400)
        check_viewport("initial_layout", left)
        check("open_deadline_cleared", not left.load_timer.isActive())
        check("workspace_fits", w.screen().availableGeometry().contains(w.frameGeometry()))
        previous_size = w.size()
        w.resize(1180, 762)
        QTest.qWait(450)
        check_viewport("compact_layout", left)
        w.resize(previous_size)
        QTest.qWait(450)
        check_viewport("restored_layout", left)
        # Repeated threshold crossings should only settle on the last size.
        for width in (1060, 1130, 1050, 1140, 1040):
            w.resize(width, 690)
            QTest.qWait(35)
        QTest.qWait(350)
        narrow = snapshot(left)
        check("minimap_narrow", narrow["minimap"] == (narrow["viewport"][0] > 760))
        w.resize(previous_size)
        QTest.qWait(350)
        wide = snapshot(left)
        check("minimap_restored", wide["minimap"] == (wide["viewport"][0] > 760))
        check("resize_keeps_text", narrow["text"] == wide["text"] == original)
        e.goto(2, 1)
        QTest.qWait(150)
        text = "// 新编辑区 🌊\n"
        left.send("type", text=text)
        wait(lambda: "新编辑区" in e.toPlainText())
        snap = snapshot(left)
        check("unicode_change", snap["text"] == e.toPlainText() and e.document().isModified())
        check("save", w.save() and read_source(e.path) == snap["text"])
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("undo", snapshot(left)["text"] == original)
        check("resave", w.save() and read_source(e.path) == original)
        e.goto(2, 1)
        QTest.qWait(100)
        left.send("type", text="// 立即保存 🌊\n")
        check("immediate_save", w.save() and "立即保存 🌊" in read_source(e.path))
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("restore_after_immediate_save", w.save() and read_source(e.path) == original)
        e.goto(3, 1)
        QTest.qWait(100)
        left.send("type", text="// 切换标签前的输入\n")
        w.cycle(1)
        wait(lambda: left.live() and left.current() is not e)
        check("immediate_switch", "切换标签前的输入" in e.toPlainText() and e.document().isModified())
        w.activate_view(e)
        wait(lambda: left.live() and left.current() is e)
        check("return_to_tab", snapshot(left)["text"] == e.toPlainText())
        check_viewport("tab_layout", left)
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("undo_after_switch", snapshot(left)["text"] == original)
        e.goto(4, 1)
        QTest.qWait(105)
        left.action("addCursor")
        QTest.qWait(145)
        check("multiple_cursors", snapshot(left)["cursors"] == 2)
        left.send("type", text="//双")
        wait(lambda: e.toPlainText().count("//双") == 2)
        check("multicursor_input", snapshot(left)["text"] == e.toPlainText())
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("multicursor_undo", snapshot(left)["text"] == original)
        e.goto(8)
        QTest.qWait(125)
        left.action("copyDown")
        wait(lambda: e.toPlainText() != original)
        check("native_edit", e.toPlainText() == snapshot(left)["text"])
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("undo_native_edit", snapshot(left)["text"] == original)
        e.goto(2, 4)
        QTest.qWait(150)
        for ch in "count_n7":
            assert left.send("type", text=ch)
            assert w.flush_editor()
        check("typed_word", "count_n7" in e.toPlainText())
        left.send("shortcut", code="KeyZ", ctrl=True)
        wait(lambda: left.live() and not left.dirty and e.toPlainText() == original)
        check("one_word_undo", snapshot(left)["text"] == original)
        left.send("shortcut", code="KeyY", ctrl=True)
        wait(lambda: left.live() and not left.dirty and "count_n7" in e.toPlainText())
        check("one_word_redo", snapshot(left)["text"] == e.toPlainText())
        left.action("find")
        wait(lambda: snapshot(left)["searchFocus"], 5)
        left.send("shortcut", code="KeyZ", ctrl=True, target="active")
        QTest.qWait(150)
        check("find_undo_isolated", "count_n7" in e.toPlainText())
        left.send("action", name="closeFindWidget")
        wait(lambda: not snapshot(left)["search"])
        e.undo()
        wait(lambda: left.live() and not left.dirty)
        check("clean_undo", snapshot(left)["text"] == original)
        twin = w.split_current()
        wait(lambda: right.live() or right.failed, 40)
        check("split", right.live() and snapshot(right)["text"] == original)
        twin.goto(12)
        QTest.qWait(150)
        right.send("type", text="// 测试同步\n")
        wait(lambda: "测试同步" in e.toPlainText() and left.live() and not left.dirty)
        check("sync", snapshot(left)["text"] == snapshot(right)["text"] == e.toPlainText())
        e.undo()
        wait(lambda: all(g.web.live() and not g.web.dirty for g in w.groups))
        check("sync_undo", snapshot(right)["text"] == original == snapshot(left)["text"])
        w.focus_group(0)
        w.cycle(1)
        wait(lambda: left.live() and left.current() is w.groups[0].currentWidget())
        check(
            "different_files",
            left.current().path != right.current().path
            and snapshot(left)["text"] == w.current().toPlainText(),
        )
        shot(w, out / "split.png")
        check_viewport("left_layout", left)
        check_viewport("right_layout", right)
        w.join_groups()
        wait(left.live)
        w.switch_engine()
        check("fallback", not left.live() and w.current().isVisible() and w.current().updatesEnabled())
        check("classic_renderer", w.current().highlighter.document() is w.current().document())
        old = w.current()
        old.insertPlainText("// 切换测试\n")
        w.switch_engine()
        wait(left.live, 30)
        check("switch_back", snapshot(left)["text"] == old.toPlainText())
        old.undo()
        wait(lambda: left.live() and not left.dirty)
        check("reactivate_renderer", w.current().highlighter.document() is None)
        bench = w.current()
        source = bench.toPlainText()
        target = source.index(".count  (count")
        name_start = len(source[: target + 1].encode("utf-16-le")) // 2
        bench.replace_range(name_start, name_start + 5, "")
        wait(lambda: left.live() and not left.dirty)
        QTest.qWait(200)
        start = time.perf_counter()
        check("named_request", left.action("suggest"))
        options = wait_for_suggestions(left)
        measures["port_suggestions_ms"] = round((time.perf_counter() - start) * 1000, 1)
        print("suggest", options["suggest"], options["choices"][:4], flush=True)
        shot(w, out / "completion.png")
        check(
            "port_menu",
            options["suggest"]
            and any("count" in row and row.count("[2:0]") == 1 for row in options["choices"]),
        )
        check("skip_connected", not any("rst_n" in row or "enable" in row for row in options["choices"]))
        left.send("action", name="acceptSelectedSuggestion")
        wait(lambda: bench.toPlainText() == source, 6)
        check("preserve_expression", snapshot(left)["text"] == source)
        bench.undo()
        bench.undo()
        wait(lambda: left.live() and not left.dirty)
        check("completion_undo", snapshot(left)["text"] == source)
        bench.goto(21, 12)
        QTest.qWait(180)
        print(
            "cursor",
            bench.textCursor().position(),
            snapshot(left)["position"],
            bench.word_here(),
            w.index.definition("count", bench.path, 21, 12),
            getattr(bench._buffer, "index_stale", None),
            flush=True,
        )
        check("f12_ready", bench.word_here() == "count" and "F12" in left.shortcuts)
        left.send("shortcut", code="F12")
        QTest.qWait(300)
        print(
            "f12",
            w.current().path.name,
            w.current().textCursor().blockNumber() + 1,
            w.state_text.text(),
            flush=True,
        )
        wait(lambda: left.live() and w.current().path == e.path, 8)
        check("linked_port_definition", w.current().textCursor().blockNumber() == 9)
        w.back()
        wait(lambda: left.live() and w.current().path == bench.path)
        check("return_from_definition", snapshot(left)["text"] == source)
        left.action("find")
        check("find", wait(lambda: snapshot(left)["search"], 5))
        left.send("action", name="closeFindWidget")
        check("close_find", wait(lambda: not snapshot(left)["search"], 5))
        # Exercise a real, unsaved module header and an existing parameter override.
        # A completion must not erase the right-hand side or silently write to disk.
        dut = w.open_file(e.path)
        wait(lambda: left.live() and left.current() is dut)
        head = original.index("(", original.index("module pulse_counter"))
        offset = len(original[:head].encode("utf-16-le")) // 2
        dut.replace_range(offset, offset, " #(\n    parameter RESET_CARRY = 1'b0  // 复位时的进位电平\n)")
        w.inspect_now(dut)
        check("unsaved_declaration", "RESET_CARRY" in w.index.unit("pulse_counter").parameters)
        w.activate_view(bench)
        wait(lambda: left.live() and left.current() is bench)
        head = source.index(" u_pulse_counter(")
        offset = len(source[:head].encode("utf-16-le")) // 2
        before_args = " #(\n        ."
        after_args = "            (1'b0)\n    )\n    "
        bench.replace_range(offset, offset + 1, before_args + after_args)
        bench.goto(18, 10)
        wait(
            lambda: left.live() and not left.dirty and snapshot(left)["position"] == offset + len(before_args)
        )
        w.inspect_now(bench)
        wait(lambda: snapshot(left)["markers"] > 0)
        check(
            "incomplete_binding_diagnostic", any(i.path == bench.path and i.kind == "错误" for i in w.issues)
        )
        start = time.perf_counter()
        check("parameter_request", left.action("suggest"))
        choices = wait_for_suggestions(left)["choices"]
        measures["parameter_suggestions_ms"] = round((time.perf_counter() - start) * 1000, 1)
        check("parameter_menu", any("RESET_CARRY" in row and "1'b0" in row for row in choices))
        shot(w, out / "parameters.png")
        check_viewport("parameters_layout", left)
        left.send("action", name="acceptSelectedSuggestion")
        expected = source[:head] + before_args + "RESET_CARRY" + after_args + source[head + 1 :]
        wait(lambda: bench.toPlainText() == expected)
        w.inspect_now(bench)
        wait(lambda: snapshot(left)["markers"] == 0)
        check("parameter_actual_unchanged", snapshot(left)["text"] == expected)
        check("no_implicit_write", read_source(bench.path) == source and read_source(dut.path) == original)
        bench.undo()
        bench.undo()
        dut.undo()
        w.inspect_now(dut)
        w.inspect_now(bench)
        wait(lambda: left.live() and not left.dirty)
        check("parameter_undo", snapshot(left)["text"] == source and dut.toPlainText() == original)
        scale = w.project.root / "test_scale.v"
        n = 50000
        data = (
            "module wide_bus(\n"
            "    input  wire [49999:0] lane_in,   // 0～49999（含），共 50000 路，每路 1 位，合计 50000 位\n"
            "    output wire [49999:0] lane_out   // 0～49999（含），共 50000 路，每路 1 位，合计 50000 位\n"
            ");\n\n\n    // 各通道独立直通\n"
            + "".join(f"    assign lane_out[{i}] = lane_in[{i}];\n" for i in range(n))
            + "\n\nendmodule\n"
        )
        scale.write_bytes(data.encode())
        opened = time.perf_counter()
        wide = w.open_file(scale)
        wait(lambda: left.live() and left.current() is wide, 45)
        measures["large_file"] = {
            "lines": data.count("\n"),
            "bytes": scale.stat().st_size,
            "open_seconds": round(time.perf_counter() - opened, 3),
        }
        check("large_buffer", snapshot(left)["text"] == data)
        wide.goto(n + 9, 1)
        QTest.qWait(220)
        edited = time.perf_counter()
        left.send("type", text="// 大文件输入测试 🌊\n")
        check("large_edit", w.flush_editor() and "大文件输入测试" in wide.toPlainText()[-60:])
        measures["large_file"]["edit_sync_seconds"] = round(time.perf_counter() - edited, 3)
        check("large_text_after_edit", snapshot(left)["text"] == wide.toPlainText())
        wide.undo()
        wait(lambda: left.live() and not left.dirty, 40)
        check("large_undo", snapshot(left)["text"] == data)
        check("large_close", w.close_view(wide))
        unicode_file = w.project.root / "空白字符 测试.svh"
        original = "// 波形 🌊\u00a0信号\u2028A\u2029B\r\n// end"
        unicode_file.write_bytes(original.encode("utf-8-sig"))
        whitespace = w.open_file(unicode_file)
        wait(lambda: left.live() and left.current() is whitespace)
        normalized = original.replace("\r\n", "\n")
        check("literal_read", snapshot(left)["text"] == whitespace.toPlainText() == normalized)
        whitespace.goto(2, 7)
        wait(lambda: snapshot(left)["position"] == whitespace.document().characterCount() - 1)
        insert = "\u00a0\u2029\u2028尾"
        check("literal_edit", left.send("type", text=insert))
        check("literal_save", w.save() and unicode_file.read_bytes() == (original + insert).encode("utf-8-sig"))
        check("literal_model", snapshot(left)["text"] == normalized + insert)
        whitespace.undo()
        wait(lambda: left.live() and not left.dirty)
        check("literal_undo", w.save() and unicode_file.read_bytes() == original.encode("utf-8-sig"))
        check("literal_restore", snapshot(left)["text"] == normalized)
        check("literal_close", w.close_view(whitespace))
        wait(lambda: left.live() and left.current() is w.current())
        mixed_file = w.project.root / "混合行尾.svh"
        mixed_raw = "// 起点\r\n// 甲\n// 乙\r\n// end"
        mixed_file.write_bytes(mixed_raw.encode("utf8"))
        mix = w.open_file(mixed_file)
        wait(lambda: left.live() and left.current() is mix)
        check("mixed_status", "混合" in w.codec.text() and "CRLF" in w.codec.text())
        mix.goto(1, 1)
        wait(lambda: snapshot(left)["position"] == 0)
        left.send("type", text="// 头部\n")
        check("mixed_save", w.save() and mixed_file.read_bytes() == ("// 头部\r\n" + mixed_raw).encode())
        mix.undo()
        wait(lambda: left.live() and not left.dirty)
        check("mixed_restore", w.save() and mixed_file.read_bytes() == mixed_raw.encode())
        check("mixed_close", w.close_view(mix))
        wait(lambda: left.live() and left.current() is w.current())
        legacy = w.project.root / "旧编码 测试.vh"
        prefix = "// 旧工程头文件\r\n"
        legacy.write_bytes((prefix + "// 中文").encode("gb18030"))
        restored = w.open_file(legacy)
        wait(lambda: left.live() and left.current() is restored)
        restored.goto(2, 6)
        QTest.qWait(175)
        check("legacy_read", snapshot(left)["text"] == "// 旧工程头文件\n// 中文")
        left.send("type", text="修改")
        check("legacy_save", w.save() and legacy.read_bytes() == (prefix + "// 中文修改").encode("gb18030"))
        restored.undo()
        wait(lambda: left.live() and not left.dirty)
        check("legacy_restore", w.save() and legacy.read_bytes() == (prefix + "// 中文").encode("gb18030"))
        check("legacy_close", w.close_view(restored))
        wait(lambda: left.live() and left.current() is w.current())
        # The shared document and the Windows file must both reflect a failed save.
        # Use a real reader handle and the Windows save path, suppressing only the dialog.
        special = w.project.root / "中文与空格 头文件.svh"
        raw = "// 🧭 基准\r\n// 保留结尾空行\r\n"
        bom = b"\xfe\xff"
        special.write_bytes(bom + raw.encode("utf-16-be"))
        special_ed = w.open_file(special)
        wait(lambda: left.live() and left.current() is special_ed)
        check("svh_language", snapshot(left)["language"] == "systemverilog")
        special_ed.goto(2, 4)
        wait(lambda: snapshot(left)["position"] == special_ed.textCursor().position())
        addition = "草稿🎯 "
        updated = raw.replace("保留", addition + "保留")
        left.send("type", text=addition)
        with special.open("rb") as reader, patch.object(w, "warn") as warning:
            saved = w.save()
            check("blocked_save", not saved and warning.called and "占用" in str(warning.call_args))
            check("blocked_save_original", reader.read() == bom + raw.encode("utf-16-be"))
        check(
            "blocked_save_draft",
            special_ed.document().isModified() and snapshot(left)["text"] == updated.replace("\r\n", "\n"),
        )
        check("save_when_released", w.save() and special.read_bytes() == bom + updated.encode("utf-16-be"))
        check("utf16_saved", not special_ed.document().isModified())
        special_ed.undo()
        wait(lambda: left.live() and not left.dirty)
        check("utf16_restore", w.save() and special.read_bytes() == bom + raw.encode("utf-16-be"))
        check("utf16_close", w.close_view(special_ed))
        wait(lambda: left.live() and left.current() is w.current())
        # Exercise the same failure signal as a WebView2 runtime becoming unavailable.
        # Only edits acknowledged by the shared document can survive a renderer failure.
        active = w.current()
        before = active.toPlainText()
        disk = active.path.read_bytes()
        active.goto(1, 1)
        wait(lambda: snapshot(left)["position"] == 0)
        left.send("type", text="// 恢复中文草稿 🌊\n")
        check("fallback_pending_draft", w.flush_editor() and active.document().isModified())
        draft = active.toPlainText()
        check("fallback_draft_exact", draft == "// 恢复中文草稿 🌊\n" + before)
        left.page.failed.emit("测试编辑器不可用")
        wait(lambda: not left.live() and active.updatesEnabled())
        check(
            "automatic_classic_fallback",
            w.engine_label.text() == "经典编辑" and active.highlighter.document() is active.document(),
        )
        check(
            "automatic_fallback_keeps_draft",
            active.toPlainText() == draft and active.path.read_bytes() == disk,
        )
        w.switch_engine()
        wait(left.live, 45)
        check("restart_unsaved", snapshot(left)["text"] == draft and active.document().isModified())
        active.undo()
        wait(lambda: left.live() and not left.dirty)
        check("restart_undo", snapshot(left)["text"] == before and active.path.read_bytes() == disk)
        check("no_errors", not left.errors and not right.errors and not left.failed and not right.failed)
        print(measures, flush=True)
        print("PASS", flush=True)
    finally:
        info = [
            {
                "live": g.web.live(),
                "failure": g.web.failed,
                "errors": g.web.errors,
                "active": g.currentWidget().path.name if g.count() else None,
            }
            for g in w.groups
        ]
        print(info, flush=True)
        (out / "integrated.json").write_text(
            json.dumps(
                {"checks": checks, "info": info, "measurements": measures, "build": build},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf8",
        )
        for ed in w.all_editors():
            ed.document().setModified(False)
        w.close()
        QTest.qWait(125)
        faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
