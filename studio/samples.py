"""Stepwise digital values with fixed-point scaling and coarse extrema caches."""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .i18n import tr

CHUNK = 128
NAN = float("nan")


def real_signal(sig):
    return sig.kind in ("real", "realtime", "shortreal") or bool(
        sig.track.v and sig.track.v[0].startswith("r")
    )


@dataclass(frozen=True)
class Style:
    mode: str = "u"
    fraction: int = 0
    auto: bool = True

    def check(self, sig):
        if self.mode not in ("s", "u", "r") or type(self.auto) is not bool:
            raise ValueError(tr("数值曲线模式无效。"))
        if (self.mode == "r") != real_signal(sig) or sig.kind == "string":
            raise ValueError(tr("显示模式与信号类型不匹配。"))
        if self.mode != "r" and not 1 <= sig.width <= 64:
            raise ValueError(tr("数值曲线支持 1～64 位数字信号和实数。"))
        maxbits = 0 if self.mode == "r" else sig.width
        if type(self.fraction) is not int or not 0 <= self.fraction <= maxbits:
            raise ValueError(tr("定点小数位数超出范围。"))
        return self

    def title(self, sig):
        if self.mode == "r":
            return tr("实数")
        return (
            (tr("有符号") if self.mode == "s" else tr("无符号"))
            + tr(" {0} 位", sig.width)
            + (tr(" · {0} 位小数", self.fraction) if self.fraction else "")
        )

    def scaled(self, bits, width):
        if self.mode == "r":
            try:
                x = float(bits[1:]) if bits.startswith("r") else NAN
                return x if math.isfinite(x) and abs(x) <= 1e140 else NAN
            except ValueError:
                return NAN
        if not bits or len(bits) > width or not bits[0] in "01" or "x" in bits or "z" in bits:
            return NAN
        try:
            value = int(bits, 2)
        except ValueError:
            return NAN
        if self.mode == "s" and value & (1 << (width - 1)):
            value -= 1 << width
        return value

    def label(self, bits, width, compact=False):
        x = self.scaled(bits, width)
        if x != x:
            return "Z" if bits and bits.strip("z") == "" else "X"
        if self.mode == "r":
            return f"{x:.6g}" if compact else bits[1:]
        if self.fraction:
            with localcontext() as ctx:
                ctx.prec = 90
                s = format(Decimal(x) / Decimal(1 << self.fraction), "f")
        else:
            s = str(x)
        if compact and len(s) > 8:
            return f"{x / (1 << self.fraction):.5g}"
        return s


@dataclass
class Stats:
    minimum: float | None = None
    maximum: float | None = None
    mean: float | None = None
    rms: float | None = None
    known: int = 0
    unknown: int = 0


def extrema(data, lo, hi):
    mn, mx = math.inf, -math.inf
    bad = False
    for i in range(lo, hi):
        y = data[i]
        if y < mn:
            mn = y
        if y > mx:
            mx = y
        if y != y:
            bad = True
    return mn, mx, bad


class Series:
    def __init__(self, sig, style, cancel=lambda: False):
        self.style = style.check(sig)
        self.sig = sig
        self.t = sig.track.t
        self.y = values = array("d")
        self.blocks = []
        factor = 1 / (1 << style.fraction)
        for i, v in enumerate(sig.track.v):
            if not i % 2048 and cancel():
                raise InterruptedError
            values.append(style.scaled(v, sig.width) * factor)
        for i in range(0, len(values), CHUNK):
            if not i % 8192 and cancel():
                raise InterruptedError
            self.blocks.append(extrema(values, i, min(len(values), i + CHUNK)))

    def summary(self, lo, hi):
        """Inclusive/exclusive sample indices. Missing portion preceding first value is unknown."""
        gap = lo < 0
        lo = max(0, lo)
        if hi - lo < CHUNK * 2:
            a, b, bad = extrema(self.y, lo, hi)
            return a, b, gap or bad
        left = (lo + CHUNK - 1) // CHUNK
        right = hi // CHUNK
        a, b, bad = extrema(self.y, lo, left * CHUNK)
        c, d, tail = extrema(self.y, right * CHUNK, hi)
        gap |= bad or tail
        a, b = min(a, c), max(b, d)
        for i in range(left, right):
            low, high, bad = self.blocks[i]
            if low < a:
                a = low
            if high > b:
                b = high
            gap |= bad
        return a, b, gap

    def limits(self, start, end):
        if self.style.mode == "r" or self.style.auto:
            lo, hi, _ = self.summary(bisect_right(self.t, start) - 1, bisect_right(self.t, end))
            if not math.isfinite(lo):
                return -1, 1
            if lo == hi:
                amount = max(abs(lo) * 0.1, 1 / (1 << self.style.fraction))
                return lo - amount, hi + amount
            return lo, hi
        signed = self.style.mode == "s"
        scale = 1 << self.style.fraction
        base = (1 << (self.sig.width - 1)) if signed else 0
        return -base / scale, ((1 << self.sig.width) - 1 - base) / scale

    def columns(self, start, span, pixels):
        """Per-pixel step envelopes. Preserve a short event even when it starts and ends in the same pixel."""
        t, y = self.t, self.y
        pos = bisect_right(t, start)
        exact = type(start) is int and type(span) is int
        scale = span / pixels
        for x in range(pixels):
            prior = pos - 1
            boundary = start + ((x + 1) * span // pixels if exact else (x + 1) * scale)
            pos = bisect_right(t, boundary, pos)
            val = y[prior] if prior >= 0 else NAN
            if pos == prior + 1:
                yield val, val, val, val, val != val
            else:
                a, b, gap = self.summary(prior, pos)
                yield val, y[pos - 1], a, b, gap

    def stats(self, start, end, cancel=lambda: False):
        if start >= end:
            raise ValueError(tr("统计区间必须跨越至少一个时间步。"))
        t, y = self.t, self.y
        idx = bisect_right(t, start) - 1
        stop = bisect_left(t, end)
        total = 0
        mn, mx = math.inf, -math.inf
        acc = sq = 0.0
        for i in range(idx, stop):
            if not i % 4096 and cancel():
                raise InterruptedError
            if i < 0:
                continue
            d = min(t[i + 1] if i + 1 < len(t) else end, end) - max(t[i], start)
            v = y[i]
            if d <= 0 or not math.isfinite(v):
                continue
            total += d
            if v < mn:
                mn = v
            if v > mx:
                mx = v
            acc += v * d
            sq += v * v * d
        if not total:
            return Stats(unknown=end - start)
        return Stats(mn, mx, acc / total, math.sqrt(sq / total), total, end - start - total)
