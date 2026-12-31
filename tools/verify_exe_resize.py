"""Exercise real border notifications on a freshly launched copy of the shipped EXE.

Only the unique window of the isolated demonstration project is addressed.
Do not send keyboard/mouse input or change user, display or simulator settings.
"""

from __future__ import annotations

import argparse
import ctypes as ct
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from ctypes import wintypes as win
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.examples import EXAMPLES
from studio.jobqueue import _times
from tools.runtime_manifest import runtime_id
from tools.verify_portable import digest, environment


def load_since(before, after):
    return round(100 * (1 - (after[0] - before[0]) / max(1, after[1] - before[1])), 1)


def typing_check(out, exe, expected):
    """Measure the release process through a complete input round trip."""
    if os.name != "nt" or not __debug__ or digest(exe) != expected:
        raise ValueError("Run the Windows test with assertions and the tested EXE digest")
    runtime = runtime_id(exe)
    out.mkdir(parents=True, exist_ok=False)
    env = environment(out)
    target = out / "demo"
    cpu = _times()
    start = time.perf_counter_ns()
    subprocess.run([str(exe), "--self-test-startup", str(target)], env=env, cwd=out,
                   check=True, timeout=180)
    proof = json.loads((target / "startup.json").read_text("utf8"))
    assert proof["ok"] and proof["frozen"]
    stages = ("shown", "project", "editor", "input", "undo", "restored")
    # Windows perf_counter_ns is a system-wide clock shared by both processes.
    ms = {key: round((proof["stamps"][key] - start) / 1e6, 3) for key in stages}
    assert ms["shown"] > 0 and list(ms.values()) == sorted(ms.values())
    ms["first_edit"] = round((proof["stamps"]["first_edit"] - start) / 1e6, 3)
    assert ms["project"] <= ms["first_edit"] <= ms["input"]
    assert digest(exe) == expected and runtime == runtime_id(exe)
    report = dict(version=proof["version"], exe_sha256=expected, runtime_sha256=runtime,
                  ms=ms, local=proof["local"], system_cpu=load_since(cpu, proof["cpu_at_input"]), ok=True)
    (out / "typing.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    print("PASS launch to local Unicode input and undo (ms)", ms, flush=True)


def check(out, exe, expected, all_edges=False, scale=1.0, startup_only=False):
    if os.name != "nt" or not __debug__:
        raise RuntimeError("Requires Windows and Python without -O")
    if len(expected) != 64 or expected != digest(exe):
        raise ValueError("Provide the tested EXE's SHA-256 digest")
    out.mkdir(exist_ok=False, parents=True)
    project = out / ("窗口检查 " + uuid.uuid4().hex)
    copies = {}
    for name in EXAMPLES["pulse_counter"]:
        src = ROOT / "examples/pulse_counter" / name
        dst = project / name
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dst)
        if name.endswith((".v", ".sv", ".xdc")):
            copies[dst] = digest(dst)
    env = environment(out)
    env["QT_SCALE_FACTOR"] = str(scale)
    user = ct.WinDLL("user32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)

    def fn(lib, name, restype, *args):
        f = getattr(lib, name)
        f.argtypes = args
        f.restype = restype
        return f

    H = win.HWND
    P = ct.POINTER
    D = win.DWORD
    C = ct.c_size_t
    W = win.WCHAR
    visible = fn(user, "IsWindowVisible", win.BOOL, H)
    parent = fn(user, "GetParent", H, H)
    find = fn(user, "FindWindowW", H, win.LPCWSTR, win.LPCWSTR)
    pid_for = fn(user, "GetWindowThreadProcessId", D, H, P(D))
    op = fn(kernel, "OpenProcess", win.HANDLE, D, win.BOOL, D)
    query = fn(kernel, "QueryFullProcessImageNameW", win.BOOL, win.HANDLE, D, P(W), P(D))
    close = fn(kernel, "CloseHandle", win.BOOL, win.HANDLE)
    set_rect = fn(user, "SetWindowPos", win.BOOL, H, H, ct.c_int, ct.c_int, ct.c_int, ct.c_int, win.UINT)
    rect = fn(user, "GetWindowRect", win.BOOL, H, P(win.RECT))
    client_rect = fn(user, "GetClientRect", win.BOOL, H, P(win.RECT))
    post = fn(user, "PostMessageW", win.BOOL, H, win.UINT, C, ct.c_ssize_t)
    send = fn(user, "SendMessageTimeoutW", ct.c_ssize_t, H, win.UINT, C, ct.c_ssize_t, win.UINT, win.UINT, P(C))
    callback = ct.WINFUNCTYPE(win.BOOL, H, ct.c_ssize_t)
    children = fn(user, "EnumChildWindows", win.BOOL, H, callback, ct.c_ssize_t)
    fn(user, "SetProcessDPIAware", win.BOOL)()

    def verify_process(hwnd):
        pid = D()
        if not pid_for(hwnd, ct.byref(pid)):
            return False
        handle = op(0x1000, False, pid.value)
        if not handle:
            return False
        try:
            buf = ct.create_unicode_buffer(32768)
            size = D(len(buf))
            return bool(query(handle, 0, buf, ct.byref(size))) and Path(buf.value).resolve() == exe
        finally:
            close(handle)

    def dims(h):
        r = win.RECT()
        if not rect(h, ct.byref(r)):
            raise ct.WinError(ct.get_last_error())
        return r

    def size(r):
        return (r.right - r.left, r.bottom - r.top)

    def pages():
        bounds = []

        @callback
        def visit(child, _):
            if parent(child) == hwnd and visible(child):
                r = win.RECT()
                if rect(child, ct.byref(r)) and min(size(r)) > 0:
                    bounds.append(size(r))
            return 1

        children(hwnd, visit, 0)
        return bounds

    def transmit(code, arg=0, data=0):
        result = C()
        if not send(hwnd, code, arg, data, 0x22, 5000, ct.byref(result)):
            raise ct.WinError(ct.get_last_error())

    def await_condition(test, seconds=15):
        end = time.monotonic() + seconds
        while True:
            if child.poll() is not None:
                raise RuntimeError(f"Unexpected exit {child.returncode}")
            result = test()
            if result:
                return result
            if time.monotonic() >= end:
                raise TimeoutError("Test window did not reach expected state")
            time.sleep(0.025)

    title = project.name + "  —  Verilog Studio"
    assert not find(None, title)
    report = {"exe_sha256": expected, "scale": scale, "ok": False, "changes": []}
    if not startup_only:
        report["runtime_sha256"] = runtime_id(exe)

    def record():
        (out / "exe_resize.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")

    record()
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 4  # SW_SHOWNOACTIVATE
    cpu = _times()
    started = time.perf_counter()
    child = subprocess.Popen([str(exe), str(project)], cwd=out, env=env, startupinfo=startup)
    hwnd = None
    try:
        hwnd = await_condition(lambda: find(None, title), 120)
        assert verify_process(hwnd) and visible(hwnd)
        project_ms = round((time.perf_counter() - started) * 1000, 2)
        await_condition(lambda: len(pages()) == 1, 60)
        editor_ms = round((time.perf_counter() - started) * 1000, 2)
        report.update(project_window_ms=project_ms, editor_child_ms=editor_ms,
                      startup_cpu=load_since(cpu, _times()))
        print('Launch to project and visible editor child (ms)', project_ms, editor_ms, flush=True)
        time.sleep(0.65)
        origin = dims(hwnd)
        if not startup_only:
            assert set_rect(hwnd, None, origin.left, origin.top, round(1460 * scale), round(938 * scale), 0x214)
            time.sleep(0.55)
        origin = dims(hwnd)
        start = pages()
        assert len(start) == 1
        # Probe the minimum track size on the dedicated test window. It
        # depends on the work area and can be smaller on a compact desktop.
        minmax = (win.POINT * 5)()
        transmit(0x24, 0, ct.addressof(minmax))
        client = win.RECT()
        assert client_rect(hwnd, ct.byref(client))
        cw, ch = size(client)
        ow, oh = size(origin)
        min_w = max(round(800 * scale), minmax[3].x - (ow - cw))
        min_h = max(round(450 * scale), minmax[3].y - (oh - ch))
        report["min_client"] = [min_w, min_h]
        travel_x = min(19 * 12 * scale, cw - min_w - 4 * scale)
        travel_y = min(11 * 12 * scale, ch - min_h - 4 * scale)
        if not startup_only and min(travel_x, travel_y) < 12 * scale:
            raise RuntimeError("Not enough display area for 12 distinct steps at this scale")
        report.update(start=size(origin), editor_initial=start[0], client=[cw, ch], travel=[travel_x, travel_y])
        print("Dedicated demo window and editor", size(origin), start, flush=True)
        edges = range(1, 9) if all_edges else (8, 2, 6, 4)
        for edge in (() if startup_only else edges):
            seen = set()
            changed = set()
            transmit(0x231)
            try:
                for i in [*range(1, 13), *range(11, -1, -1)]:
                    # Win32 WMSZ values. Keep the opposite edge fixed, including on fractional DPI.
                    dx, dy = round(i * travel_x / 12), round(i * travel_y / 12)
                    r = win.RECT(
                        origin.left + (dx if edge in (1, 4, 7) else 0),
                        origin.top + (dy if edge in (3, 4, 5) else 0),
                        origin.right - (dx if edge in (2, 5, 8) else 0),
                        origin.bottom - (dy if edge in (6, 7, 8) else 0),
                    )
                    transmit(0x214, edge, ct.addressof(r))
                    assert set_rect(hwnd, None, r.left, r.top, *size(r), 0x214)
                    transmit(0)
                    time.sleep(0.024)
                    now = pages()
                    assert len(now) == 1 and min(now[0]) > 0, now
                    seen.add(size(dims(hwnd)))
                    changed.add(now[0])
            finally:
                transmit(0x232)
            await_condition(lambda: pages() == start)
            assert size(dims(hwnd)) == size(origin)
            row = dict(edge=edge, steps=24, window_sizes=len(seen), editor_sizes=len(changed))
            report["changes"].append(row)
            print(row, flush=True)
            record()
            assert len(seen) >= 10 and len(changed) >= 8
        report["restored"] = pages() == start
    finally:
        if hwnd and find(None, title) == hwnd and verify_process(hwnd):
            assert post(hwnd, 0x10, 0, 0)
            report["exit_code"] = child.wait(timeout=60)
            record()
    assert report["exit_code"] == 0
    assert all(digest(f) == sha for f, sha in copies.items())
    assert digest(exe) == expected
    if not startup_only:
        assert runtime_id(exe) == report["runtime_sha256"]
    report.update(inputs_unchanged=len(copies), ok=True)
    record()
    print("PASS", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("exe", type=Path)
    parser.add_argument("sha256")
    parser.add_argument(
        "--all-edges", action="store_true", help="Also exercise the left and top borders and other corners"
    )
    parser.add_argument(
        "--scale", type=float, choices=(1.0, 1.25, 1.5, 2.0), default=1.0, help="Scale only the test window"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--startup", action="store_true", help="Measure project and editor visibility without resizing")
    mode.add_argument("--typing", action="store_true", help="Measure first input and undo in a fresh demo")
    opts = parser.parse_args()
    args = opts.out.resolve(), opts.exe.resolve(strict=True), opts.sha256.lower()
    if opts.typing:
        if opts.all_edges or opts.scale != 1.0:
            parser.error("--typing cannot be combined with resize options")
        typing_check(*args)
    else:
        check(*args, opts.all_edges, opts.scale, opts.startup)
