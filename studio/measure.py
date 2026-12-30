"""Find transitions and measure known-state digital signals, using integer VCD ticks."""

from __future__ import annotations

import re
from array import array
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from .i18n import tr
from .vcd import Signal, format_fs

QUERIES = {
    "any": tr("任意跳变"),
    "up": tr("上升沿  0 → 1"),
    "down": tr("下降沿  1 → 0"),
    "equal": tr("值等于"),
    "xz": tr("含有 X 或 Z"),
}


def bits_for(text: str, width: int) -> str:
    raw = text.strip().lower().replace("_", "")
    if not raw or len(raw) > 16384:
        raise ValueError(tr("请填写要查找的数值。"))
    if raw in {"x", "z", "'x", "'z", "'0", "'1"}:
        return raw[-1] * width
    m = re.fullmatch(r"(?:(\d{1,6})?'([bhdo])|0([bxo]))?([0-9a-fxz]+)", raw)
    if not m:
        raise ValueError(tr("请输入非负整数或指定位宽的值，例如 7、0x2A、8'b10xz0011。"))
    if m[1] and int(m[1]) != width:
        raise ValueError(tr("字面量位宽须与信号位宽 {0} 一致。", width))
    kind = m[2] or m[3] or "d"
    data = m[4]
    base = {"b": 2, "o": 8, "h": 16, "x": 16, "d": 10}[kind]
    try:
        if base == 10:
            bits = bin(int(data, 10))[2:]
        else:
            step = {2: 1, 8: 3, 16: 4}[base]
            bits = "".join(ch * step if ch in "xz" else f"{int(ch, base):0{step}b}" for ch in data)
    except ValueError:
        raise ValueError(tr("数值与进制不匹配。包含 X 或 Z 时请使用二、八或十六进制。")) from None
    if len(bits) > width:
        discarded = bits[:-width]
        if discarded.strip("0") and not (
            bits[0] in "xz" and not discarded.strip(bits[0]) and bits[-width] == bits[0]
        ):
            raise ValueError(tr("数值超出 {0} 位可表示范围。", width))
        bits = bits[-width:]
    return bits.rjust(width, bits[0] if bits[0] in "xz" else "0")


def _bits(value, width):
    return value.rjust(width, value[0] if value and value[0] in "xz" else "0")


def _frequency(hz):
    for scale, name in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz"), (1, "Hz")):
        if hz >= scale or scale == 1:
            return f"{hz / scale:.7g} {name}"


@dataclass
class Measurement:
    begin: int
    end: int
    width: int
    rises: int = 0
    falls: int = 0
    high: int = 0
    unknown: int = 0
    first_rise: int | None = None
    last_rise: int | None = None
    shortest: int | None = None
    longest: int | None = None
    changes: int = 0
    matched: int = 0
    samples: list[tuple[int, str, str]] = field(default_factory=list)
    points: array = field(default_factory=lambda: array("Q"))

    def labels(self, trace):
        unit = trace.ticks_fs
        length = self.end - self.begin
        stats = [tr("{0:,} 次跳变", self.changes), tr("含 X/Z 的时长 {0}", format_fs(self.unknown * unit))]
        if self.width == 1:
            stats.extend([tr("上升沿 {0:,}", self.rises), tr("下降沿 {0:,}", self.falls)])
            if length and not self.unknown:
                stats.append(tr("高电平占比 {0:.4%}", self.high / length))
        period = []
        if self.rises >= 2:
            fs = (self.last_rise - self.first_rise) * unit
            hz = (self.rises - 1) * 10**15 / fs
            average = fs // (self.rises - 1)
            display = (
                format_fs(average)
                if fs % (self.rises - 1) == 0
                else f"{fs / (self.rises - 1) / 10**6:.7g} ns"
            )
            period = [
                tr("平均周期 {0}", display),
                _frequency(hz),
                tr("最短 {0}", format_fs(self.shortest * unit)),
                tr("最长 {0}", format_fs(self.longest * unit)),
            ]
        return "    ·    ".join(stats), "    ·    ".join(period)


def measure(signal: Signal, first: int, last: int, query="any", value="", cancel=lambda: False, visible=1000):
    if signal.kind in ("real", "realtime", "string") or not signal.track.t:
        raise ValueError(tr("请选择已采样的数字信号。"))
    if first > last or first < 0:
        raise ValueError(tr("所选时段无效。"))
    width = signal.width
    if query not in QUERIES:
        raise ValueError(tr("不支持此查找方式。"))
    if width != 1 and query in ("up", "down"):
        raise ValueError(tr("上升沿和下降沿只适用于单比特信号。"))
    target = bits_for(value, width) if query == "equal" else ""
    result = Measurement(first, last, width)
    track = signal.track
    begin = bisect_left(track.t, first)
    finish = bisect_right(track.t, last)
    if query in ("equal", "xz") and width * max(0, finish - begin) > 500_000_000:
        raise ValueError(tr("所选数据量较大，请先缩小 A、B 游标区间。"))
    start = first
    previous = track.v[begin - 1] if begin > 0 else "x"

    def sample(t, prev, after):
        result.matched += 1
        result.points.append(t)
        if result.matched <= visible:
            result.samples.append((t, prev, after))

    def accumulate(val, elapsed):
        if val == "1":
            result.high += elapsed
        if "x" in val or "z" in val:
            result.unknown += elapsed

    def test(val):
        return (query == "xz" and ("x" in val or "z" in val)) or (
            query == "equal" and _bits(val, width) == target
        )

    if (begin == finish or track.t[begin] != first) and test(previous):
        sample(first, "", previous)
    for i in range(begin, finish):
        if i % 4096 == 0 and cancel():
            raise InterruptedError
        now, new = track.t[i], track.v[i]
        accumulate(previous, now - start)
        start = now
        changed = i > 0 and previous != new and _bits(previous, width) != _bits(new, width)
        rise = fall = False
        if changed:
            result.changes += 1
            rise = width == 1 and previous == "0" and new == "1"
            fall = width == 1 and previous == "1" and new == "0"
            if rise:
                result.rises += 1
                if result.first_rise is None:
                    result.first_rise = now
                if result.last_rise is not None:
                    span = now - result.last_rise
                    result.shortest = min(span, result.shortest or span)
                    result.longest = max(span, result.longest or span)
                result.last_rise = now
            if fall:
                result.falls += 1
        if (
            (query == "any" and changed)
            or (query == "up" and rise)
            or (query == "down" and fall)
            or ((now == first or changed or i == 0) and test(new))
        ):
            sample(now, previous if i > 0 else "", new)
        previous = new
    accumulate(previous, last - start)
    return result
