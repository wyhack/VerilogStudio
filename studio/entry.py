"""Run Verilog Studio as a desktop app or verify the packaged app on an isolated sample."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path

from .i18n import tr


def _measure_startup(app, win, folder, demo):
    """Explicit fresh-demo test only. Never installed in the regular event loop."""
    import time

    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtGui import QInputMethodEvent

    from studio import VERSION
    from studio.jobqueue import _times
    from studio.storage import save_json

    assert demo.resolve().is_relative_to(folder / "isolated")
    web = win.groups[0].web
    stamps = {}
    timer = QTimer(win)
    timer.setTimerType(Qt.PreciseTimer)
    started = time.monotonic()
    source = None
    initial = "// 键入 🌊 "
    marker = "// 输入检查 🌊\n"
    report = dict(version=VERSION, frozen=bool(getattr(sys, "frozen", False)), stamps=stamps, ok=False)

    def tick():
        nonlocal source
        if web.failed or time.monotonic() - started > 90:
            app.exit(1)
            return
        if not win.isVisible() or not win.project or win.loading or not win.current():
            return
        stamps.setdefault("project", time.perf_counter_ns())
        editor = win.current()
        if source is None:
            assert editor.path.resolve().is_relative_to(demo)
            assert win._assistant is None
            source = editor.toPlainText()
            assert source and marker not in source and initial not in source
            report["local"] = not web.live()
            if report["local"]:
                assert editor.isVisible() and editor.updatesEnabled() and not editor.isReadOnly()
                assert not web.page or not web.page.isVisible()
                editor.goto(1, 1)
                event = QInputMethodEvent()
                event.setCommitString(initial)
                app.sendEvent(editor, event)
                assert editor.toPlainText() == initial + source
                stamps["first_edit"] = time.perf_counter_ns()
        if not web.live() or web.dirty or not web.page.isVisible():
            return
        before = initial + source if report["local"] else source
        if "editor" not in stamps:
            assert editor.toPlainText() == before
            stamps["editor"] = time.perf_counter_ns()
            assert web.send("type", text=marker)
        elif "input" not in stamps:
            if marker in editor.toPlainText():
                if report["local"]:
                    assert editor.toPlainText() == initial + marker + source
                stamps["input"] = time.perf_counter_ns()
                stamps.setdefault("first_edit", stamps["input"])
                report["cpu_at_input"] = _times()
                assert web.send("shortcut", code="KeyZ", ctrl=True)
        elif "undo" not in stamps:
            if editor.toPlainText() == before:
                stamps["undo"] = time.perf_counter_ns()
                if report["local"]:
                    assert web.send("shortcut", code="KeyZ", ctrl=True)
        elif "restored" not in stamps:
            if editor.toPlainText() == source:
                stamps["restored"] = time.perf_counter_ns()
                web.last_snapshot = None
                assert web.send("inspect")
        elif web.last_snapshot:
            expected = web.last_snapshot
            assert expected["text"] == editor.toPlainText() == source
            assert not web.errors and expected["layout"] == expected["viewport"]
            assert not editor.document().isModified()
            report["ok"] = True
            app.exit(0)

    timer.timeout.connect(tick)
    win.setAttribute(Qt.WA_ShowWithoutActivating)
    win.show()
    if win.isMinimized():
        win.showNormal()
    stamps["shown"] = time.perf_counter_ns()
    timer.start(5)
    app.exec_()
    timer.stop()
    for ed in win.all_editors():
        ed.document().setModified(False)
    win.close()
    save_json(folder / "startup.json", report)
    return 0 if report["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description="Verilog Studio")
    parser.add_argument("path", nargs="?", help="Folder, Verilog source, .f file list or XPR")
    parser.add_argument("--demo", action="store_true", help="Open a fresh copy of the example")
    parser.add_argument(
        "--audit",
        type=Path,
        metavar="OUTPUT",
        help="Write a static project and Vivado export audit without running a simulator",
    )
    parser.add_argument(
        "--xsim-prj",
        type=Path,
        metavar="FILE",
        help="Optionally compare this Vivado XSim export with the --audit project",
    )
    parser.add_argument(
        "--batch",
        type=Path,
        metavar="OUTPUT",
        help="Run trusted RTL without the GUI and write OUTPUT/summary.json",
    )
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--top", action="append", default=[], help="Testbench or module name. May repeat.")
    targets.add_argument("--all-tests", action="store_true", help="Run all recognized testbench tops")
    parser.add_argument("--backend", choices=["Icarus", "XSim", "both"], help="Batch simulator selection")
    parser.add_argument("--check", action="store_true", help="Batch compile and elaborate only")
    parser.add_argument("--timeout", type=int, help="Seconds per engine and top in batch mode")
    parser.add_argument(
        "--define", action="append", default=[], help="Set or override NAME or NAME=VALUE for this run"
    )
    parser.add_argument("--plusarg", action="append", default=[], help="Runtime argument such as +SEED=101")
    parser.add_argument(
        "--data",
        action="append",
        default=[],
        help="Project-relative data path or source => run-relative target",
    )
    parser.add_argument(
        "--vhdl",
        action="append",
        default=[],
        metavar="FILE",
        help="XSim VHDL model, relative to project. May repeat.",
    )
    parser.add_argument(
        "--substitute",
        action="append",
        default=[],
        metavar="FILE => MODEL",
        help="Substitute project-relative RTL with a same-module simulation file for this run only. May repeat.",
    )
    parser.add_argument("--vhdl-2008", action="store_true", help="Use VHDL-2008 for XSim model files")
    parser.add_argument(
        "--xsim-lib",
        action="append",
        default=[],
        metavar="NAME",
        help="Additional mapped XSim library. May repeat.",
    )
    parser.add_argument("--xsim-relax", action="store_true", help="Opt in to relaxed XSim language checking")
    parser.add_argument("--glbl", action="store_true", help="Compile the Vivado glbl simulation module")
    parser.add_argument(
        "--self-test",
        type=Path,
        metavar="OUTPUT",
        help="Exercise the actual GUI and write a local test report",
    )
    parser.add_argument(
        "--self-test-startup",
        type=Path,
        metavar="NEW_DIRECTORY",
        help="Time showing, editing and undoing an isolated demo on Windows",
    )
    parser.add_argument(
        "--self-test-xsim",
        action="store_true",
        help="Also compare Icarus and the installed Vivado XSim on both demo benches",
    )
    parser.add_argument(
        "--self-test-port", type=int, help="Loopback fixture port for packaged API protocol tests"
    )
    parser.add_argument("--offscreen", action="store_true", help="Use the headless Qt platform for testing")
    parser.add_argument(
        "--plan-xsim",
        type=Path,
        metavar="JSON",
        help="Suggest models, data files and mapped libraries without running Vivado",
    )
    parser.add_argument(
        "--auto-models", action="store_true", help="Use suggested XSim inputs for this batch only"
    )
    parser.add_argument("--suite", type=Path, help="Run a Verilog Studio suite into --batch OUTPUT")
    parser.add_argument(
        "--only", action="append", default=[], help="Select an exact suite case name, e.g. stall#7"
    )
    parser.add_argument(
        "--retry-from", type=Path, help="Retry failed or unfinished suite cases from summary.json"
    )
    parser.add_argument("--baseline", type=Path, help="Compare suite cases to previous summary.json")
    parser.add_argument(
        "--timing",
        type=Path,
        metavar="OUTPUT",
        help="Read a text timing report or an implementation folder offline",
    )
    parser.add_argument("--previous", type=Path, help="Compare to another timing report")
    parser.add_argument(
        "--include-report",
        type=Path,
        action="append",
        default=[],
        help="Add utilization, DRC, methodology or CDC report",
    )
    parser.add_argument(
        "--cdc",
        type=Path,
        metavar="OUTPUT",
        help="Check RTL clock crossings for one design --top without a simulator",
    )
    parser.add_argument(
        "--xsim-opt",
        type=int,
        choices=(0, 1, 2, 3),
        help="XSim elaboration optimization level (omit to keep the project setting)",
    )
    parser.add_argument("--xsim-mt", type=int, help="XSim sub-compilation jobs (0 auto, 1 off, 2 to 64)")
    parser.add_argument("--lang", choices=("zh", "en"), help="Use Chinese or English for this launch")
    opts = parser.parse_args()
    from studio.i18n import configure, preferred

    requested_lang = opts.lang
    opts.lang = None  # Language is independent of the mutually exclusive command modes.
    if requested_lang:
        configure(requested_lang)
    startup = opts.self_test_startup
    if startup is not None:
        opts.self_test_startup = None
        if os.name != "nt" or not __debug__ or any(v != parser.get_default(k) for k, v in vars(opts).items()):
            parser.error("--self-test-startup requires Windows and accepts only --lang")
        startup = startup.resolve()
        try:
            startup.mkdir(parents=True, exist_ok=False)
        except OSError:
            parser.error("Choose a new directory for --self-test-startup")
        os.environ["VERILOG_STUDIO_HOME"] = str(startup / "isolated")
    if opts.xsim_opt is not None or opts.xsim_mt is not None:
        if not opts.batch or opts.suite or opts.audit or opts.plan_xsim or opts.cdc or opts.timing:
            parser.error("--xsim-opt and --xsim-mt require a regular --batch job")
        if opts.xsim_mt is not None and not 0 <= opts.xsim_mt <= 64:
            parser.error("--xsim-mt must be between 0 and 64")
    if opts.cdc:
        if (
            not opts.path
            or len(opts.top) > 1
            or any(
                v != parser.get_default(k) for k, v in vars(opts).items() if k not in {"path", "cdc", "top"}
            )
        ):
            parser.error("--cdc takes a project path and one optional --top")
        from studio.cdc import command as cdc_command

        return cdc_command(opts.path, opts.cdc, next(iter(opts.top), ""))
    if opts.timing:
        if not opts.path or any(
            v != parser.get_default(k)
            for k, v in vars(opts).items()
            if k not in {"path", "timing", "previous", "include_report"}
        ):
            parser.error("--timing takes one report or directory and optional --previous / --include-report")
        from studio.insights import timing_command

        return timing_command(opts.path, opts.timing, opts.previous, opts.include_report)
    if opts.previous or opts.include_report:
        parser.error("--previous and --include-report require --timing")
    if opts.suite:
        if (
            not opts.path
            or not opts.batch
            or any(
                [
                    opts.demo,
                    opts.plan_xsim,
                    opts.audit,
                    opts.self_test,
                    opts.all_tests,
                    opts.top,
                    opts.backend,
                    opts.check,
                    opts.timeout is not None,
                    opts.define,
                    opts.plusarg,
                    opts.data,
                    opts.substitute,
                    opts.vhdl,
                    opts.xsim_lib,
                    opts.vhdl_2008,
                    opts.glbl,
                    opts.xsim_relax,
                    opts.xsim_prj,
                    opts.auto_models,
                    opts.self_test_port,
                    opts.self_test_xsim,
                ]
            )
            or (opts.retry_from and (opts.only or opts.baseline))
        ):
            parser.error("--suite requires PROJECT and --batch OUTPUT; use --only or --retry-from separately")
        from studio.suite import command as suite_command

        return suite_command(opts.path, opts.suite, opts.batch, opts.only, opts.retry_from, opts.baseline)
    if opts.only or opts.retry_from or opts.baseline:
        parser.error("--only, --retry-from and --baseline require --suite PLAN")
    if opts.plan_xsim:
        if (
            not opts.path
            or len(opts.top) > 1
            or any(
                [
                    opts.demo,
                    opts.batch,
                    opts.self_test,
                    opts.all_tests,
                    opts.backend,
                    opts.check,
                    opts.timeout is not None,
                    opts.define,
                    opts.plusarg,
                    opts.data,
                    opts.substitute,
                    opts.vhdl,
                    opts.xsim_lib,
                    opts.vhdl_2008,
                    opts.glbl,
                    opts.xsim_relax,
                    opts.audit,
                    opts.xsim_prj,
                    opts.auto_models,
                ]
            )
        ):
            parser.error("--plan-xsim JSON takes a project and one optional --top")
        from studio.binding import plan_command

        return plan_command(opts.path, opts.plan_xsim, next(iter(opts.top), ""))
    if opts.auto_models and (not opts.batch or opts.backend != "XSim"):
        parser.error("--auto-models requires --batch and --backend XSim")
    if opts.audit:
        if (
            not opts.path
            or len(opts.top) > 1
            or any(
                [
                    opts.demo,
                    opts.batch,
                    opts.self_test,
                    opts.self_test_xsim,
                    opts.self_test_port is not None,
                    opts.all_tests,
                    opts.backend,
                    opts.check,
                    opts.timeout is not None,
                    opts.define,
                    opts.plusarg,
                    opts.data,
                    opts.substitute,
                    opts.vhdl,
                    opts.xsim_lib,
                    opts.vhdl_2008,
                    opts.glbl,
                    opts.xsim_relax,
                ]
            )
        ):
            parser.error("--audit takes a project path, one optional --top and one optional --xsim-prj")
        from studio.audit import command

        return command(opts.path, opts.audit, next(iter(opts.top), ""), opts.xsim_prj)
    if opts.xsim_prj:
        parser.error("--xsim-prj requires --audit OUTPUT")
    if opts.batch:
        if not opts.path or opts.demo or opts.self_test or opts.self_test_xsim or opts.self_test_port:
            parser.error(
                "--batch requires a folder or .xpr path, and cannot be used with demo or self-test arguments"
            )
        from studio.batch import batch

        return batch(
            opts.path,
            opts.batch,
            tops=opts.top,
            all_tests=opts.all_tests,
            backend=opts.backend,
            checking=opts.check,
            timeout=opts.timeout,
            defines=opts.define,
            plusargs=opts.plusarg,
            resources=opts.data,
            substitutions=opts.substitute,
            vhdl=opts.vhdl,
            libraries=opts.xsim_lib,
            vhdl_2008=opts.vhdl_2008,
            glbl=opts.glbl,
            xsim_relax=opts.xsim_relax,
            xsim_opt=opts.xsim_opt,
            xsim_mt=opts.xsim_mt,
            auto_models=opts.auto_models,
        )
    if (
        opts.top
        or opts.all_tests
        or opts.backend
        or opts.check
        or opts.timeout is not None
        or opts.define
        or opts.plusarg
        or opts.data
        or opts.substitute
        or opts.vhdl
        or opts.xsim_lib
        or opts.vhdl_2008
        or opts.glbl
        or opts.xsim_relax
    ):
        parser.error("batch options require --batch OUTPUT")
    out = startup or (opts.self_test.resolve() if opts.self_test else None)
    if opts.self_test_xsim and not out:
        parser.error("--self-test-xsim requires --self-test OUTPUT")
    if opts.self_test_port is not None and (not out or not 1024 <= opts.self_test_port <= 65535):
        parser.error("--self-test-port requires --self-test OUTPUT and a local port between 1024 and 65535")
    if out and not startup:
        out.mkdir(parents=True, exist_ok=True)
        os.environ["VERILOG_STUDIO_HOME"] = str(out / "private-profile")
    if opts.offscreen:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    if not requested_lang and not out:
        from studio.storage import app_home

        configure(preferred(app_home()))

    def exception(kind, value, tb):
        details = "".join(traceback.format_exception(kind, value, tb))
        if sys.stderr:
            sys.stderr.write(details)
            sys.stderr.flush()
        if out:
            (out / "failure.txt").write_text(details, encoding="utf-8")
            os._exit(1)
        try:
            from PyQt5.QtWidgets import QApplication, QMessageBox

            if QApplication.instance():
                QMessageBox.critical(
                    None, "Verilog Studio", tr("操作未完成。\n{0}: {1}", kind.__name__, value)
                )
                return
        except Exception:
            pass
        if os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, str(value), "Verilog Studio", 16)

    sys.excepthook = exception

    from PyQt5.QtCore import QCoreApplication, Qt
    from PyQt5.QtGui import QFontDatabase
    from PyQt5.QtWidgets import QApplication

    QCoreApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QCoreApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    if hasattr(QApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Verilog Studio")
    app.setOrganizationName("VerilogStudio")
    if opts.offscreen and os.name == "nt":
        for family in (
            "CascadiaMono.ttf",
            "consola.ttf",
            "consolab.ttf",
            "msyh.ttc",
            "msyhbd.ttc",
            "segoeui.ttf",
        ):
            QFontDatabase.addApplicationFont(str(Path(os.environ["SystemRoot"]) / "Fonts" / family))
    from studio.ui.theme import initialize
    from studio.ui.workbench import Studio

    initialize(app)
    win = Studio(opts.path, fresh_demo=bool(opts.demo or out))
    if startup:
        return _measure_startup(app, win, startup, win.initial_location)
    if out:
        from studio.smoke import exercise

        return exercise(app, win, out, dual=opts.self_test_xsim, port=opts.self_test_port)
    win.show()
    return app.exec_()
