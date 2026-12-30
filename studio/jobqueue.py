"""Process-safe FIFO for Vivado tools. Timers only run while a real job is waiting."""

from __future__ import annotations

import ctypes
import math
import os
import re
from contextlib import contextmanager
from ctypes import Structure, byref, c_double, c_uint32, c_ulonglong, c_void_p
from pathlib import Path
from time import monotonic
from uuid import uuid4

from .i18n import tr
from .storage import app_home

LIMIT = 70.0
_TICKET = re.compile(r"(\d{16,20})-[a-f0-9]{32}\.vsq\Z")
_MAGIC = b"VerilogStudio.vivado.ticket.1\n"


def _times():
    if os.name == "nt":
        idle, kernel, user = c_ulonglong(), c_ulonglong(), c_ulonglong()
        if not ctypes.windll.kernel32.GetSystemTimes(byref(idle), byref(kernel), byref(user)):
            raise OSError(tr("Windows CPU 时间读取失败。"))
        return idle.value, kernel.value + user.value
    line = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()
    values = list(map(int, line[1:9]))
    return values[3] + values[4], sum(values)


def _pause(cancel, delay):
    if cancel.wait(delay):
        raise InterruptedError()


def _all_groups(cancel, interval):
    """PDH spans all processor groups on large Windows workstations."""

    class Value(Structure):
        _fields_ = [("status", c_uint32), ("number", c_double)]

    query, counter = c_void_p(), c_void_p()
    pdh = ctypes.windll.pdh

    def checked(status):
        if status:
            raise OSError(tr("Windows CPU 计数器异常 0x{0:08X}", status & 0xFFFFFFFF))

    checked(pdh.PdhOpenQueryW(None, 0, byref(query)))
    try:
        checked(
            pdh.PdhAddEnglishCounterW(
                query, r"\Processor Information(_Total)\% Processor Time", 0, byref(counter)
            )
        )
        checked(pdh.PdhCollectQueryData(query))
        _pause(cancel, interval)
        checked(pdh.PdhCollectQueryData(query))
        value = Value()
        checked(pdh.PdhGetFormattedCounterValue(counter, 0x200, None, byref(value)))
        if value.status not in (0, 1):
            raise OSError(tr("CPU 计数器样本不可用。"))
        return value.number
    finally:
        pdh.PdhCloseQuery(query)


def sample(cancel, interval=1.0):
    if os.name == "nt" and ctypes.windll.kernel32.GetActiveProcessorGroupCount() > 1:
        return _all_groups(cancel, interval)
    idle, total = _times()
    _pause(cancel, interval)
    idle2, total2 = _times()
    delta = total2 - total
    if delta <= 0 or not 0 <= idle2 - idle <= delta:
        raise OSError(tr("CPU 计数器暂不可用。"))
    return 100 * (delta - (idle2 - idle)) / delta


def _lock(f):
    if os.name == "nt":
        import msvcrt

        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def _guard(home, cancel):
    with (home / "fifo.guard").open("a+b", buffering=0) as f:
        while True:
            try:
                _lock(f)
                break
            except (BlockingIOError, PermissionError):
                _pause(cancel, 0.12)
        yield


def _ahead(home, mine=None):
    # Each ticket keeps a kernel file lock throughout the run. A crash releases that lock.
    for path in home.glob("*.vsq"):
        if not _TICKET.fullmatch(path.name) or (mine and path.name >= mine.name):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open("r+b", buffering=0) as f:
                _lock(f)
                if f.read(len(_MAGIC)) != _MAGIC:
                    continue
            path.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
        except (PermissionError, BlockingIOError):
            yield path


class VivadoSlot:
    def __init__(self, cancel, log, stage, home=None):
        self.cancel = cancel
        self.log = log
        self.stage = stage
        self.home = Path(home) if home else app_home() / "vivado-queue"
        self.seconds = 0.0
        self.samples = []
        self.ticket = None
        self.handle = None

    def _progress(self, message):
        self.stage(message)
        self.log("▶ " + message)

    def __enter__(self):
        begin = monotonic()
        if self.cancel.is_set():
            raise InterruptedError()
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            with _guard(self.home, self.cancel):
                others = list(_ahead(self.home))
                n = max((int(p.name.split("-")[0]) for p in others), default=0) + 1
                path = self.home / f"{n:016d}-{uuid4().hex}.vsq"
                self.handle = path.open("x+b", buffering=0)
                self.ticket = path
                self.handle.write(_MAGIC)
                _lock(self.handle)
            last = None
            while True:
                if self.cancel.is_set():
                    raise InterruptedError()
                with _guard(self.home, self.cancel):
                    count = sum(1 for _ in _ahead(self.home, self.ticket))
                if not count:
                    break
                if last != count:
                    last = count
                    self._progress(tr("Vivado 排队第 {0} 位，前方 {1} 项。可停止等待。", count + 1, count))
                _pause(self.cancel, 1)
            return self
        except BaseException:
            self.release()
            raise
        finally:
            self.seconds += monotonic() - begin

    def wait_cpu(self):
        begin = monotonic()
        failures = 0
        last_note = -60
        entered = False
        try:
            while True:
                if self.cancel.is_set():
                    raise InterruptedError()
                if not entered and not failures:
                    self.stage(tr("正在采样整机 CPU…"))
                try:
                    value = sample(self.cancel)
                    if not math.isfinite(value) or not 0 <= value <= 100:
                        raise OSError(tr("CPU 样本异常。"))
                except InterruptedError:
                    raise
                except (OSError, AttributeError) as exc:
                    failures += 1
                    if failures >= 3:
                        raise ValueError(tr("未能可靠读取 CPU，未启动 Vivado。{0}", exc)) from exc
                    self._progress(tr("CPU 采样不可用，正在重新采样…"))
                    _pause(self.cancel, 1)
                    continue
                if value < LIMIT:
                    self.samples.append(round(value, 3))
                    self.log(tr("▶ 整机 CPU {0:.2f}% < 70%    ·    Vivado 队首任务放行", value))
                    return
                status = tr("排队等待 CPU 降至 70% 以下    ·    当前 {0:.1f}%", value)
                if not entered or monotonic() - last_note > 30:
                    self.stage(status)
                    self.log("▶ " + status)
                    last_note = monotonic()
                    entered = True
                _pause(self.cancel, 2)
        finally:
            self.seconds += monotonic() - begin

    def release(self):
        if self.handle:
            self.handle.close()
            self.handle = None
        if self.ticket:
            try:
                self.ticket.unlink(missing_ok=True)
            except OSError:
                pass
            self.ticket = None

    def __exit__(self, *_):
        self.release()
