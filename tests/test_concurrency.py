"""Competing writers, invalid persisted data and explicit reloads."""

from __future__ import annotations
import os
import stat
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from tests.base import TempCase
from tests.test_ui import GuiCase
from tests.test_dependencies import make_xpr
from studio.project import Project
from studio.ai import ApiError, Profiles
from studio.ui.assistant import AiSettings
from studio.ui.suite import SuiteDialog
from studio.storage import Document, ChangedOnDisk, atomic_write, save_json, json_data
from studio.suite import validate_report


class ConflictTests(TempCase):
    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_retry_short_lived_reader_on_commit(self):
        path = self.write("rtl/中文注释.v", "// 文件原值\n")
        doc = Document.load(path)
        replace = os.replace
        calls = []

        def busy_once(src, dst):
            calls.append(dst)
            if len(calls) == 1:
                with path.open("rb"):
                    return replace(src, dst)
            return replace(src, dst)

        with patch("studio.storage.os.replace", side_effect=busy_once):
            doc.save("// 新值\n")
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(path.read_text("utf8"), "// 新值\n")
        self.assertFalse(doc.changed())
        self.assertFalse(list(path.parent.glob(".vs-*")))

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_reader_retry_checks_external_changes_again(self):
        path = self.write("rtl/共享 文件.v", "// base\n")
        doc = Document.load(path)
        replace = os.replace

        def competing_writer(src, dst):
            try:
                with path.open("rb"):
                    return replace(src, dst)
            finally:
                path.write_bytes(b"// from another tool\n")

        with patch("studio.storage.os.replace", side_effect=competing_writer) as commit:
            self.assertRaises(ChangedOnDisk, doc.save, "// draft\n")
        self.assertEqual(commit.call_count, 1)
        self.assertEqual(path.read_bytes(), b"// from another tool\n")
        self.assertTrue(doc.changed())
        self.assertEqual(doc.text, "// base\n")
        self.assertFalse(list(path.parent.glob(".vs-*")))

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_persistent_reader_keeps_disk_and_allows_later_save(self):
        path = self.write("rtl/占用测试.v", "// base\n")
        doc = Document.load(path)
        with path.open("rb") as reader:
            with self.assertRaisesRegex(PermissionError, "占用"):
                doc.save("// draft\n")
            self.assertEqual(reader.read(), b"// base\n")
            self.assertEqual(doc.text, "// base\n")
        self.assertFalse(list(path.parent.glob(".vs-*")))
        doc.save("// draft\n")
        self.assertEqual(path.read_bytes(), b"// draft\n")

    def test_same_old_version_only_one_commit(self):
        path = self.write("rtl/共享 文件.v", "// version 1")
        objects = [Document.load(path) for _ in range(4)]
        sync = Barrier(len(objects))

        def save(i):
            sync.wait(timeout=30)
            try:
                objects[i].save(f"// version {i + 2}")
                return i
            except ChangedOnDisk:
                return None

        with ThreadPoolExecutor(max_workers=len(objects)) as group:
            winners = [x for x in group.map(save, range(4)) if x is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(path.read_text(), f"// version {winners[0] + 2}")
        self.assertFalse(list(path.parent.glob(".vs-*")))

    def test_new_file_and_read_only(self):
        path = self.root / "new.v"
        atomic_write(path, b"// first", expected_hash="")
        self.assertRaises(ChangedOnDisk, atomic_write, path, b"// replacement", expected_hash="")
        self.assertEqual(path.read_bytes(), b"// first")
        mode = path.stat().st_mode
        path.chmod(stat.S_IREAD)
        try:
            self.assertRaises(PermissionError, atomic_write, path, b"// replacement")
            self.assertFalse(list(self.root.glob(".vs-*")))
        finally:
            path.chmod(mode)
        self.assertEqual(path.read_bytes(), b"// first")

    def test_two_projects_and_extra_fields(self):
        p = Project.open(self.root)
        other = Project.open(self.root)
        p.options.top = "cpu"
        p.save()
        self.assertFalse(p.list_changed())
        self.assertTrue(other.list_changed())
        other.options.top = "stale"
        self.assertRaises(ValueError, other.save)
        current = json_data(p.config)
        current["future_option"] = {"mode": "keep"}
        save_json(p.config, current)
        r = Project.open(self.root)
        r.options.top = "dsp"
        r.save()
        self.assertEqual(json_data(p.config)["future_option"], {"mode": "keep"})
        self.assertRaises(ValueError, p.save)
        self.assertEqual(Project.open(self.root).options.top, "dsp")

    def test_manifest_changed(self):
        xpr, _, _ = make_xpr(self)
        p = Project.open(xpr)
        self.assertFalse(p.list_changed())
        xpr.write_bytes(xpr.read_bytes() + b"\n")
        self.assertTrue(p.list_changed())
        self.assertRaises(ValueError, p.save)
        self.assertFalse(p.config.exists())

    def test_profiles_do_not_overwrite(self):
        path = self.root / "profiles.json"
        first = Profiles(path)
        first.current().model = "first"
        first.save()
        stale = Profiles(path)
        first.current().model = "second"
        first.save()
        self.assertTrue(stale.changed_externally())
        self.assertRaises(ApiError, stale.save)
        self.assertRaises(ApiError, stale.save, only_changes=True)
        self.assertEqual(Profiles(path).current().model, "second")


class CollisionWindow(GuiCase):
    def test_reload_profile(self):
        w = self.window()
        ai = w.ai
        ai.profiles.save()
        edit = Profiles(ai.profiles.path)
        edit.current().model = "updated"
        edit.save()
        dialog = self.view(AiSettings(ai, ai.profiles), 755, 690)
        self.assertIn("其他窗口", dialog.info.text())
        self.assertEqual(dialog.model.currentText(), "updated")
        dialog.apply()
        self.assertEqual(ai.profiles.current().model, "updated")
        self.assertTrue(ai.persist())

    def test_schedule_conflicts_and_invalid_results(self):
        w = self.window()
        a = self.view(SuiteDialog(w))
        b = self.view(SuiteDialog(w))
        a.title.setText("新方案")
        self.assertTrue(a.persist())
        b.title.setText("过期方案")
        self.assertFalse(b.persist())
        self.assertIn("已在其他位置更改", b.message.text())
        self.assertEqual(json_data(b.dest)["name"], "新方案")
        b.changed = False
        b.reject()
        from studio.suite import RESULT_SCHEMA

        report = {
            "format": RESULT_SCHEMA,
            "name": "plan",
            "location": str(w.project.location),
            "identity": "abc",
            "session": "123",
            "status": "running",
            "started": "2026-01",
            "cases": [
                {
                    "case": "case",
                    "top": "tb",
                    "note": "",
                    "engine": "Icarus",
                    "status": "running",
                    "seconds": 0,
                    "defines": [],
                    "plusargs": [],
                    "runs": [
                        dict(engine="Icarus", folder="runs/123", marker="", stage="simulate", status="passed")
                    ],
                }
            ],
        }
        self.assertEqual(validate_report(report), report)
        for k, v in (
            ("runs", [None]),
            ("defines", {}),
            ("previous", {}),
            ("note", []),
            ("status", []),
            ("comparison", 1),
            ("seconds", float("nan")),
        ):
            bad = deepcopy(report)
            bad["cases"][0][k] = v
            self.assertRaises(ValueError, validate_report, bad)
        report["cases"][0]["runs"][0]["folder"] = "../other"
        folder = a.sessions / "20261101-234510-454312-3c54de"
        folder.mkdir(parents=True)
        save_json(folder / "summary.json", report)
        a.load_recent()
        self.assertIsNone(a.report)
        self.assertIn("无法完整读取", a.message.text())
        self.assertFalse(a.single.isEnabled())
