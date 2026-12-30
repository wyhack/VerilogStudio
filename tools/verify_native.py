"""Run the desktop's test suite with all application imports resolved to native extensions."""

from __future__ import annotations

import argparse
import faulthandler
import hashlib
import importlib
import json
import os
import sys
import traceback
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fail(tp, exc, tb):
    # Exceptions escaping a Qt slot can otherwise leave an offscreen modal dialog waiting.
    traceback.print_exception(tp, exc, tb)
    sys.stderr.flush()
    os._exit(37)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("log", type=Path)
    p.add_argument("--modules", nargs="*", help="Names of test modules, without the tests. prefix")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--editor", action="store_true", help="Exercise the Windows editor in a new output folder"
    )
    modes.add_argument(
        "--resize", action="store_true", help="Measure Windows border drags and verify recovery"
    )
    modes.add_argument(
        "--resize-loop", action="store_true", help="Check redraw in the Windows nested event loop"
    )
    modes.add_argument(
        "--workbench", choices=("zh", "en"), help="Exercise both the shell and localized editor"
    )
    p.add_argument("--snapshot", type=Path, help="Open copies of staged RTL from an existing snapshot")
    p.add_argument("--source-prefix", help="Use only these project-relative paths from --snapshot")
    options = p.parse_args()
    if bool(options.snapshot) != bool(options.source_prefix) or (options.snapshot and not options.editor):
        p.error("--snapshot and --source-prefix must be used together with --editor")
    if (
        options.editor or options.resize or options.resize_loop or options.workbench
    ) and options.modules is not None:
        p.error("GUI verification cannot be combined with --modules")
    if options.log.exists():
        p.error("Choose a new log file")
    faulthandler.enable()
    faulthandler.dump_traceback_later(1800, exit=True)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.excepthook = fail
    native = ROOT / "build/native"
    sys.path[:0] = [str(native), str(ROOT / ".deps"), str(ROOT)]
    import studio

    # Resolve only demo assets from the worktree. Imports must always reach .pyd files.
    studio.ROOT = ROOT
    if options.workbench:
        from studio.i18n import configure

        configure(options.workbench)
    modules = json.loads((native / "modules.json").read_text("utf8"))
    expected = {p.relative_to(ROOT).with_suffix(".pyd").as_posix() for p in (ROOT / "studio").rglob("*.py")}
    if expected != {k for k in modules if k.endswith(".pyd")}:
        raise RuntimeError("Unexpected module set")
    for item, digest in modules.items():
        path = native / item
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError("Native build changed: " + item)
        if item.endswith(".pyd"):
            name = item[:-4].replace("/", ".").removesuffix(".__init__")
            m = importlib.import_module(name)
            if Path(m.__file__).resolve() != path:
                raise RuntimeError("Unexpected module source: " + name)
    print("Validated native imports:", len(expected), flush=True)
    if options.resize or options.resize_loop:
        if options.resize_loop:
            from tests.verify_resize_loop import run as check_resize
        else:
            from tests.verify_resize import run as check_resize

        build = {
            "native": True,
            "version": studio.VERSION,
            "modules": hashlib.sha256((native / "modules.json").read_bytes()).hexdigest(),
            "editor": hashlib.sha256((ROOT / "build/webeditor/editor.js").read_bytes()).hexdigest(),
        }
        check_resize(options.log, build)
        return 0
    if options.editor or options.workbench:
        from tests.verify_monaco import main as check_editor

        build = {
            "native_modules": len(expected),
            "manifest": hashlib.sha256((native / "modules.json").read_bytes()).hexdigest(),
            "editor": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (ROOT / "build/webeditor").iterdir()
                if path.is_file()
            },
        }
        if options.workbench:
            from tests.verify_workbench import run as check_workbench

            check_workbench(options.log, options.workbench, build)
        elif options.snapshot:
            from tests.verify_workspace_editor import run

            run(options.log, options.snapshot, options.source_prefix, build)
        else:
            check_editor(options.log, build=build)
        return 0
    loader = unittest.defaultTestLoader
    suite = (
        loader.loadTestsFromNames(["tests." + s for s in options.modules])
        if options.modules
        else loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    )
    options.log.parent.mkdir(exist_ok=True, parents=True)
    with options.log.open("x", encoding="utf-8") as out:
        out.write(f"Verilog Studio {studio.VERSION}, {len(expected)} native application modules\n")
        result = unittest.TextTestRunner(stream=out, verbosity=2).run(suite)
    faulthandler.cancel_dump_traceback_later()
    print(options.log.read_text("utf8")[-880:], flush=True)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
