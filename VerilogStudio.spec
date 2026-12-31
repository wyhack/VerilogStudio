# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from importlib.util import find_spec
import os
import hashlib
import json
import shutil
import sys

root = Path(SPECPATH).resolve()
sys.path.insert(0, str(root / ".deps"))
# Package only maintained demo data and notices. A stray file beside a
# guide, a new screenshot or a developer's notes must never enter a build.
static_files = (
    "assets/guide.md", "assets/guide.en.md", "assets/reference.vcd",
    "assets/selected.svg", "assets/studio.ico",
    "assets/reports/demo_capture_methodology_routed.rpt",
    "assets/reports/demo_capture_timing_summary_routed.rpt",
    "assets/reports/demo_capture_utilization_placed.rpt",
)
files = []
for rel in static_files:
    path = root / rel
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError(f"Unexpected application asset {rel}")
    files.append((str(path), path.parent.relative_to(root).as_posix()))
compiled = root/"build"/"native"
manifest = json.loads((compiled/"modules.json").read_text("utf-8"))
expected = {p.relative_to(root).with_suffix(".pyd").as_posix() for p in (root/"studio").rglob("*.py")}
expected.update(["vs_wave.dll", "vs_webview.dll"])
if set(manifest) != expected:
    raise RuntimeError("The native build does not match the application modules.")
native = []
for name, digest in manifest.items():
    path = compiled/name
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise RuntimeError(f"Native build has changed: {name}")
    native.append((str(path), "native" if name.endswith(".dll") else Path(name).parent.as_posix()))
for asset in ("index.html","editor.js","worker.js","editor.css","codicon.ttf"):
    files.append((str(root/"build/webeditor"/asset), "webeditor"))
for extra, names in {
    "WebView2": ("LICENSE.txt", "NOTICE.txt"),
    "Monaco": ("LICENSE", "ThirdPartyNotices.txt", "@vscode-diff-LICENSE",
               "dompurify-LICENSE", "dompurify-LICENSE-MPL", "marked-LICENSE.md"),
}.items():
    for name in names:
        files.append((str(root/"docs/notices"/extra/name), "notices/"+extra))
import runpy
for rel in runpy.run_path(str(root/"studio/examples.py"))["DEMO_INPUTS"]:
    source = root/"examples"/rel
    files.append((str(source),source.parent.relative_to(root).as_posix()))

for lib in ("nanobind_backend","pyslang"):
    base = Path(find_spec(lib).origin).parent.parent
    for dll in (base/(lib+".libs")).glob("*.dll"):
        files.append((str(dll),lib+".libs"))
    for lic in base.glob(lib+"-*.dist-info/licenses/*"):
        files.append((str(lic),"notices/"+lib))

ic = Path(os.environ["IVERILOG_ROOT"]) if os.environ.get("IVERILOG_ROOT") else Path(shutil.which("iverilog")).parent.parent
for tool in ("iverilog.exe","vvp.exe"):
    files.append((str(ic/"bin"/tool),"iverilog/bin"))
for dll in (ic/"bin").glob("*.dll"):
    files.append((str(dll),"iverilog/bin"))
files.append((str(ic/"lib/ivl"),"iverilog/lib/ivl"))

a = Analysis(
    [str(root/"run_studio.py")], pathex=[str(root),str(root/".deps")], binaries=native, datas=files,
    hiddenimports=["pyslang.pyslang","nanobind_backend","nanobind_backend._nb_backend_v1","PyQt5.QtSvg","PyQt5.QtTest","PyQt5.sip"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=["tkinter","numpy","scipy","matplotlib","PyQt5.QtWebEngineWidgets","IPython","pytest","pandas","sip"],
    noarchive=False, optimize=0,
)
# Use the Python dependency graph for Analysis only. Application modules are native extensions.
a.pure = [row for row in a.pure if row[0] != "studio" and not row[0].startswith("studio.")]
for dest, source, kind in a.datas + a.binaries:
    key = dest.replace(chr(92), "/").lower()
    if key.startswith("studio/") and not key.endswith(".pyd"):
        raise RuntimeError(f"Unexpected application payload {dest}")
pyz = PYZ(a.pure)
settings = dict(
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=False, disable_windowed_traceback=False, icon=str(root/"assets/studio.ico"),
    version=str(root/"version_info.txt"),
)
# The directory build loads the same native components directly on launch.
flavour = os.environ.get("VERILOG_STUDIO_BUILD", "directory")
if flavour not in ("both", "single", "directory"):
    raise ValueError("Unknown Verilog Studio build configuration")
if flavour in ("both", "single"):
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="VerilogStudio", **settings)
if flavour in ("both", "directory"):
    fast = EXE(pyz, a.scripts, [], exclude_binaries=True, name="VerilogStudio", **settings)
    distribution = COLLECT(fast, a.binaries, a.datas, strip=False, upx=False, name="VerilogStudio")
    sys.path.insert(0, str(root))
    from tools.runtime_manifest import record_build
    record_build(Path(distribution.name), distribution.toc)
