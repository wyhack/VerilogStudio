"""Local ready/valid checks using pre-edge samples, with explicit four-state uncertainty."""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from .i18n import tr
from .vcd import Signal, Trace, formatted
from .wave_data import write_rows

TITLES = {
    "reset": tr("复位"),
    "idle": tr("空闲"),
    "stall": tr("反压"),
    "transfer": tr("传输"),
    "unknown": tr("控制不定"),
    "gap": tr("时钟不定"),
}
FILTERS = {
    "all": tr("全部采样"),
    "problems": tr("违例与疑点"),
    "transfer": tr("仅传输"),
    "stall": tr("仅反压"),
}
MAX_DISPLAY = 500


def digital(sig):
    return bool(sig.track.t) and sig.kind not in {"real", "realtime", "string", "event"}


def suggest(signals, active=None):
    """Suggest one same-scope channel. No fuzzy assignment across unrelated buses."""
    eligible = [s for s in signals if digital(s)]
    keys = {s.path.lower(): s for s in eligible}
    groups = []
    for s in eligible:
        if s.width != 1 or not s.name.lower().endswith("valid"):
            continue
        stem = s.path.lower()[:-5]
        ready = keys.get(stem + "ready")
        if ready is None or ready.width != 1:
            continue
        group = {
            "valid": s,
            "ready": ready,
            "data": keys.get(stem + "data"),
            "extra": keys.get(stem + "last"),
        }
        output = bool(re.match(r"(?:m_|out_|m\d+_|o_)", s.name.lower()))
        rank = (not any(x is active for x in group.values() if x), s.path.count("."), not output, s.path)
        groups.append((rank, group))
    result = min(groups, key=lambda pair: pair[0])[1] if groups else {}
    scope = result.get("valid", active)
    parent = scope.path.rpartition(".")[0] if scope else ""

    def choose(names):
        nearby = [s for s in eligible if s.width == 1 and s.name.lower() in names]
        return min(
            nearby,
            key=lambda s: (
                s.path.rpartition(".")[0] != parent,
                s.path.count("."),
                names.index(s.name.lower()),
            ),
            default=None,
        )

    result["clock"] = choose(
        ["clk", "aclk", "clock", "i_clk", "clk_i", "axis_aclk", "m_axis_aclk", "s_axis_aclk"]
    )
    result["reset"] = choose(
        [
            "rst_n",
            "reset_n",
            "aresetn",
            "rstn",
            "resetn",
            "i_rst_n",
            "rst_ni",
            "rst",
            "reset",
            "areset",
            "axis_aresetn",
            "m_axis_aresetn",
            "s_axis_aresetn",
        ]
    )
    return result


def bits(s, t):
    if s is None:
        return ""
    raw = s.track.at(t).lower()
    if not raw or len(raw) > s.width or (raw not in ("0", "1") and re.fullmatch("[01xz]+", raw) is None):
        return "x" * s.width
    return raw.rjust(s.width, raw[0] if raw[0] in "xz" else "0")


def unknown(word):
    return "x" in word or "z" in word


def display(word):
    if not word:
        return "—"
    if len(word) == 1:
        return word.upper()
    if unknown(word):
        return "0b" + word.upper()
    return "0x" + formatted(word, len(word), 16)


@dataclass(frozen=True, slots=True)
class Beat:
    tick: int
    previous: int | None
    kind: str
    valid: str = ""
    ready: str = ""
    reset: str = ""
    data: str = ""
    extra: str = ""
    errors: tuple[str, ...] = ()
    doubts: tuple[str, ...] = ()
    focus: str = ""
    checked_hold: bool = False

    @property
    def note(self):
        return "，".join((*self.errors, *self.doubts))


@dataclass
class Stats:
    counts: dict[str, int] = field(default_factory=lambda: {k: 0 for k in TITLES})
    violations: int = 0
    uncertain: int = 0
    held: int = 0
    first_error: Beat | None = None
    first_doubt: Beat | None = None
    samples: dict[str, list[Beat]] = field(default_factory=lambda: {k: [] for k in FILTERS})
    totals: dict[str, int] = field(default_factory=lambda: {k: 0 for k in FILTERS})

    @property
    def edges(self):
        return self.totals["all"] - self.counts["gap"]

    def add(self, b):
        self.counts[b.kind] += 1
        self.held += int(b.checked_hold)
        if b.errors:
            self.violations += 1
            self.first_error = self.first_error or b
        if b.doubts:
            self.uncertain += 1
            self.first_doubt = self.first_doubt or b
        names = ["all"]
        if b.errors or b.doubts:
            names.append("problems")
        if b.kind in ("transfer", "stall"):
            names.append(b.kind)
        for name in names:
            self.totals[name] += 1
            if len(self.samples[name]) < MAX_DISPLAY:
                self.samples[name].append(b)


@dataclass(frozen=True)
class Handshake:
    trace: Trace
    clock: Signal
    valid: Signal
    ready: Signal
    reset: Signal | None = None
    data: Signal | None = None
    extra: Signal | None = None
    falling: bool = False
    active_low: bool = True
    start: int | None = None
    end: int | None = None

    def __post_init__(self):
        if self.trace.note:
            raise ValueError(tr("波形不完整，请缩小仿真记录范围后重新载入。"))
        if self.end is None:
            object.__setattr__(self, "end", self.trace.end)
        if self.start is None:
            object.__setattr__(self, "start", self.trace.begin)
        if not self.trace.begin <= self.start <= self.end <= self.trace.end:
            raise ValueError(tr("采样范围超出当前波形。"))
        if not all((self.clock, self.valid, self.ready)):
            raise ValueError(tr("请选择时钟、Valid 和 Ready。未显示的信号可先在波形面板中添加。"))
        chosen = [s for s in (self.clock, self.valid, self.ready, self.reset, self.data, self.extra) if s]
        if len({s.path for s in chosen}) != len(chosen):
            raise ValueError(tr("不同角色请使用不同信号。"))
        if any(s and s.width != 1 for s in (self.clock, self.valid, self.ready, self.reset)):
            raise ValueError(tr("时钟、复位、Valid 和 Ready 必须都是单比特。"))
        if any(not digital(s) or not 1 <= s.width <= 4096 for s in chosen):
            raise ValueError(tr("请选择已采样且位宽不超过 4096 位的数字信号。"))
        ids = {id(s) for s in chosen}
        ids.difference_update(id(s) for s in self.trace.signals)
        if ids:
            raise ValueError(tr("所选信号不属于当前波形。"))

    def beats(self, cancel=lambda: False):
        """Visit active edges in [start,end], seeding from the nearest prior edge.

        A VCD only retains the final update at a given tick. Sample one time
        quantum before the edge, never the post-NBA value at the edge itself.
        """
        clk = self.clock.track
        want = ("1", "0") if self.falling else ("0", "1")
        first = bisect_left(clk.t, self.start)
        stop = bisect_right(clk.t, self.end)
        if cancel():
            raise InterruptedError
        # At most one preceding sample is needed to test a hold across the left boundary.
        begin = first
        for i in range(first - 1, 0, -1):
            if i % 1024 == 0 and cancel():
                raise InterruptedError
            if (clk.v[i - 1], clk.v[i]) == want:
                begin = i
                break
            if clk.v[i] not in ("0", "1") or clk.v[i - 1] not in ("0", "1"):
                break
        previous = None
        if first and clk.v[first - 1] not in ("0", "1") and (first >= stop or clk.t[first] > self.start):
            yield Beat(self.start, None, "gap", doubts=(tr("区间起点时钟为 X/Z"),), focus=self.clock.path)
        for i in range(begin, stop):
            if i % 512 == 0 and cancel():
                raise InterruptedError
            t = clk.t[i]
            new = clk.v[i]
            old = clk.v[i - 1] if i else None
            if new not in ("0", "1"):
                previous = None
                if t >= self.start:
                    yield Beat(
                        t, None, "gap", doubts=(tr("时钟出现 X/Z，保持检查中断"),), focus=self.clock.path
                    )
                continue
            if old is None or old not in ("0", "1"):
                previous = None
                continue
            if (old, new) != want or t == 0:
                continue
            b = self._sample(t, previous)
            if t >= self.start:
                yield b
            previous = b

    def _sample(self, t, prev):
        r, v, y, d, x = (bits(s, t - 1) for s in (self.reset, self.valid, self.ready, self.data, self.extra))
        err = []
        doubtful = []
        focus = ""
        held = False
        if self.reset and r == ("0" if self.active_low else "1"):
            kind = "reset"
        elif unknown(r):
            kind = "unknown"
            doubtful.append(tr("复位为 X/Z"))
            focus = self.reset.path
        else:
            if unknown(v) or unknown(y):
                kind = "unknown"
                doubtful.append(tr("Valid 或 Ready 为 X/Z"))
                focus = self.valid.path if unknown(v) else self.ready.path
            else:
                kind = "idle" if v == "0" else ("transfer" if y == "1" else "stall")
            held = prev is not None and prev.kind == "stall"
            if held and self.reset:
                times = self.reset.track.t
                if bisect_left(times, prev.tick) != bisect_left(times, t):
                    held = False
                    doubtful.append(tr("拍间复位变化，未判定保持"))
                    focus = self.reset.path
            if held and v == "0":
                err.append(tr("反压后 Valid 撤销"))
                focus = self.valid.path
            if v == "1":
                for title, s, current, old in (
                    (tr("数据"), self.data, d, prev.data if prev else ""),
                    (tr("旁带"), self.extra, x, prev.extra if prev else ""),
                ):
                    if not s:
                        continue
                    if unknown(current):
                        doubtful.append(title + tr("含 X/Z"))
                        focus = focus or s.path
                    if held:
                        uncertain = unknown(old) or unknown(current)
                        if uncertain:
                            if not unknown(current):
                                doubtful.append(tr("上拍") + title + tr("含 X/Z"))
                                focus = focus or s.path
                        # An unknown bit does not hide a proven change in a different known bit.
                        if current != old and (
                            not uncertain
                            or any(a != b and a in "01" and b in "01" for a, b in zip(current, old))
                        ):
                            err.append(tr("反压后") + title + tr("变化"))
                            if len(err) == 1:
                                focus = s.path
        return Beat(
            t,
            prev.tick if prev else None,
            kind,
            v,
            y,
            r,
            d,
            x,
            tuple(err),
            tuple(doubtful),
            focus,
            held and v in ("0", "1"),
        )

    def check(self, cancel=lambda: False):
        result = Stats()
        for beat in self.beats(cancel):
            result.add(beat)
        return result

    def write_csv(self, path, cancel=lambda: False):
        def role(role_name, sig):
            return role_name + "=" + sig.path if sig else role_name + tr("=未选择")

        header = [
            "edge_time_fs",
            "sample_before_fs",
            "state",
            role("clock_falling" if self.falling else "clock_rising", self.clock),
            role("reset_low" if self.active_low else "reset_high", self.reset),
            role("valid", self.valid),
            role("ready", self.ready),
            role("data", self.data),
            role("sideband", self.extra),
            "violation",
            "uncertain",
        ]

        def rows():
            unit = self.trace.ticks_fs
            for b in self.beats(cancel):
                yield [
                    str(b.tick * unit),
                    str((b.tick - 1) * unit) if b.kind != "gap" else "",
                    TITLES[b.kind],
                    "X/Z" if b.kind == "gap" else ("1→0" if self.falling else "0→1"),
                    b.reset.upper(),
                    b.valid.upper(),
                    b.ready.upper(),
                    "0b" + b.data.upper() if b.data else "",
                    "0b" + b.extra.upper() if b.extra else "",
                    "，".join(b.errors),
                    "，".join(b.doubts),
                ]

        return write_rows(path, self.trace, header, rows(), cancel)
