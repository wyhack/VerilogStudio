"""Inspect a freshly built internal executable without extracting or running it."""

from __future__ import annotations

import argparse
import hashlib
import json
import marshal
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".deps"))
from PyInstaller.archive.readers import CArchiveReader


def audit(exe: Path, directory: bool = False):
    native = ROOT / "build/native"
    expected = json.loads((native / "modules.json").read_text("utf8"))
    expected_paths = {
        s.relative_to(ROOT).with_suffix(".pyd").as_posix() for s in (ROOT / "studio").rglob("*.py")
    }
    expected_paths |= {"vs_wave.dll", "vs_webview.dll"}
    if set(expected) != expected_paths:
        raise ValueError("Native module manifest differs from the project")
    archive = CArchiveReader(str(exe))
    rows = {name.replace("\\", "/"): name for name in archive.toc}
    errors = []
    if len(rows) != len(archive.toc):
        errors.append("Archive has conflicting paths")
    payload = None
    if directory:
        payload = exe.parent / "_internal"
        if not payload.is_dir() or payload.is_symlink() or payload.is_junction():
            raise ValueError("Missing or linked application runtime directory")
        for path in payload.rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ValueError("Unexpected linked file in runtime")
            if not path.is_file():
                continue
            rel = path.relative_to(payload).as_posix()
            if rel in rows:
                raise ValueError("Runtime conflicts with archive: " + rel)
            rows[rel] = None

    def read_resource(name):
        entry = rows[name]
        if entry is not None:
            return archive.extract(entry)
        return (payload / name).read_bytes()

    for rel, digest in sorted(expected.items()):
        item = "native/" + rel if rel.endswith(".dll") else rel
        if item not in rows:
            errors.append("Missing compiled module " + item)
            continue
        body = read_resource(item)
        if not body.startswith(b"MZ") or hashlib.sha256(body).hexdigest() != digest:
            errors.append("Unexpected binary content " + item)
    web = {"editor.js", "worker.js", "editor.css", "codicon.ttf", "index.html"}
    web_paths = {k[10:] for k in rows if k.startswith("webeditor/")}
    if web != web_paths:
        errors.append("Unexpected editor resources")
    for file in web & web_paths:
        if read_resource("webeditor/" + file) != (ROOT / "build/webeditor" / file).read_bytes():
            errors.append("Editor resource changed " + file)
    for name, key in rows.items():
        low = name.casefold()
        if low.startswith("native/") and name not in {"native/vs_webview.dll", "native/vs_wave.dll"}:
            errors.append("Unexpected native helper " + name)
        if low.startswith("studio/") and name not in expected:
            errors.append("Unexpected module " + name)
        if low.startswith(("tools/", "tests/", "build/", ".git/", ".deps/", "outputs/", "web/")):
            errors.append("Build or private directory " + name)
        if low.endswith(
            (
                ".py",
                ".pyc",
                ".pyo",
                ".pyx",
                ".pyi",
                ".pdb",
                ".cpp",
                ".c",
                ".cxx",
                ".obj",
                ".spec",
                ".map",
                ".db",
                ".sqlite",
                ".sqlite3",
                ".env",
                ".key",
                ".pem",
                ".pfx",
            )
        ):
            errors.append("Source, debug, or private file " + name)
        kind = archive.toc[key][-1] if key is not None else "data"
        if kind == "s" and name != "run_studio" and not name.startswith(("pyiboot", "pyi_rth")):
            errors.append("Unexpected script " + name)
    if "run_studio" not in rows:
        errors.append("Bootstrap missing")
    else:
        bootstrap = marshal.loads(archive.extract(rows["run_studio"]))
        allowed = {"studio.entry", "main", "__name__", "SystemExit"}
        if (
            not isinstance(bootstrap, types.CodeType)
            or set(bootstrap.co_names) - allowed
            or any(isinstance(c, types.CodeType) for c in bootstrap.co_consts)
            or len(bootstrap.co_code) > 150
        ):
            errors.append("Launcher must contain only the native entry point")
    pyz = [name for name in rows if name.lower().endswith(".pyz")]
    if len(pyz) != 1:
        errors.append("Expected one interpreter archive")
    for path in pyz:
        library = archive.open_embedded_archive(rows[path])
        for module in library.toc:
            if module in ("studio", "run_studio") or module.startswith("studio."):
                errors.append("Application bytecode detected " + module)
    if errors:
        raise ValueError("\n".join(errors[:50]))
    return {
        "status": "passed",
        "layout": "directory" if directory else "single",
        "native_modules": len(expected) - 2,
        "native_libraries": 2,
        "application_python_in_pyz": 0,
        "editor_assets": sorted(web),
        "executable_bytes": exe.stat().st_size,
        "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exe", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--directory", action="store_true", help="Include the on-disk runtime in the audit")
    options = parser.parse_args()
    payload = json.dumps(audit(options.exe.resolve(), options.directory), indent=2)
    if options.report:
        options.report.write_text(payload + "\n", encoding="utf8")
    print(payload)


if __name__ == "__main__":
    main()
