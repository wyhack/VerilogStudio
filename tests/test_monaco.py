"""Editor/host consistency without launching the external runtime."""

import time
from unittest.mock import patch
from tests.test_ui import GuiCase
from studio.storage import Document
from studio.ui.editor import Editor
from studio.ui.monaco import Channel, apply_edits, validate_edits, word_data, language
from studio.hdl import Issue


class Edits(GuiCase):
    def editor(self, s=""):
        return self.view(Editor(Document.load(self.write("edit.sv", s)), web_mode=True))

    def test_only_current_open_acknowledgement_cancels_timeout(self):
        win = self.window()
        web = win.editors.web
        editor = win.current()
        timer = web.load_timer
        for seq in range(1, 51):
            web.channel = Channel(editor, seq, size=editor.document().characterCount() - 1)
            timer.start()
            ack = dict(kind="opened", id=editor.view_id, epoch=seq - 1, size=web.channel.size)
            web.on_message(ack)
            self.assertTrue(web.channel.waiting and timer.isActive())
            web.on_message(dict(ack, epoch=seq))
            self.assertFalse(web.channel.waiting or timer.isActive())
            self.assertIs(timer, web.load_timer)
        timer.start()
        web.reset_view()
        self.assertFalse(timer.isActive())
        self.assertTrue(editor.updatesEnabled())

    def test_split_symbol_lists_refresh_independently(self):
        e = self.editor()
        other = self.view(Editor(e.source, shared=e))
        for ed in (e, other):
            ed.set_symbols(["before"], ["data"])
        for ed in (other, e):
            ed.set_symbols(["after"], ["data"])
            values = ed.completion_model.stringList()
            self.assertNotIn("before", values)
            self.assertIn("after", values)
            self.assertIn("data", values)

    def test_module_hints_follow_port_renames_and_project_switch(self):
        from studio.hdl import FileInfo, Index, Module, Port
        from studio.project import Project

        e = self.editor()
        for tag in ("alpha", "beta"):
            project = Project(self.root / tag)
            path = project.root / "sample.v"
            project.files.append(path)
            index = Index(project)
            for name in (tag, tag + "_out"):
                port = Port(name, "output", "", False, 1)
                index.files[path] = FileInfo([Module("sample", path, 1, 4, ports=[port])])
                index.rebuild()
                self.assertIsNone(index.module_hints)
                first = word_data(e, index, [])
                self.assertEqual(first["hover"]["sample"], f"module sample ({name});")
                catalog = index.module_hints
                second = word_data(e, index, [Issue("错误", e.path, 1, "changed")])
                self.assertIs(index.module_hints, catalog)
                self.assertEqual(first["hover"], second["hover"])
                self.assertEqual(len(second["markers"]), 1)
                self.assertFalse(first["markers"])

    def test_utf16_surrogate_and_crlf(self):
        e = self.editor("中文 🌊\nalpha")
        apply_edits(e, [[[6, 5, "beta\r\nz"]]], 12)
        self.assertEqual(e.toPlainText(), "中文 🌊\nbeta\nz")
        apply_edits(e, [[[3, 2, "测试"]]], 12)
        self.assertEqual(e.toPlainText(), "中文 测试\nbeta\nz")
        e.undo()
        e.undo()
        self.assertEqual(e.toPlainText(), "中文 🌊\nalpha")
        self.assertFalse(e.document().isModified())

    def test_literal_whitespace_preserves_source_bytes(self):
        source = '// 采集 🌊\u00a0启动\r\n// A\u2028B\u2029C\r\n// end'
        e = self.editor(source)
        previous = source.replace("\r\n", "\n")
        self.assertEqual(e.toPlainText(), previous)
        self.assertFalse(e.document().isUndoAvailable())
        offset = e.document().characterCount() - 1
        insert = " \u2029\u2028\u00a0🌊"
        apply_edits(e, [[[offset, 0, insert]]], offset + len(insert.encode("utf-16-le")) // 2)
        self.assertEqual(e.toPlainText(), previous + insert)
        e.source.save(e.toPlainText())
        self.assertEqual(e.path.read_bytes(), (source + insert).encode())
        e.undo()
        self.assertEqual(e.toPlainText(), previous)
        e.source.save(e.toPlainText())
        self.assertEqual(e.path.read_bytes(), source.encode())
        e.redo()
        self.assertEqual(e.toPlainText(), previous + insert)

    def test_literal_whitespace_survives_shared_edit_and_paste(self):
        from PyQt5.QtCore import QMimeData

        e = self.editor("")
        other = self.view(Editor(e.source, shared=e))
        contents = "// 🌊\u2029A\u2028\u00a0\n// 中文\u2029\u2029尾"
        mime = QMimeData()
        mime.setText(contents)
        other.insertFromMimeData(mime)
        self.assertEqual(e.toPlainText(), contents)
        e.selectAll()
        self.assertEqual(e.createMimeDataFromSelection().text(), contents)
        other.replace_range(0, 2, "##")
        self.assertEqual(e.toPlainText(), "##" + contents[2:])
        other.undo()
        e.undo()
        self.assertEqual(e.toPlainText(), "")
        e.setPlainText(contents)
        self.assertEqual(other.toPlainText(), contents)
        self.assertFalse(e.document().isModified())
        self.assertFalse(e.document().isUndoAvailable())

    def test_mixed_line_endings_after_insert_and_undo(self):
        raw = "// 开始\r\n// 第二行\n// 末尾\r// tail\r\n"
        e = self.editor(raw)
        self.assertTrue(e.source.endings)
        e.replace_range(0, 0, "// new\n")
        e.source.save(e.toPlainText())
        self.assertEqual(e.path.read_bytes(), ("// new\r\n" + raw).encode())
        e.undo()
        e.source.save(e.toPlainText())
        self.assertEqual(e.path.read_bytes(), raw.encode())
        self.assertEqual(e.source.disk_text(e.toPlainText().replace("tail", "x")), raw.replace("tail", "x"))

    def test_mixed_line_endings_safe_for_empty_lines(self):
        e = self.editor("one\rtwo\nthree")
        e.source.save("one\n\nthree")
        self.assertEqual(Document.load(e.path).text, "one\n\nthree")
        committed = e.path.read_bytes()
        before = e.source.saved_hash, e.source.endings, e.source.text
        with patch("studio.storage.atomic_write", side_effect=PermissionError()):
            self.assertRaises(PermissionError, e.source.save, "one\nmore\nthan\nthree\n")
        self.assertEqual(before, (e.source.saved_hash, e.source.endings, e.source.text))
        self.assertEqual(e.path.read_bytes(), committed)

    def test_mixed_line_endings_multiple_changes(self):
        d = Document.load(self.write("mixed.sv", "one\rtwo\nthree\r\nfour\nfive\n", "utf-16"))
        update = "one\nextra\ntwo\nthree\nfour\nmore\nfive\n"
        d.save(update)
        self.assertEqual(d.path.read_bytes().decode("utf-16"), "one\rextra\ntwo\nthree\r\nfour\nmore\nfive\n")
        self.assertEqual(Document.load(d.path).text, update)

    def test_save_as_mixed_utf16_preserves_layout_and_original(self):
        w = self.window()
        raw = "// 旧文件\u00a0头部\r\n// 分段\u2029说明\n// 不换行"
        src = w.project.root / "原始 文件.svh"
        src.write_bytes(raw.encode("utf-16"))
        ed = w.open_file(src)
        ed.replace_range(0, 0, "// 插入\n")
        dst = w.project.root / "新建 文件.svh"
        with patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(dst), "")):
            self.assertTrue(w.save_as(ed))
        self.assertEqual(src.read_bytes(), raw.encode("utf-16"))
        self.assertEqual(dst.read_bytes(), ("// 插入\r\n" + raw).encode("utf-8"))
        self.assertEqual(w.current().path, dst)
        self.assertEqual(w.current().toPlainText(), Document.load(dst).text)
        # Replacing an existing destination uses the source's line layout.
        second = w.project.root / "旧版 文件.svh"
        second.write_bytes(b"// old\n")
        with patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(second), "")):
            self.assertTrue(w.save_as())
        self.assertEqual(second.read_bytes(), dst.read_bytes())

    def test_save_as_detects_an_external_change_after_review(self):
        w = self.window()
        ed = w.current()
        original = ed.path.read_bytes()
        ed.replace_range(0, 0, "// 未保存\n")
        dst = w.project.root / "并发 文件.svh"
        dst.write_bytes(b"// old\n")

        def conflict(*args):
            dst.write_bytes(b"// edited externally\n")
            return True

        with (
            patch("studio.ui.files.QFileDialog.getSaveFileName", return_value=(str(dst), "")),
            patch.object(w, "before_write", side_effect=conflict),
            patch.object(w, "warn") as notice,
        ):
            self.assertFalse(w.save_as(ed))
            self.assertTrue(notice.called)
        self.assertEqual(dst.read_bytes(), b"// edited externally\n")
        self.assertEqual(ed.path.read_bytes(), original)
        self.assertTrue(ed.document().isModified())
        self.assertTrue(ed.toPlainText().startswith("// 未保存\n"))

    def test_atomic_validation(self):
        e = self.editor("abcde")
        for inputs, size in (
            ([[[0, 5, ""]], [[1, 0, "X"]]], 1),
            ([[[0, 3, "A"], [2, 1, "B"]]], 3),
            ([[[9, 1, "X"]]], 5),
            ([[[0, 0, 3]]], 6),
            ([[[True, 0, "x"]]], 6),
            ([[[0, 0, "hello"]]], 4),
            ([], 5),
            ([[]], 5),
            ("bad", 1),
        ):
            with self.subTest(inputs=inputs):
                self.assertRaises(ValueError, apply_edits, e, inputs, size)
                self.assertEqual(e.toPlainText(), "abcde")
                self.assertFalse(e.document().isModified())
        self.assertRaises(ValueError, validate_edits, [[1, 1, ""]], 2, 3)

    def test_multicursor_and_whole_word_undo(self):
        e = self.editor("a\nb")
        c = Channel(e, 1)
        apply_edits(e, [[[0, 0, "//"], [2, 0, "//"]]], 7, c)
        self.assertEqual(e.toPlainText(), "//a\n//b")
        for n, s in enumerate("in_0"):
            apply_edits(e, [[[7 + n, 0, s]]], 8 + n, c)
        self.assertEqual(e.toPlainText(), "//a\n//bin_0")
        e.undo()
        self.assertEqual(e.toPlainText(), "//a\n//b")
        e.undo()
        self.assertEqual(e.toPlainText(), "a\nb")
        e.redo()
        e.redo()
        self.assertEqual(e.toPlainText(), "//a\n//bin_0")

    def test_save_undo_boundaries(self):
        e = self.editor()
        c = Channel(e, 2)
        apply_edits(e, [[[0, 0, "a"]]], 1, c)
        e.document().setModified(False)
        apply_edits(e, [[[1, 0, "b"]]], 2, c)
        e.undo()
        self.assertEqual(e.toPlainText(), "a")
        self.assertFalse(e.document().isModified())
        e.redo()
        c.typing = (2, e.document().revision(), time.monotonic() - 10)
        apply_edits(e, [[[2, 0, "c"]]], 3, c)
        e.undo()
        self.assertEqual(e.toPlainText(), "ab")

    def test_native_renderer_restoration(self):
        e = self.editor("module blank;\n\n\nendmodule\n")
        self.assertIsNone(e.highlighter.document())
        original = e.toPlainText()
        for _ in range(3):
            e.use_renderer(False)
            self.assertIs(e.document(), e.highlighter.document())
            self.assertIn(0, e.ranges)
            e.use_renderer(True)
            self.assertIsNone(e.highlighter.document())
            self.assertFalse(e.ranges)
            self.assertFalse(e.document().isModified())
            self.assertEqual(e.toPlainText(), original)
        self.assertEqual(language(e), "systemverilog")

    def test_ordinary_projects_keep_consistent_links(self):
        w = self.window()
        tb = w.open_file(w.project.root / "sim/tb_pulse_counter.v")
        tb.goto(21, 12)
        w.index.files[tb.path].modules[0].links = []
        tb._buffer.index_stale = True
        w.definition()
        self.assertEqual(w.current().path.name, "pulse_counter.v")
        self.assertEqual(w.current().textCursor().blockNumber(), 9)
        self.assertFalse(tb._buffer.index_stale)
        meta = word_data(
            w.current(), w.index, [Issue("错误", w.current().path, 10, "A"), Issue("警告", tb.path, 2, "B")]
        )
        self.assertEqual(len(meta["markers"]), 1)
        self.assertEqual(meta["hover"]["count"].count("[2:0]"), 1)

    def test_failed_sync_prevents_save_or_close(self):
        w = self.window()
        e = w.current()
        saved = e.path.read_bytes()
        e.insertPlainText("// 未同步\n")
        with patch.object(w.groups[0].web, "flush", return_value=False):
            self.assertFalse(w.save())
            self.assertFalse(w.save_all())
            self.assertFalse(w.safe_to_leave())
            self.assertFalse(w.close_view(e))
            self.assertFalse(w.close())
            self.assertIs(w.current(), e)
            self.assertTrue(w.isVisible())
        self.assertEqual(e.path.read_bytes(), saved)
        self.assertTrue(e.document().isModified())
