"""Software labels can change language. Data, HDL and interactive state must not."""

from __future__ import annotations

import ast
import re
from string import Formatter
from unittest.mock import patch

from studio import ROOT, i18n
from studio.english import MESSAGES
from studio.findings import Span, findings
from studio.marks import decode
from studio.project import Project
from studio.storage import app_home
from tests.base import TempCase
from tests.test_ui import GuiCase


class LocaleTests(TempCase):
    def test_preference_and_malformed_preference(self):
        self.assertEqual(i18n.preferred(self.root), "zh")
        i18n.choose(self.root, "en")
        self.assertEqual(i18n.preferred(self.root), "en")
        self.assertRaises(ValueError, i18n.choose, self.root, "unknown")
        self.assertEqual(i18n.preferred(self.root), "en")
        (self.root / "language.txt").write_bytes(b"\xff")
        self.assertEqual(i18n.preferred(self.root), "zh")

    def test_exact_placeholders_and_opaque_user_text(self):
        def fields(s):
            return sorted(
                (name, spec, conversion)
                for _, name, spec, conversion in Formatter().parse(s)
                if name is not None
            )

        self.assertGreater(len(MESSAGES), 2500)
        for zh, en in MESSAGES.items():
            self.assertTrue(en.strip(), zh)
            self.assertNotRegex(en, r"[\u4e00-\u9fff]", zh)
            self.assertEqual(fields(zh), fields(en), zh)
        with patch.object(i18n, "_active", "en"):
            self.assertEqual(i18n.tr("已保存 {0}", "错误 {1}.sv"), "Saved 错误 {1}.sv")
            self.assertEqual(i18n.tr("untranslated"), "untranslated")

    def test_translation_keys_and_unwrapped_ui(self):
        # A text search would mistake comments, regexes and user HDL for UI strings.
        found = set()
        for path in (ROOT / "studio").rglob("*.py"):
            if path.stem in {"i18n", "english", "smoke"}:
                continue
            tree = ast.parse(path.read_text("utf8"))
            keys = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                    key = node.args[0]
                    self.assertIsInstance(key, ast.Constant, path.name)
                    self.assertIn(key.value, MESSAGES, path.name)
                    keys.add(key)
                    found.add(key.value)
            if path.parent.name != "ui":
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Constant) or node in keys or not isinstance(node.value, str):
                    continue
                if not re.search(r"[\u4e00-\u9fff]", node.value):
                    continue
                if path.name == "panels.py" and node.value.startswith((r"\b", "^")):
                    continue
                if path.name == "workbench.py" and node.value.startswith(
                    ("Language / 语言", "简体中文", "下次启动时", "English will be used at next launch.")
                ):
                    continue
                self.fail(f"Untranslated label at {path.name} line {node.lineno}")
        self.assertEqual(found, set(MESSAGES))

    def test_bilingual_suggestions_require_real_source_context(self):
        src = self.write("rtl/unit.v", "module unit;\nendmodule\n")
        p = Project.open(self.root)
        excerpt = Span(src, 1, src.read_text("utf8"))
        replies = ["定位 | 严重 | rtl/unit.v:2 | 标题", "Location | Critical | rtl/unit.v:2 | Title"]
        for lang, severity in (("zh", "严重"), ("en", "Critical")):
            with patch.object(i18n, "_active", lang):
                for reply in replies:
                    items = findings(reply, p, [excerpt], excerpt.source)
                    self.assertEqual(len(items), 1)
                    self.assertEqual(items[0].severity, severity)
                    self.assertFalse(findings(reply, p, [excerpt], ""))
                    self.assertFalse(findings(reply.replace(":2", ":999"), p, [excerpt], excerpt.source))

    def test_saved_categories_keep_legacy_file_format(self):
        for label, translated in (("错误", "Error"), ("警告", "Warning"), ("已确认", "Confirmed")):
            self.assertEqual(i18n.stored_label(translated), label)
            with patch.object(i18n, "_active", "en"):
                self.assertEqual(i18n.display_label(label), translated)
        self.assertEqual(decode([dict(a=5, label="clock", tag="Confirmed")])[0].tag, "已确认")
        self.assertRaises(ValueError, decode, [dict(a=5, label="clock", tag="unknown")])


class LanguageMenu(GuiCase):
    def test_selection_persists_without_discarding_drafts(self):
        w = self.window()
        e = w.current()
        e.insertPlainText("// Unsaved\n")
        text = e.toPlainText()
        self.assertEqual(w.language_actions.checkedAction().data(), "zh")
        with patch("studio.ui.workbench.QMessageBox.information") as notice:
            action = next(a for a in w.language_actions.actions() if a.data() == "en")
            action.trigger()
            self.assertTrue(notice.called)
        self.assertEqual(i18n.preferred(app_home()), "en")
        self.assertEqual(e.toPlainText(), text)
        self.assertTrue(e.document().isModified())
        self.assertEqual(w.project.root.name, "pulse_counter")
        self.assertEqual(i18n.language(), "zh")
