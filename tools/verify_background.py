"""Run fixed Verilog Studio QA cases on a new, never-activated Windows desktop.

Only the bundled demo is used. No keyboard, mouse, desktop switching, shell
commands, or service access. If isolation is unavailable, stop before showing
any test window. This module is for developers and is not bundled in the app.
"""

from __future__ import annotations

import argparse
import ctypes as ct
import json
import os
import re
import subprocess
import sys
import time
import uuid
from ctypes import wintypes as win
from pathlib import Path

SOURCE = Path(__file__).resolve()
ROOT = SOURCE.parents[1]


def _check(success):
    if not success:
        raise ct.WinError(ct.get_last_error())


def _windows():
    user = ct.WinDLL("user32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    handle, void = win.HANDLE, ct.c_void_p
    signatures = (
        (user.GetProcessWindowStation, handle),
        (user.GetThreadDesktop, handle, win.DWORD),
        (user.GetUserObjectInformationW, win.BOOL, handle, ct.c_int, void, win.DWORD, void),
        (user.CreateDesktopW, handle, win.LPCWSTR, void, void, win.DWORD, win.DWORD, void),
        (user.CloseDesktop, win.BOOL, handle),
        (kernel.GetCurrentThreadId, win.DWORD),
        (kernel.CreateProcessW, win.BOOL, win.LPCWSTR, win.LPWSTR, void, void, win.BOOL,
         win.DWORD, void, win.LPCWSTR, void, void),
        (kernel.WaitForSingleObject, win.DWORD, handle, win.DWORD),
        (kernel.GetExitCodeProcess, win.BOOL, handle, ct.POINTER(win.DWORD)),
        (kernel.CloseHandle, win.BOOL, handle),
    )
    for func, result, *params in signatures:
        func.argtypes = params
        func.restype = result
    return user, kernel


def _label(user, handle):
    name = ct.create_unicode_buffer(512)
    size = win.DWORD()
    _check(handle and user.GetUserObjectInformationW(handle, 2, name, ct.sizeof(name), ct.byref(size)))
    return name.value


def _verify(user, kernel, desktop):
    if not re.fullmatch(r"StudioQA_[0-9a-f]{32}", desktop) or (
        _label(user, user.GetThreadDesktop(kernel.GetCurrentThreadId())) != desktop
    ):
        raise RuntimeError("QA desktop unavailable. No foreground fallback.")


def _folder_checks(out, release, full, desktop):
    user, kernel = _windows()
    _verify(user, kernel, desktop)
    # Probe the same child process startup mode used by the EXE checks.
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 4
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(SOURCE), "--probe", desktop],
        cwd=ROOT, startupinfo=info, creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    from tools.runtime_manifest import runtime_id
    from tools.verify_exe_resize import check, typing_check
    from tools.verify_portable import digest

    exe = release / "VerilogStudio/VerilogStudio.exe"
    runtime = runtime_id(exe)
    if not runtime or exe.is_symlink():
        raise ValueError("Expected a verified directory build")
    sha = digest(exe)
    result = dict(exe_sha256=sha, runtime_sha256=runtime, isolated=True, completed=[], ok=False)

    def write(name=None):
        if name:
            result["completed"].append(name)
        (out / "background.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")

    write()
    typing_check(out / "input", exe, sha)
    write("input")
    _verify(user, kernel, desktop)
    check(out / "edges", exe, sha, all_edges=True)
    write("edges")
    if full:
        for name, args in (
            ("editor", ["--editor"]),
            ("resize", ["--resize"]),
            ("preview", ["--resize-loop"]),
            ("zh", ["--workbench", "zh"]),
            ("en", ["--workbench", "en"]),
        ):
            _verify(user, kernel, desktop)
            subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "tools/verify_native.py"), str(out / name), *args],
                cwd=ROOT, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            write(name)
    _verify(user, kernel, desktop)
    result["ok"] = digest(exe) == sha and runtime_id(exe) == runtime
    write()
    if not result["ok"]:
        raise RuntimeError("Build changed during verification")


def _launch(out, release, full):
    from tools.verify_portable import environment

    class Startup(ct.Structure):
        _fields_ = [
            ("cb", win.DWORD), ("reserved", win.LPWSTR), ("desktop", win.LPWSTR),
            ("title", win.LPWSTR), ("options", win.DWORD * 8),
            ("show", win.WORD), ("reserved_size", win.WORD), ("extra", ct.c_void_p),
            ("handles", win.HANDLE * 3),
        ]

    class Process(ct.Structure):
        _fields_ = [
            ("process", win.HANDLE), ("thread", win.HANDLE), ("pid", win.DWORD), ("tid", win.DWORD),
        ]

    # Pass only the environment used by portable tests, plus the project's own dependencies.
    env = environment(out)
    env.update(PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / ".deps"))),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               IVERILOG_ROOT=str(release / "VerilogStudio/_internal/iverilog"))
    block = ct.create_unicode_buffer("\0".join(f"{key}={env[key]}" for key in sorted(env, key=str.upper)) + "\0")
    user, kernel = _windows()
    station = _label(user, user.GetProcessWindowStation())
    name = "StudioQA_" + uuid.uuid4().hex
    # No DESKTOP_SWITCHDESKTOP access and no change to the calling thread's desktop.
    handle = user.CreateDesktopW(name, None, None, 0, 0x00C7, None)
    _check(handle)
    try:
        if _label(user, handle) != name:
            raise RuntimeError("Could not validate QA desktop")
        startup, process = Startup(), Process()
        startup.cb = ct.sizeof(startup)
        startup.desktop = station + "\\" + name
        args = [sys.executable, "-B", "-I", "-X", "utf8", str(SOURCE), str(out), "--dist", str(release),
                "--worker", name]
        if full:
            args.append("--full")
        command = ct.create_unicode_buffer(subprocess.list2cmdline(args))
        # Python's STARTUPINFO does not expose lpDesktop.
        _check(kernel.CreateProcessW(sys.executable, command, None, None, False,
                                     subprocess.CREATE_NO_WINDOW | 0x400, block, str(ROOT),
                                     ct.byref(startup), ct.byref(process)))
        kernel.CloseHandle(process.thread)
        try:
            while True:
                status = kernel.WaitForSingleObject(process.process, 1000)
                if status == 0:
                    break
                if status != 258:  # WAIT_TIMEOUT
                    raise RuntimeError("QA process wait failed")
            code = win.DWORD()
            _check(kernel.GetExitCodeProcess(process.process, ct.byref(code)))
            if code.value:
                raise RuntimeError(f"Background checks failed ({code.value}). See {out}")
        finally:
            kernel.CloseHandle(process.process)
    finally:
        _check(user.CloseDesktop(handle))


def main():
    if os.name != "nt" or not __debug__:
        raise SystemExit("Requires Windows with Python assertions enabled")
    if len(sys.argv) == 3 and sys.argv[1] == "--probe":
        _verify(*_windows(), sys.argv[2])
        return
    sys.path[:0] = [str(ROOT), str(ROOT / ".deps")]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New test directory inside the project's outputs folder")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist", help="Directory build location")
    parser.add_argument("--full", action="store_true", help="Also run local native editor and workbench checks")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    opt = parser.parse_args()
    out, release = opt.output.resolve(), opt.dist.resolve()
    if (not out.is_relative_to(ROOT / "outputs") or out == ROOT / "outputs"
            or not release.is_relative_to(ROOT) or out.is_relative_to(release)
            or not (release / "VerilogStudio/VerilogStudio.exe").is_file()
            or (release / "VerilogStudio").is_junction()
            or (release / "VerilogStudio").is_symlink()):
        parser.error("Use a local folder build and a separate output folder below outputs/")
    if opt.worker:
        _verify(*_windows(), opt.worker)
        try:
            _folder_checks(out, release, opt.full, opt.worker)
        except Exception as err:
            (out / "background-error.txt").write_text(type(err).__name__ + "\n", encoding="ascii")
            raise
        return
    out.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    _launch(out, release, opt.full)
    proof = json.loads((out / "background.json").read_text("utf8"))
    if not proof.get("ok") or not proof.get("isolated"):
        raise RuntimeError("Unverified background checks")
    print("PASS background", ", ".join(proof["completed"]), f"({time.monotonic()-started:.1f} s)")


if __name__ == "__main__":
    main()
