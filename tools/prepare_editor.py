"""Restore the pinned editor toolchain for developers. Runtime operation is entirely local."""

from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".deps"
SDK = BUILD / "webview"
VERSION = "1.0.4443.33"
DIGEST = "a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b"


def setup_sdk(verify):
    filename = "microsoft.web.webview2." + VERSION + ".nupkg"
    path = SDK / filename
    if not verify and not path.exists():
        SDK.mkdir(parents=True, exist_ok=True)
        url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/" + VERSION + "/" + filename
        with urllib.request.urlopen(url, timeout=90) as response:
            body = response.read(32 * 1024 * 1024)
        if hashlib.sha256(body).hexdigest() != DIGEST:
            raise RuntimeError("Unexpected Microsoft.Web.WebView2 download")
        path.write_bytes(body)
    if hashlib.sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise RuntimeError("Unexpected WebView2 SDK package")
    with zipfile.ZipFile(path) as archive:
        for entry in archive.infolist():
            name = entry.filename
            if entry.is_dir() or not (
                name.startswith(("build/native/include/", "build/native/x64/"))
                or name in ("LICENSE.txt", "NOTICE.txt")
            ):
                continue
            dst = SDK / name
            if not dst.resolve().is_relative_to(SDK.resolve()) or dst.is_symlink():
                raise RuntimeError("Unexpected dependency path")
            data = archive.read(entry)
            if verify:
                if data != dst.read_bytes():
                    raise RuntimeError("SDK file changed: " + name)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
    for name in [
        "build/native/include/WebView2.h",
        "build/native/x64/WebView2LoaderStatic.lib",
        "NOTICE.txt",
        "LICENSE.txt",
    ]:
        if not (SDK / name).is_file():
            raise FileNotFoundError(name)
    print("WebView2 SDK", VERSION)


def setup_editor(verify):
    directory = BUILD / "editor"
    manifests = ("package.json", "package-lock.json")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not verify:
        if not npm:
            raise RuntimeError("Install Node.js with npm first")
        directory.mkdir(parents=True, exist_ok=True)
        for name in manifests:
            shutil.copyfile(ROOT / "web" / name, directory / name)
        subprocess.run(
            [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund", "--cache", str(BUILD / "npm-cache")],
            cwd=directory,
            check=True,
        )
    for name in manifests:
        if (directory / name).read_bytes() != (ROOT / "web" / name).read_bytes():
            raise RuntimeError("Editor dependency manifest changed: " + name)
    packages = json.loads((directory / "package-lock.json").read_text("utf8"))["packages"]
    for name, info in packages.items():
        if name == "" or (info.get("optional") and info.get("os") != ["win32"]):
            continue
        if info.get("cpu") and "x64" not in info["cpu"]:
            continue
        installed = json.loads((directory / name / "package.json").read_text("utf8"))
        if installed["version"] != info["version"]:
            raise RuntimeError("Dependency version differs from the lockfile: " + name)
        print(installed["name"], installed["version"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Check the existing local SDK and packages without network access",
    )
    options = parser.parse_args()
    setup_sdk(options.verify)
    setup_editor(options.verify)
