"""Compare identical 2.0.2 and current GUI routines offline, without writing any design files."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def measure():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--native", type=Path)
    p.add_argument("--modules", type=int, default=1200)
    p.add_argument("--signals", type=int, default=48)
    opts = p.parse_args()
    opts.output = opts.output.resolve()
    opts.output.mkdir(parents=True, exist_ok=False)
    assert 1 <= opts.modules <= 8000 and 1 <= opts.signals <= 256 and opts.modules * opts.signals <= 500000
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["VERILOG_STUDIO_HOME"] = str(opts.output / "profile")
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / ".deps"))
    if opts.native:
        sys.path.insert(0, str(opts.native.resolve()))
    from PyQt5.QtWidgets import QApplication

    import studio
    from studio.hdl import Index
    from studio.jobqueue import _times
    from studio.project import Project
    from studio.ui.sidebar import Explorer
    from studio.ui.theme import initialize

    studio.ROOT = ROOT

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    report = dict(
        ok=False, version=studio.VERSION, modules=opts.modules, signals=opts.signals, native=bool(opts.native)
    )
    if opts.native:
        assert Path(studio.__file__).resolve().is_relative_to(opts.native.resolve())
        manifest = opts.native / "modules.json"
        for f, h in json.loads(manifest.read_text("utf8")).items():
            assert sha(opts.native / f) == h
        report["manifest"] = sha(manifest)
    app = QApplication([])
    initialize(app)
    folder = opts.output / "synthetic"
    project = Project(folder)
    idx = Index(project)
    symbol_names = {f"channel_{k:03d}": k + 2 for k in range(opts.signals)}
    for i in range(opts.modules):
        name = f"pipe_stage_{i:05d}"
        path = folder / "rtl" / f"bank_{i % 16:02d}" / (name + ".v")
        m = SimpleNamespace(
            name=name,
            path=path,
            line=1,
            last=opts.signals + 2,
            symbols={name: 1, **symbol_names},
            bench=False,
            parameters={},
            ports=[],
            instances=[],
            vhdl=False,
        )
        m.ports = [SimpleNamespace(name="channel_000", direction="input", width="")]
        project.files.append(path)
        idx.modules[name] = m
    project.options.top = next(iter(idx.modules))
    win = Explorer()
    win.resize(284, 900)
    win.show()
    app.processEvents()

    def bench(label, fn, n=1):
        work = []
        wall = []
        start = _times()
        for _ in range(n):
            a, b = time.perf_counter(), time.thread_time()
            fn()
            app.processEvents()
            work.append(round((time.thread_time() - b) * 1000, 3))
            wall.append(round((time.perf_counter() - a) * 1000, 3))
        end = _times()
        report[label] = dict(
            wall_ms=wall,
            median=round(statistics.median(wall), 3),
            host_ms=work,
            cpu=round(100 * (1 - (end[0] - start[0]) / max(1, end[1] - start[1])), 1),
        )
        print(label, report[label]["median"], "ms", work, flush=True)

    def count():
        tree = win.outline
        return tree.topLevelItemCount() + sum(
            tree.topLevelItem(i).childCount() for i in range(tree.topLevelItemCount())
        )

    bench("populate", lambda: win.set_project(project, idx))
    report["hidden_nodes"] = count()
    bench("refresh_hidden", lambda: win.set_index(idx), 3)
    bench("open_outline", lambda: win.show_page(2))
    report["open_nodes"] = count()
    assert win.outline.topLevelItemCount() == opts.modules, win.outline.topLevelItemCount()
    first = win.outline.topLevelItem(0)
    bench("expand_one", lambda: first.setExpanded(True))
    assert first.childCount() == opts.signals, (first.childCount(), opts.signals)
    bench("refresh_visible", lambda: win.set_index(idx), 3)
    win.filter.blockSignals(True)
    win.filter.setText("channel_011")
    win.filter.blockSignals(False)
    bench("filter_signal", lambda: win.show_modules())
    assert win.outline.topLevelItemCount() == opts.modules
    win.filter.blockSignals(True)
    win.filter.setText("pipe_stage_00007")
    win.filter.blockSignals(False)
    bench("filter_module", lambda: win.show_modules())
    assert win.outline.topLevelItemCount() == 1
    assert win.outline.topLevelItem(0).childCount() == opts.signals
    bench("file_focus", lambda: win.focus_file(project.files[-1]), 4)
    report["ok"] = True
    win.close()
    (opts.output / "explorer.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    measure()
