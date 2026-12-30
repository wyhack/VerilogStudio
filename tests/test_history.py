"""Exercise conflict resolution, recovery, retention and separate Windows sessions."""

import os
import subprocess
import sys
from unittest.mock import patch
import zlib

from tests.base import TempCase
from tests.test_ui import GuiCase, until
from studio import ROOT
from studio.history import History, merge_text, preview_diff
from studio.storage import Document, read_source, ChangedOnDisk
from studio.ui.history import MergeDialog, VersionDialog
from studio.ui.workbench import Studio
from PyQt5.QtWidgets import QApplication, QMessageBox
from PyQt5.QtCore import QTimer


class Versions(TempCase):
    def test_disjoint_and_conflicts(self):
        original = "1\n2\n3\n4\n"
        self.assertEqual(merge_text(original, "1\n3\n4\n", "1\n2\nx\n4\n").resolve(), "1\nx\n4\n")
        self.assertEqual(merge_text(original, "1\n2\nz\n3\n4\n", "1\n2\nq\n4\n").resolve(), "1\n2\nz\nq\n4\n")
        result = merge_text(original, "q\n2\n3\nA\n", "x\n2\n3\nB\n")
        self.assertEqual([s.line for s in result.conflicts], [1, 4])
        with self.assertRaises(ValueError):
            result.resolve(["1"])
        self.assertEqual(result.resolve(["first\n", "last"]), "first\n2\n3\nlast")
        self.assertEqual(merge_text(original, original, original).resolve(), original)
        self.assertEqual(merge_text("", "foo", "bar").conflicts[0].base, "")
        self.assertEqual(
            merge_text(original, "x\n" + original, "y\n" + original).resolve(["a\n"]), "a\n" + original
        )
        self.assertEqual(merge_text(original, "1\n4\n", "1\n2\n5\n6\n").resolve(["joined\n"]), "1\njoined\n")
        self.assertIn("换行", preview_diff("a\n", "a"))

    def test_retention_and_multiwindow(self):
        a, b = History("one", self.root), History("two", self.root)
        p = self.write("文本.v", "// 测试\n")
        doc = Document.load(p)
        for j in range(40):
            a.remember(self.root, p, str(j))
        a.remember(self.root, p, "39")
        self.assertEqual(len(b.records(p)), 32)
        a.draft(self.root, doc, "v1\n")
        b.draft(self.root, doc, "v2")
        stale = b.records(drafts=True)[0]
        a.draft(self.root, doc, "v3")
        self.assertRaises(ValueError, b.read, stale)
        a.clear_versions()
        b.forget(stale)
        self.assertEqual(b.records(p), [])
        self.assertEqual(b.read(b.records(drafts=True)[0]), (doc.text, "v3"))
        a.end()
        self.assertFalse(b.records(drafts=True))
        self.assertEqual(a.read(a.records(drafts=True)[0])[1], "v2")
        b.draft(self.root, doc, doc.text)
        self.assertFalse(a.records(drafts=True))

    def test_corruption(self):
        h = History("one", self.root)
        p = self.write("a.v", "abc")
        h.remember(self.root, p, "hello")
        with h.open() as db:
            db.execute("UPDATE edits SET body=?", (zlib.compress(b"hello")[:-1],))
        with self.assertRaises(ValueError):
            h.read(h.records(p)[0])

    def test_commit_race(self):
        p = self.write("a.v", "first")
        d = Document.load(p)

        def swapped(path):
            p.write_bytes(b"other")
            return "different"

        with patch("studio.storage.file_digest", side_effect=swapped):
            self.assertRaises(ChangedOnDisk, d.save, "ours")
        self.assertEqual(p.read_bytes(), b"other")
        self.assertFalse(list(self.root.glob(".vs-*")))


class RecoveryUI(GuiCase):
    def test_save_and_restore(self):
        w = self.window()
        e = w.current()
        before = e.toPlainText()
        e.insertPlainText("// 本地修改\n")
        w.sync_drafts()
        self.assertTrue(History("someone").records(drafts=True))
        self.assertTrue(w.save(e))
        self.assertFalse(History("someone").records(drafts=True))
        saved = read_source(e.path)

        def apply():
            d = QApplication.activeModalWidget()
            d.accept() if isinstance(d, VersionDialog) else d.reject()

        QTimer.singleShot(50, apply)
        w.restore_history()
        self.assertEqual(before, e.toPlainText())
        self.assertTrue(e.document().isModified())
        self.assertEqual(saved, read_source(e.path))
        e.undo()
        self.assertEqual(saved, e.toPlainText())
        self.assertFalse(e.document().isModified())

    def test_active_owner_and_draft_discard(self):
        w = self.window()
        e = w.current()
        e.insertPlainText("// 新的草稿\n")
        until(lambda: History("other").records(drafts=True))
        other = self.view(Studio(w.project.root))
        until(lambda: other.project)
        self.assertFalse(other.recoverable())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
            w.close_tab()
        self.assertFalse(History("other").records(drafts=True))

    def test_real_exit_and_reopen(self):
        p = self.write("crash/设计.sv", "// 原文\nmodule demo;\nendmodule\n")
        script = """
from studio.ui.workbench import Studio
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
import os,sys
app=QApplication([])
w=Studio(sys.argv[1])
w.show()
for _ in range(300):
    QTest.qWait(20)
    if w.current():
        break
e=w.current()
e.insertPlainText('// 尚未保存 🔧\\\\n'.replace('\\\\n',chr(10)))
QTest.qWait(1350)
for _ in range(500):
    if not w.draft_task:
        break
    QTest.qWait(10)
os._exit(27)
"""
        cp = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script, str(p)],
            cwd=ROOT,
            capture_output=True,
            timeout=75,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        )
        self.assertEqual(cp.returncode, 27, cp.stderr[-1200:])
        self.assertNotIn("尚未保存", read_source(p))
        w = self.view(Studio(p))
        until(lambda: w.project and w.current())
        self.assertEqual(len(w.recoverable()), 1)
        self.assertTrue(w.recovery_badge.isVisible())
        QTimer.singleShot(40, lambda: QApplication.activeModalWidget().accept())
        w.restore_history(True)
        self.assertIn("尚未保存 🔧", w.current().toPlainText())
        self.assertNotIn("尚未保存", read_source(p))
        self.assertFalse(w.recoverable())
        self.assertTrue(w.current().document().isModified())
        self.assertTrue(w.save())
        self.assertIn("尚未保存 🔧", read_source(p))

    def test_external_merge_and_cancel(self):
        w = self.window()
        ed = w.current()
        base = ed.toPlainText()
        ed.insertPlainText("// 新添\n")
        changed = base.replace("脉冲计数器", "计数模块")
        ed.path.write_bytes(changed.replace("\n", "\r\n").encode("utf-8-sig"))
        w.check_external()
        self.assertTrue(w.disk_badge.isVisible())
        QTimer.singleShot(40, lambda: QApplication.activeModalWidget().reject())
        self.assertFalse(w.save())
        self.assertEqual(read_source(ed.path), changed)
        QTimer.singleShot(40, lambda: QApplication.activeModalWidget().accept())
        self.assertTrue(w.save())
        self.assertEqual(read_source(ed.path), "// 新添\n" + changed)
        self.assertTrue(ed.path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", ed.path.read_bytes())
        self.assertFalse(w.disk_badge.isVisible())

    def test_hunk_buttons(self):
        d = self.view(MergeDialog(None, "signals.sv", "same\n2\n3\n", "A\n2\nC\n", "B\n2\nD\n"))
        self.assertFalse(d.apply.isEnabled())
        d.decide("theirs")
        self.assertFalse(d.apply.isEnabled())
        d.custom.setPlainText("E\n")
        d.decide("manual")
        self.assertTrue(d.apply.isEnabled())
        self.assertEqual(d.output, "B\n2\nE\n")
        self.assertEqual(d.final.toPlainText(), d.output)
        self.assertEqual(d.tabs.currentIndex(), d.preview_index)
