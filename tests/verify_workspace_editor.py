"""Editable private copies from a pre-existing normalized RTL snapshot. No simulator or API calls."""

from __future__ import annotations
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
from studio.storage import digest, file_digest, read_source
from studio.ui.theme import initialize
from studio.ui.workbench import Studio
from tests.verify_monaco import wait, snapshot


def copies(manifest, prefix, folder):
    data = json.loads(manifest.read_text("utf-8-sig"))
    originals = {}
    inputs = {}
    for name, source in data["sources"].items():
        if not source.startswith(prefix) or not re.fullmatch(r"src/vs\d+\.(?:svh?|vh?)", name):
            continue
        staged = manifest.parent / "original" / name
        if not staged.is_file():
            staged = manifest.parent / name
        if not staged.resolve().is_relative_to(manifest.parent):
            raise ValueError("Unexpected snapshot member")
        relative = source[len(prefix) :]
        target = (folder / relative).resolve()
        if (
            not target.is_relative_to(folder)
            or target.exists()
            or ":" in relative
            or target.suffix.lower() != staged.suffix.lower()
        ):
            raise ValueError("Unexpected RTL filename")
        text = read_source(staged)
        h = data["sha256_utf8_lf"][name]
        if digest(text.encode("utf8")) != h:
            raise ValueError("Snapshot digest mismatch")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
        inputs[target] = h
        originals[staged] = file_digest(staged)
    if not inputs:
        raise ValueError("No sources under prefix")
    return data["top"], inputs, originals


def run(out, manifest, prefix, build):
    if not prefix or not prefix.endswith("/"):
        raise ValueError("Specify an explicit project-relative source directory with trailing slash")
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    os.environ["VERILOG_STUDIO_HOME"] = str(out / "isolated-profile")
    os.environ.pop("QT_QPA_PLATFORM", None)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    initialize(app)
    with tempfile.TemporaryDirectory(dir=out, prefix="编辑区回归 ") as tmp:
        root = Path(tmp).resolve()
        top, files, originals = copies(manifest.resolve(strict=True), prefix, root)
        report = dict(ok=False, build=build, files=len(files), bytes=sum(p.stat().st_size for p in files))
        w = Studio(root)
        w.setAttribute(Qt.WA_ShowWithoutActivating)
        w.prefer_monaco = True
        w.resize(1420, 880)
        w.show()
        try:
            wait(lambda: w.project and w.index and w.loading is None, 120)
            report["modules"] = len(w.index.modules)
            module = w.index.unit(top)
            assert module
            targets = [(link, w.index.unit(link.module)) for link in module.links]
            targets = [
                (link, child)
                for link, child in targets
                if child and child.path != module.path and child.lookup(link.name)
            ]
            assert targets, "Select a snapshot containing a named top-level connection"
            report["resolvable_top_links"] = len(targets)
            left, right = [group.web for group in w.groups]
            start = time.perf_counter()
            errors = []
            for i, (path, expected) in enumerate(files.items(), 1):
                ed = w.open_file(path)
                wait(lambda: left.live() and not left.dirty and left.current() is ed, 45)
                view = snapshot(left)
                assert view["text"] == ed.toPlainText()
                assert digest(view["text"].encode("utf8")) == expected
                if i % 10 == 0:
                    print("Verified", i, "files", flush=True)
                errors.extend(left.errors)
            assert not errors
            report["open_and_compare_seconds"] = round(time.perf_counter() - start, 3)
            report["open_documents"] = len(list(w.all_editors()))
            ed = w.open_file(module.path)
            wait(lambda: left.live() and left.current() is ed)
            link, child = targets[0]
            ed.goto(link.line, link.column)
            wait(
                lambda: (
                    ed.word_here() == link.name and snapshot(left)["position"] == ed.textCursor().position()
                )
            )
            assert left.send("shortcut", code="F12")
            wait(lambda: left.live() and left.current() and left.current().path == child.path)
            assert w.current().textCursor().blockNumber() + 1 == child.lookup(link.name)
            w.back()
            wait(lambda: left.live() and left.current() is ed)
            assert snapshot(left)["text"] == read_source(ed.path)
            report["linked_definition_and_return"] = True
            text = ed.toPlainText()
            twin = w.split_current()
            wait(lambda: right.live() and right.current() is twin, 45)
            twin.goto(1, 1)
            wait(lambda: snapshot(right)["position"] == 0)
            line = "// 双栏输入验证 🌊\n"
            assert right.send("type", text=line)
            assert w.flush_editor()
            wait(lambda: ed.toPlainText() == line + text and left.live() and not left.dirty)
            assert snapshot(left)["text"] == snapshot(right)["text"] == line + text
            ed.undo()
            wait(lambda: all(g.web.live() and not g.web.dirty for g in w.groups))
            assert snapshot(left)["text"] == snapshot(right)["text"] == text
            report["split_undo"] = True
            assert all(file_digest(path) == expected for path, expected in files.items())
            assert not left.failed and not right.failed and not left.errors and not right.errors
            report["unchanged_inputs"] = True
        finally:
            for item in w.all_editors():
                item.document().setModified(False)
            w.close()
            QTest.qWait(300)
        assert all(file_digest(path) == expected for path, expected in originals.items())
        report.update(unchanged_snapshot=True, ok=True)
        print({k: v for k, v in report.items() if k != "build"}, flush=True)
        (out / "workspace.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
