"""Project-scoped explicit AI excerpts, response navigation and no hidden history."""

from __future__ import annotations
from unittest.mock import patch
from PyQt5.QtGui import QTextCursor
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication, QDialog, QPlainTextEdit
from studio.ai import Profile, payload, capability, ApiError
from studio.context import Clip, Conversation, MAX_KEEP, Sources, scope_identity, attach_text
from studio.findings import findings, Span
from studio.project import Project
from studio.storage import read_source
from studio.ui.context import Dialogue, FileContextDialog
from tests.base import TempCase
from tests.test_ui import GuiCase, until
from tests.mock_api import server


class ContextTests(TempCase):
    def test_scopes_and_reasoning(self):
        p = Profile.default("kimi")
        p.model = "kimi-k3.2-flash"
        p.key = "dummy-value"
        a = scope_identity(None, p)
        self.assertNotIn(p.key, str(a))
        p.level = "medium"
        self.assertEqual(a, scope_identity(None, p))
        self.assertEqual(payload(p, "p")["reasoning_effort"], "medium")
        self.assertEqual(capability(p)[1], ["low", "medium", "high", "xhigh", "max"])
        p.models[p.model] = ["low", "max"]
        self.assertRaises(ApiError, payload, p, "p")
        p.model = "kimi-k3.1-pro"
        self.assertEqual(capability(p)[1], ["low", "high", "max"])
        self.assertNotEqual(a, scope_identity(None, p))
        p = Profile.default("openai")
        p.model = "gpt-6.2-astra"
        p.level = "max"
        self.assertEqual(payload(p, "p")["reasoning"], {"effort": "max"})
        p.protocol = "chat"
        self.assertRaises(ApiError, payload, p, "p")

    def test_line_boundaries(self):
        src = self.write("rtl/计数.v", "// line1\n// line2\n// 行三\n// line4\n")
        other = self.write("comment.txt", "do not disclose")
        p = Project.open(self.root)
        p.files.append(self.write(".verilog-studio/tmp.v", "// secret"))
        catalog = Sources(p)
        piece = catalog.resolve([Clip(src, 2, 3)])
        body = attach_text("question", piece)
        self.assertIn("rtl/计数.v", body)
        self.assertNotIn(str(self.root), body)
        self.assertIn("// line2\n// 行三", body)
        self.assertNotIn("line1", body)
        self.assertNotIn("line4", body)
        self.assertNotIn("line1", repr(piece))
        for clip in (
            Clip(other),
            Clip(p.files[-1]),
            Clip(src, 2, 100),
            Clip(src, 0, 4),
            Clip(src, 5, 5),
            Clip(src, 3, 2),
        ):
            self.assertRaises(ValueError, catalog.resolve, [clip])
        self.assertRaises(ValueError, catalog.resolve, [Clip(src, 2, 4), Clip(src, 1, 2)])
        self.assertRaises(ValueError, catalog.resolve, [Clip(src)] * 13)
        self.assertEqual(len(catalog.resolve([Clip(src, 1, 2), Clip(src, 3, 4)])), 2)

    def test_quote_budget_and_edited_history(self):
        log = Conversation()
        one = log.remember("ask", "example", "私有标记", "答复")
        quote = log.quote(log.follow(one))
        two = log.remember("ask", "example", quote.text + "第二个问题", "回复二", quote)
        self.assertNotIn("私有标记", repr(two))
        self.assertEqual(two.request, "第二个问题")
        full = log.quote(log.follow(two))
        self.assertEqual(full.numbers, (1, 2))
        self.assertEqual(full.text.count("私有标记"), 1)
        # A redacted excerpt must not cause the unredacted parent to reappear.
        three = log.remember("ask", "example", full.text.replace("私有标记", "已遮去") + "复述", "结果", full)
        self.assertEqual(log.follow(three), (3,))
        self.assertNotIn("私有标记", log.quote(log.follow(three)).text)
        for _ in range(20):
            log.remember("ask", "test", "q", "answer")
        self.assertEqual(len(log.items), MAX_KEEP)
        self.assertRaises(ValueError, log.quote, [1])
        big = log.remember("ask", "test", "q", "A" * 61000)
        self.assertRaises(ValueError, log.quote, [big.number])
        self.assertIsNone(log.remember("ask", "test", "q", "x" * 240001))
        log.clear()
        self.assertFalse(log.items)
        self.assertEqual(log.quote(()).text, "")

    def test_navigation_allowlist_and_ambiguity(self):
        a = self.write("a/top.v", "aa\nbb\ncc\ndd")
        b = self.write("b/top.v", "ee\nff\ngg")
        p = Project.open(self.root)
        response = """定位 | 严重 | top.v:2 | 重名文件
定位 | 严重 | a/top.v:1 | 超出范围
定位 | 建议 | ../../../top.v:2 | 工程外
定位 | 建议 | x.v:2 | 无此文件
```
定位 | 重要 | a/top.v:2 | 示例
```
- **定位** | 重要 | `a/top.v:3` | 核对采样
定位 | 重要 | a/top.v:3 | 核对采样
定位 | 未定义 | b/top.v:2 | 非法级别"""
        spans = [Span(a, 2, "bb\ncc\n"), Span(b, 1, "ee\nff")]
        prompt = "bb\ncc\nee\nff"
        out = findings(response, p, spans, prompt)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].resolve(Sources(p)), (a, 3, 1))
        self.assertFalse(findings("定位 | 建议 | a/top.v:3 | 删除后", p, spans, "删掉的片段"))
        a.write_bytes(b"aa\nhello\ncc\ndd")
        self.assertRaises(ValueError, out[0].resolve, Sources(p))


def connect(ai, url):
    ai.profiles.active = "kimi"
    p = ai.profiles.current()
    p.model = "kimi-k3.2-flash"
    p.url = url + "/v1"
    p.key = "vs-test-key"
    p.level = "medium"
    ai.refresh()
    return p


class ContextWindow(GuiCase):
    def test_range_from_unsaved_editor_and_stale(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            connect(ai, url)
            e = next(ed for ed in w.all_editors() if ed.path.name == "tb_pulse_counter.v")
            e.goto(3)
            e.insertPlainText("// unique-visible\n")
            dlg = self.view(FileContextDialog(w, Sources(w.project, w.all_editors()), w.index), 920, 646)
            dlg.opened.setChecked(True)
            dlg.search.setText(e.path.name)
            self.assertEqual(dlg.path, e.path)
            cur = dlg.code.textCursor()
            cur.setPosition(dlg.code.document().findBlockByNumber(2).position())
            cur.setPosition(dlg.code.document().findBlockByNumber(4).position(), QTextCursor.KeepAnchor)
            dlg.code.setTextCursor(cur)
            dlg.use_selection()
            dlg.include()
            self.assertEqual(dlg.chosen, [Clip(e.path, 3, 4)])
            self.assertIn("未保存", dlg.table.item(0, 2).text())
            dlg.include()
            self.assertIn("重叠", dlg.hint.text())
            dlg.show_clip(0, 0)
            dlg.accept()
            ai.clips = tuple(dlg.chosen)
            ai.choose("debug")
            self.assertIn("unique-visible", ai.request.toPlainText())
            self.assertNotIn(str(self.root), ai.request.toPlainText())
            e.goto(3)
            e.insertPlainText("// changed\n")
            ai.send()
            self.assertIn("变化", ai.message.text())
            self.assertIsNone(ai.job)
            self.assertFalse(seen)
            ai.prepare()
            self.assertIn("// changed", ai.request.toPlainText())
            ai.send()
            until(lambda: not ai.job)
            self.assertEqual(len(seen), 1)
            self.assertFalse(ai.clips)
            e.undo()
            e.undo()

    def test_follow_and_replay(self):
        w = self.window()
        w.toggle_ai(True)
        ai = w.ai
        with server() as (url, seen):
            p = connect(ai, url)
            ai.question.setPlainText("特殊追踪词")
            ai.choose("debug")
            ai.request.appendPlainText("手工编辑后")
            sent = ai.request.toPlainText()
            self.assertFalse(seen)
            ai.send()
            until(lambda: not ai.job)
            self.assertEqual(seen[-1][2]["messages"][-1]["content"], sent)
            self.assertEqual(len(ai.dialogue.items), 1)
            self.assertTrue(ai.follow_btn.isEnabled())
            self.assertEqual(ai.dialogue.items[0].request, sent)
            ai.follow_answer()
            ai.question.setPlainText("是否包括复位？")
            ai.prepare()
            second = ai.request.toPlainText()
            self.assertIn("手工编辑后", second)
            self.assertIn("assign dout", second)
            self.assertNotIn("hidden", second)
            ai.send()
            until(lambda: not ai.job)
            self.assertEqual(seen[-1][2]["messages"][-1]["content"], second)
            self.assertEqual(seen[-1][2]["reasoning_effort"], "medium")
            self.assertEqual(ai.dialogue.items[-1].parents, (1,))
            self.assertNotIn("特殊追踪词", read_source(ai.profiles.path))
            self.assertNotIn(p.key, read_source(ai.profiles.path))
            dlg = self.view(Dialogue(w, ai.dialogue, ()), 892, 575)
            dlg.ancestors()
            self.assertEqual(dlg.selected, (1, 2))
            dlg.select([2])
            dlg.accept()
            self.assertEqual(dlg.selected, (2,))
            ai.question.setPlainText("单独问题")
            ai.prepare()
            self.assertNotIn("特殊追踪词", ai.request.toPlainText())
            ai.clear_dialogue()
            self.assertFalse(ai.dialogue.items)
            self.assertFalse(ai.request.toPlainText())
            self.assertFalse(ai.output.toPlainText())

    def test_api_preview_model_and_account_scope(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            p = connect(ai, url)
            ai.choose("debug")
            raw = []

            def inspect():
                d = QApplication.activeModalWidget()
                if isinstance(d, QDialog):
                    raw.extend(x.toPlainText() for x in d.findChildren(QPlainTextEdit))
                    d.reject()

            QTimer.singleShot(30, inspect)
            ai.raw_payload()
            self.assertIn("reasoning_effort", "".join(raw))
            self.assertNotIn(p.key, "".join(raw))
            self.assertFalse(seen)
            ai.send()
            until(lambda: not ai.job)
            self.assertTrue(ai.dialogue.items)
            ai.follow_answer()
            ai.question.setPlainText("再次提问")
            ai.prepare()
            p.key = "other-account"
            ai.send()
            self.assertFalse(ai.job)
            self.assertEqual(len(seen), 1)
            self.assertFalse(ai.dialogue.items or ai.request.toPlainText() or ai.output.toPlainText())
            ai.choose("debug")
            ai.model.setCurrentText("another-model")
            self.assertIsNone(ai.draft)
            ai.choose("debug")
            p.url = url + "/alternative"
            ai.refresh()
            self.assertIsNone(ai.draft)
            self.assertFalse(ai.request.toPlainText())
            self.assertEqual(len(seen), 1)

    def test_response_navigation_and_failure(self):
        w = self.window()
        ai = w.ai
        w.toggle_ai(True)
        with server() as (url, seen):
            connect(ai, url)
            w.current().goto(15)
            ai.choose("debug")
            self.assertIn("目标起始行 1。", ai.request.toPlainText())
            with patch(
                "studio.ui.assistant.Client.answer",
                return_value="定位 | 重要 | pulse_counter.v:23 | 检查边沿\n定位 | 严重 | C:/host.v:2 | 忽略",
            ):
                ai.send()
                until(lambda: not ai.job)
            self.assertEqual(ai.findings.rowCount(), 1)
            self.assertEqual(ai.tabs.indexOf(ai.finding_box), 2)
            ai.jump_finding()
            self.assertEqual(w.current().textCursor().blockNumber(), 22)
            w.current().insertPlainText("// change\n")
            ai.jump_finding()
            self.assertIn("变化", ai.message.text())
            w.current().undo()
            ai.prepare()
            with patch("studio.ui.assistant.Client.answer", side_effect=ApiError("model failed")):
                ai.send()
                until(lambda: not ai.job)
            self.assertEqual(len(ai.dialogue.items), 1)
            self.assertEqual(ai.findings.rowCount(), 0)
            self.assertIn("失败", ai.message.text())
