"""Build the Win64 native components with MSVC. No change to global PATH."""

from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "native"
WORK = ROOT / "build" / "msvc"
SDK = ROOT / ".deps" / "webview" / "build" / "native"
PYTOOLS = ROOT / ".deps" / "build-tools"
SOURCES = ROOT / "studio"
CONFIG = Path(__file__).read_bytes()


def compiler_environment():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise RuntimeError("This build target requires Windows x64 with 64-bit Python.")
    if os.environ.get("VSCMD_ARG_TGT_ARCH") == "x64" and shutil.which("cl.exe"):
        env = dict(os.environ)
    else:
        vc = os.environ.get("VS_VCVARS64")
        if not vc:
            where = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
            result = subprocess.check_output(
                [
                    str(where),
                    "-latest",
                    "-prerelease",
                    "-products",
                    "*",
                    "-requires",
                    "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                    "-property",
                    "installationPath",
                    "-utf8",
                ]
            )
            vc = str(Path(result.decode("utf-8-sig").strip()) / "VC/Auxiliary/Build/vcvars64.bat")
        if not Path(vc).is_file() or any(c in vc for c in ('"', "%", "&", "|", "\r", "\n")):
            raise RuntimeError("MSVC x64 not found. Set VS_VCVARS64 to vcvars64.bat.")
        # Read the compiler's own environment. No file operations are delegated to cmd.
        cmd = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
        data = subprocess.check_output(
            f'"{cmd}" /d /u /c call "%VS_ENV_SCRIPT%" >nul && set', executable=cmd,
            env=dict(os.environ, VS_ENV_SCRIPT=vc),
        ).decode("utf-16le")
        env = {
            k.upper(): v
            for k, v in (
                line.split("=", 1) for line in data.splitlines() if "=" in line and not line.startswith("=")
            )
        }
    env["TEMP"] = env["TMP"] = str(WORK)
    env["PYTHONPATH"] = os.pathsep.join((str(PYTOOLS), str(ROOT / ".deps")))
    env["PYTHONUTF8"] = "1"
    return env


def run(command, env):
    cp = subprocess.run(
        [str(s) for s in command], env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    output = cp.stdout.decode("utf8", "replace")
    if cp.returncode:
        raise RuntimeError(str(command[0]) + " failed\n" + output[-3800:])
    return output


def compile_one(src, env, force=False):
    relative = src.relative_to(ROOT)
    extension = src.suffix == ".py"
    name = src.stem
    dst = OUT / relative.with_suffix(".pyd") if extension else OUT / ("vs_" + name + ".dll")
    dst.parent.mkdir(parents=True, exist_ok=True)
    prefix = WORK / "_".join(relative.with_suffix("").parts)
    digest = hashlib.sha256(
        CONFIG + src.read_bytes() + sys.version.encode() + env.get("VCTOOLSVERSION", "").encode()
    )
    if extension:
        sys.path.insert(0, str(PYTOOLS)) if str(PYTOOLS) not in sys.path else None
        import Cython

        digest.update(Cython.__version__.encode())
    elif name == "webview":
        digest.update((SDK / "include/WebView2.h").read_bytes())
        digest.update((SDK / "x64/WebView2LoaderStatic.lib").read_bytes())
    stamp = prefix.with_suffix(".stamp")
    if (
        not force
        and stamp.is_file()
        and dst.is_file()
        and stamp.read_text() == digest.hexdigest() + ":" + hashlib.sha256(dst.read_bytes()).hexdigest()
    ):
        return 0
    args = [
        "/MD" if extension else "/MT",
        "/utf-8",
        "/EHsc",
        "/O2",
        "/LD",
        "/guard:cf",
        "/Gy",
        "/DNDEBUG",
        "/nologo",
        "/bigobj",
        "/Fo" + str(prefix) + ".obj",
    ]
    link = [
        "/INCREMENTAL:NO",
        "/OPT:REF",
        "/OPT:ICF",
        "/DYNAMICBASE",
        "/NXCOMPAT",
        "/GUARD:CF",
        "/IMPLIB:" + str(prefix) + ".lib",
    ]
    if extension:
        compiled = prefix.with_suffix(".c")
        module = ".".join((relative.parent if name == "__init__" else relative.with_suffix("")).parts)
        run(
            [
                sys.executable,
                "-m",
                "cython",
                "-3",
                "--no-docstrings",
                "--module-name",
                module,
                "-X",
                "annotation_typing=False,emit_code_comments=False,binding=True",
                "-o",
                compiled,
                relative,
            ],
            env,
        )
        args += ["/I" + sysconfig.get_path("include"), str(compiled)]
        link.append("/LIBPATH:" + str(Path(sys.base_prefix) / "libs"))
    else:
        args += ["/std:c++17", "/W4", "/permissive-", str(src)]
        if name == "webview":
            args += ["/I" + str(SDK / "include")]
            link.extend(
                [
                    str(SDK / "x64/WebView2LoaderStatic.lib"),
                    "user32.lib",
                    "ole32.lib",
                    "shlwapi.lib",
                    "version.lib",
                    "advapi32.lib",
                    "shell32.lib",
                    "oleaut32.lib",
                    "runtimeobject.lib",
                ]
            )
    cmd = shutil.which("cl.exe", path=env.get("PATH", env.get("Path")))
    if not cmd:
        raise RuntimeError("MSVC not found in the x64 build environment")
    temp = prefix.with_suffix(dst.suffix)
    report = run([cmd, *args, "/link", *link, "/OUT:" + str(temp)], env)
    prefix.with_suffix(".log").write_text(report, encoding="utf8")
    temp.replace(dst)
    stamp.write_text(
        digest.hexdigest() + ":" + hashlib.sha256(dst.read_bytes()).hexdigest(), encoding="ascii"
    )
    print("compiled", dst.relative_to(ROOT), flush=True)
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="+", help="File paths relative to the project")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--force", action="store_true")
    opts = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    env = compiler_environment()
    if opts.only:
        sources = [ROOT / name for name in opts.only]
    else:
        sources = [ROOT / "native/wave.cpp", ROOT / "native/webview.cpp", *sorted(SOURCES.rglob("*.py"))]
    with ThreadPoolExecutor(max_workers=max(1, min(6, opts.jobs))) as jobs:
        n = sum(jobs.map(lambda src: compile_one(src, env, opts.force), sources))
    print(f"Compiled {n}, unchanged {len(sources) - n}.")
    if not opts.only:
        records = {}
        for src in sources:
            dst = (
                OUT / src.relative_to(ROOT).with_suffix(".pyd")
                if src.suffix == ".py"
                else OUT / ("vs_" + src.stem + ".dll")
            )
            records[dst.relative_to(OUT).as_posix()] = hashlib.sha256(dst.read_bytes()).hexdigest()
        (OUT / "modules.json").write_text(json.dumps(records, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
