"""Bounded cursor-range sampling for local CSV and reviewable AI prompts."""

from __future__ import annotations

import csv
import io
import os
import re
import tempfile
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from heapq import merge
from pathlib import Path

from .i18n import tr
from .vcd import RADICES, Signal, Trace


def _series(signal, first, last):
    times = signal.track.t
    for k in range(bisect_right(times, first), bisect_left(times, last)):
        yield times[k]


def safe_cell(text):
    """Prevent signal paths or string variables from becoming spreadsheet formulas."""
    stripped = text.lstrip()
    if stripped.startswith(("=", "+", "-", "@")) and not re.fullmatch(
        r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", stripped
    ):
        return "'" + text
    return text


@dataclass
class Window:
    trace: Trace
    signals: list[Signal]
    radix: int
    radices: dict[str, int]
    a: int
    b: int | None
    start: int
    end: int

    @classmethod
    def from_canvas(cls, c, *, require_b=False):
        t = c.trace
        if not t or not c.signals:
            raise ValueError(tr("请先打开 VCD 并选择待分析的信号。"))
        if t.note:
            raise ValueError(tr("已载入的 VCD 被截断，请先缩短仿真或减少信号。"))
        if c.b is not None:
            start, end = sorted([c.a, c.b])
        elif require_b:
            raise ValueError(tr("请先用左键和右键放置 A、B，圈出要分析的时段。"))
        else:
            start, end = t.begin, t.end
        return cls(t, list(c.signals), c.radix, dict(c.radices), c.a, c.b, start, end)

    def times(self):
        yield self.start
        if self.start == self.end:
            return
        seen = set()
        groups = []
        for s in self.signals:
            if id(s.track) not in seen:
                seen.add(id(s.track))
                groups.append(_series(s, self.start, self.end))
        previous = self.start
        for tick in merge(*groups):
            if tick != previous:
                yield tick
                previous = tick
        yield self.end

    def header(self):
        labels = {n: label for label, n in RADICES.items()}
        return [
            "time_fs",
            "time_" + self.trace.unit() if self.trace.unit() != "fs" else "time_label",
            *[
                tr("{0} [{1}位 {2}]", s.path, s.width, labels[self.radices.get(s.path, self.radix)])
                for s in self.signals
            ],
        ]

    def cells(self, tick):
        display = self.trace.exact(tick)
        if self.trace.unit() != "fs":
            display = display.split()[0]
        return [
            str(tick * self.trace.ticks_fs),
            display,
            *[s.value(tick, self.radices.get(s.path, self.radix)) for s in self.signals],
        ]

    def context(self):
        if self.b is None:
            raise ValueError(tr("请用左键和右键放置 A、B 游标。"))
        if len(self.signals) > 16 or sum(s.width for s in self.signals) > 4096:
            raise ValueError(tr("AI 预览最多 16 根信号、总计 4096 位，请先用“信号”筛选。"))
        table = io.StringIO(newline="")
        writer = csv.writer(table, lineterminator="\n")
        writer.writerow(self.header())
        for n, tick in enumerate(self.times()):
            if n >= 128 or table.tell() > 28000:
                raise ValueError(tr("波形区间过长。请缩小游标范围或减少信号，最多 128 行、28,000 字符。"))
            writer.writerow(self.cells(tick))
        if table.tell() > 28000:
            raise ValueError(tr("波形数据超过 28,000 字符，请减少信号或缩小游标范围。"))
        return (
            tr(
                "本地 VCD 采样。A = {0}，B = {1}，间隔 {2}。按时间升序记录两个端点及所选信号所有跳变时刻，同一时刻取该刻最后记录值。time_fs 单位为飞秒。仅依据这些数据分析。\n",
                self.trace.exact(self.a),
                self.trace.exact(self.b),
                self.trace.exact(self.end - self.start),
            )
            + table.getvalue()
        )

    def write_csv(self, path: Path, cancel=lambda: False):
        if len(self.signals) > 512 or sum(s.width for s in self.signals) > 65536:
            raise ValueError(tr("一次导出最多 512 根信号、总计 65536 位，请先筛选信号。"))
        return write_rows(path, self.trace, self.header(), (self.cells(t) for t in self.times()), cancel)


def write_rows(path, trace, header, rows, cancel):
    """Write either event-based or clocked samples through a replace-on-success file."""
    if path.suffix.lower() != ".csv" or path.resolve() == trace.file.resolve():
        raise ValueError(tr("请选择独立的 CSV 目标文件。"))
    fd, tmp = tempfile.mkstemp(prefix=".wave-", suffix=".tmp", dir=path.parent)
    count = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(map(safe_cell, header))
            for data in rows:
                if count % 128 == 0:
                    if cancel():
                        raise InterruptedError()
                    if fp.tell() > 256 * 1024 * 1024:
                        raise ValueError(tr("CSV 超过 256 MiB，请缩小游标范围或减少信号。"))
                if count >= 1_000_000:
                    raise ValueError(tr("CSV 超过 100 万行，请缩小游标范围。"))
                writer.writerow(map(safe_cell, data))
                count += 1
        if cancel():
            raise InterruptedError()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return count
