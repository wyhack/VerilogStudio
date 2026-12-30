"""Stream standard scalar/vector VCD without loading the source file into RAM."""

from __future__ import annotations

import re
from array import array
from bisect import bisect_right
from dataclasses import dataclass, field
from heapq import merge
from operator import sub
from pathlib import Path

from .i18n import tr
from .project import natural
from .storage import file_digest, json_data

SCALE = {"fs": 1, "ps": 1000, "ns": 10**6, "us": 10**9, "ms": 10**12, "s": 10**15}
RADICES = {tr("十六进制"): 16, tr("无符号"): 10, tr("有符号"): -10, tr("二进制"): 2}


def decimal_divisor(fraction):
    # The native compiler may lower a literal integer raised to a dynamic C-sized exponent
    # to floating-point pow(). Time conversion must remain integer-only even above 2**53.
    return int("1" + "0" * len(fraction))


def format_fs(stamp, unit=None):
    """An exact label for a timestamp expressed as a whole number of femtoseconds."""
    u = unit or next((s for s in reversed(SCALE) if stamp >= SCALE[s]), "fs")
    scale = SCALE[u]
    whole, remainder = divmod(stamp, scale)
    fraction = "." + str(remainder).zfill(len(str(scale)) - 1).rstrip("0") if remainder else ""
    return f"{whole}{fraction} {u}"


def formatted(bits, width, radix=16):
    if bits.startswith(("r", "s")):
        return bits[1:]
    bits = bits.lower()
    if bits and set(bits) <= {"x"}:
        return "X"
    if bits and set(bits) <= {"z"}:
        return "Z"
    pad = bits[0] if bits and bits[0] in "xz" else "0"
    if radix == 2:
        return bits.rjust(width, pad).upper()
    if "x" in bits or "z" in bits:
        if radix == 16:
            s = bits.rjust(((width + 3) // 4) * 4, pad)
            groups = [s[i : i + 4] for i in range(0, len(s), 4)]
            return "".join("X" if "x" in g else ("Z" if "z" in g else f"{int(g, 2):X}") for g in groups)
        return bits.rjust(width, pad).upper()
    try:
        v = int(bits, 2)
    except ValueError:
        return "?"
    if radix == -10 and v & (1 << (width - 1)):
        v -= 1 << width
    if radix == 16:
        return f"{v:0{(width + 3) // 4}X}"
    if width > 14000:
        from decimal import Decimal

        return str(Decimal(v))
    return str(v)


# Complete blocks with one display state can be drawn together only if their
# largest interval is still too narrow to resolve at the current zoom.
_ACTIVITY_BLOCK = 512


def activity_kind(value):
    return 1 if "x" in value else 2 if "z" in value else 0


@dataclass
class Track:
    t: array = field(default_factory=lambda: array("Q"))
    v: list[str] = field(default_factory=list)
    activity: tuple[bytearray, array] | None = field(default=None, init=False, repr=False, compare=False)

    def prepare_activity(self, cancel=lambda: False):
        """Index dense display spans off the UI thread without changing samples."""
        self.activity = None
        n = len(self.t)
        if n < 2048:
            return
        # One byte per change. The original timestamps and values remain the
        # source of truth for cursors, edge navigation, comparisons and exports.
        kinds, gaps = bytearray(), array("Q")
        batch = 32 * _ACTIVITY_BLOCK
        for start in range(0, n, batch):
            if cancel():
                raise InterruptedError
            kinds.extend([activity_kind(s) for s in self.v[start : start + batch]])
            for i in range(start, min(start + batch, n - _ACTIVITY_BLOCK), _ACTIVITY_BLOCK):
                end = i + _ACTIVITY_BLOCK
                if kinds.count(kinds[i], i, end) != _ACTIVITY_BLOCK:
                    gaps.append(0)  # Mixed X / Z / normal block. Inspect each pixel.
                else:
                    gaps.append(max(map(sub, self.t[i + 1 : end + 1], self.t[i:end])))
        self.activity = kinds, gaps

    def activity_span(self, index, pixel_end, max_interval):
        """Next sample boundary and tint of an unresolved interval. X takes priority over Z."""
        if index < 0:
            return 0, 1
        kinds, gaps = self.activity or (None, ())
        if kinds is not None:
            block = index // _ACTIVITY_BLOCK
            if block < len(gaps) and 0 < gaps[block] < max_interval:
                return (block + 1) * _ACTIVITY_BLOCK, kinds[index]
        # The last sample within this column may start a long, stable run.
        # Leave it to the next iteration, so its exact transition is retained.
        end = max(index + 1, bisect_right(self.t, pixel_end, index + 1) - 1)
        if kinds is not None:
            if kinds.find(1, index, end) >= 0:
                return end, 1
            return end, 2 if kinds.find(2, index, end) >= 0 else 0
        tint = 0
        for i in range(index, end):
            state = activity_kind(self.v[i])
            if state == 1:
                return end, 1
            tint = tint or state
        return end, tint

    def push(self, t, v):
        if self.activity is not None:
            self.activity = None
        if self.t and self.t[-1] == t:
            self.v[-1] = v
        elif not self.v or self.v[-1] != v:
            self.t.append(t)
            self.v.append(v)

    def at(self, t: float) -> str:
        k = bisect_right(self.t, t) - 1
        return self.v[k] if k >= 0 else "x"

    def nearest(self, t: int) -> int:
        if not self.t:
            return t
        i = bisect_right(self.t, t)
        if i == 0:
            return self.t[0]
        if i == len(self.t) or t - self.t[i - 1] <= self.t[i] - t:
            return self.t[i - 1]
        return self.t[i]


@dataclass
class Signal:
    path: str
    name: str
    width: int
    track: Track
    span: str = ""
    kind: str = ""

    def value(self, t, radix=16):
        return formatted(self.track.at(t), self.width, radix)


@dataclass
class Trace:
    file: Path
    signals: list[Signal] = field(default_factory=list)
    ticks_fs: int = 10**6
    end: int = 0
    note: str = ""
    vcd_end: int | None = None
    begin: int = 0
    segmented: bool = False
    reader: str = field(default="portable", compare=False, repr=False)

    @property
    def duration(self):
        return self.end - self.begin

    def unit(self, span=None):
        dur = (self.end if span is None else span) * self.ticks_fs
        return next((u for u in reversed(SCALE) if dur >= SCALE[u] * 2), "fs")

    def label(self, ticks, unit=None, suffix=True):
        u = unit or self.unit()
        val = ticks * self.ticks_fs / SCALE[u]
        return f"{val:.7g}" + (" " + u if suffix else "")

    def exact(self, ticks):
        """Render full precision without losing digits to floating point division."""
        return format_fs(int(ticks) * self.ticks_fs, self.unit())

    def parse_time(self, text):
        clean = text.strip().lower().replace("µ", "u").replace("μ", "u")
        m = re.fullmatch(r"(\d{1,40})(?:\.(\d{1,32}))?\s*(fs|ps|ns|us|ms|s)?", clean)
        if not m:
            raise ValueError(tr("请输入非负时间，可带 fs、ps、ns、us、ms 或 s 单位。"))
        fraction = m[2] or ""
        fs = int(m[1] + fraction) * SCALE[m[3] or self.unit()]
        tick, remainder = divmod(fs, decimal_divisor(fraction) * self.ticks_fs)
        if remainder:
            raise ValueError(tr("该时间未对齐到当前波形的最小步长 {0} fs。", self.ticks_fs))
        if tick < self.begin:
            raise ValueError(tr("时间早于当前区间起点 ") + self.exact(self.begin) + "。")
        if tick > self.end:
            raise ValueError(tr("时间超出波形终点 ") + self.exact(self.end) + "。")
        return tick

    def defaults(self):
        def rank(s):
            name = s.name.lower()
            priority = next(
                (
                    n
                    for n, item in enumerate(
                        ("clk", "clock", "rst", "reset", "enable", "en", "valid", "data", "count", "carry")
                    )
                    if name == item or name.startswith(item + "_") or name.endswith("_" + item)
                ),
                99,
            )
            return (s.path.count("."), priority, natural(s.name))

        ordered = sorted(self.signals, key=rank)
        roots = [s for s in ordered if s.path.count(".") == ordered[0].path.count(".")]
        return roots[:24] if len(roots) >= 3 else ordered[:16]


def load_vcd(path: Path, max_events=3_000_000, cancel=lambda: False) -> Trace:
    if cancel():
        raise InterruptedError
    path = path.resolve()
    before = path.stat()
    if before.st_size > 256 * 1024 * 1024:
        raise ValueError(tr("波形文件超过全量载入的 256 MiB 上限，请从波形菜单选择“按信号与时段打开”。"))
    from . import wave_reader

    loaded = None
    if before.st_size >= wave_reader.MIN_BYTES and wave_reader.library() is not None:
        loaded = _native_vcd(path, before, max_events, cancel)
    if loaded is None:
        loaded = _portable_vcd(path, before, max_events, cancel)
    trace, tracks, t, count, truncated = loaded
    if truncated:
        trace.note = tr("仅载入前 {0:,} 次变化。可通过“按信号与时段打开”查看后续数据。", max_events)
    for track in tracks.values():
        track.prepare_activity(cancel)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(tr("读取期间波形文件发生变化，请等仿真结束后重试。"))
    if not trace.signals or not count:
        raise ValueError(tr("此文件没有可显示的 VCD 信号或采样值。"))
    trace.end = t
    trace.vcd_end = t
    # Use the simulator-reported endpoint for a quiet tail only. No event is fabricated.
    if not trace.note and path.name == "wave.vcd":
        check_duration(trace, cancel)
    return trace


def _native_vcd(path, before, max_events, cancel):
    from . import wave_reader
    from .segments import catalog

    try:
        cat = catalog(path, cancel)
    except ValueError:
        # Older dumpers can omit an explicit end-of-definitions record.
        return None
    if (cat.size, cat.modified) != (before.st_size, before.st_mtime_ns):
        raise ValueError(tr("读取期间波形文件发生变化，请等仿真结束后重试。"))
    trace = Trace(path, ticks_fs=cat.step)
    tracks = {}
    for var in cat.variables:
        if var.code not in tracks:
            tracks[var.code] = Track()
        trace.signals.append(Signal(var.path, var.name, var.width, tracks[var.code], var.span, var.kind))
    stats = wave_reader.read(cat, tracks, 0, None, max_events, 256 * 1024 * 1024, cancel, whole=True)
    if stats is None:
        return None
    t, count, status = stats
    trace.reader = "native"
    return trace, tracks, t, count, status == wave_reader.TRUNCATED


def _portable_vcd(path, before, max_events, cancel):
    trace = Trace(path)
    tracks = {}
    scopes = []
    t = 0
    count = 0
    from .segments import _tokens

    with path.open("rb") as stream:
        tokens = (
            b.decode("utf-8", "replace").removeprefix("\ufeff")
            for b in _tokens(stream, cancel, None, before.st_size)
        )
        for tok in tokens:
            if tok.startswith("$"):
                if tok in ("$end", "$dumpall", "$dumpvars", "$dumpon", "$dumpoff", "$dumpports"):
                    continue
                args = []
                for arg in tokens:
                    if arg == "$end":
                        break
                    if len(args) < 512:
                        args.append(arg)
                if tok == "$timescale":
                    m = re.fullmatch(r"(\d+)([fpnum]?s)", "".join(args).lower())
                    if m and int(m[1]) in (1, 10, 100):
                        trace.ticks_fs = int(m[1]) * SCALE[m[2]]
                    else:
                        raise ValueError(tr("无法识别 VCD 时间单位"))
                elif tok == "$scope" and len(args) >= 2:
                    scopes.append(args[1])
                elif tok == "$upscope" and scopes:
                    scopes.pop()
                elif tok == "$var" and len(args) >= 4:
                    kind, width, key, name = args[:4]
                    if len(trace.signals) >= 150000 or not 1 <= int(width) <= 65536:
                        raise ValueError(tr("信号数量或位宽超过内置查看器上限，请用外部查看器。"))
                    track = tracks.setdefault(key, Track())
                    span = "".join(args[4:])
                    trace.signals.append(
                        Signal(".".join([*scopes, name]), name, int(width), track, span, kind)
                    )
                continue
            if tok[0] == "#":
                now = int(tok[1:])
                if now < t or now > 2**64 - 1:
                    raise ValueError(tr("VCD 时间戳倒退或越界"))
                t = now
                continue
            if tok[0].lower() in "brs":
                key = next(tokens, None)
                value = tok[1:].lower() if tok[0].lower() == "b" else tok[0].lower() + tok[1:]
            elif tok[0].lower() in "01xz":
                key, value = tok[1:], tok[0].lower()
            else:
                continue
            if key in tracks and value:
                tracks[key].push(t, value)
                count += 1
                if count % 8192 == 0 and cancel():
                    raise InterruptedError
                if count >= max_events:
                    break
    return trace, tracks, t, count, count >= max_events


def check_duration(trace, cancel):
    meta = trace.file.parent / "result.json"
    try:
        if (
            not meta.is_file()
            or meta.stat().st_size > 64 * 1024
            or meta.resolve().parent != trace.file.parent
        ):
            return
        record = json_data(meta)
        end = record.get("wave_end_fs")
        if record.get("backend") != "XSim" or record.get("wave") != trace.file.name or type(end) is not int:
            return
        tick, rem = divmod(end, trace.ticks_fs)
        if rem or not trace.end < tick < 2**64:
            return
        if record.get("wave_sha256") == file_digest(trace.file, cancel):
            trace.end = tick
    except InterruptedError:
        raise
    except (OSError, ValueError):
        return


@dataclass
class Difference:
    name: str
    checked: int
    differences: int
    first_fs: int | None = None
    detail: str = ""


def compare(current: Trace, reference: Trace, selected=None, cancel=lambda: False):
    """Compare the union of transition times for the named signals, normalizing time units."""
    if current.note or reference.note:
        raise ValueError(tr("波形经过截断，请先减小采样范围再比对。"))
    left = {s.path: s for s in current.signals}
    right = {s.path: s for s in reference.signals}
    rows = []
    start = max(current.begin * current.ticks_fs, reference.begin * reference.ticks_fs)
    stop = min(current.end * current.ticks_fs, reference.end * reference.ticks_fs)
    if start > stop:
        raise ValueError(tr("两份波形没有重叠的时间段。"))
    for name in selected if selected is not None else list(dict.fromkeys([*left, *right])):
        if cancel():
            raise InterruptedError
        a, b = left.get(name), right.get(name)
        row = Difference(name, 0, 0)
        rows.append(row)
        if a is None or b is None:
            row.detail = tr("当前波形缺少信号") if a is None else tr("参考波形缺少信号")
            continue
        if a.width != b.width:
            row.detail = tr("位宽不同 {0} / {1}", a.width, b.width)
            continue
        if not a.track.t or not b.track.t:
            row.detail = tr("当前波形未采样") if not a.track.t else tr("参考波形未采样")
            continue
        prev = -1
        for stamp in merge(
            (start,) if current.segmented or reference.segmented else (),
            (t * current.ticks_fs for t in a.track.t),
            (t * reference.ticks_fs for t in b.track.t),
        ):
            if stamp < start or stamp == prev:
                continue
            if stamp > stop:
                break
            prev = stamp
            row.checked += 1
            if row.checked % 8192 == 0 and cancel():
                raise InterruptedError
            value_a = a.track.at(stamp // current.ticks_fs)
            value_b = b.track.at(stamp // reference.ticks_fs)
            if value_a == value_b:
                continue
            v1, v2 = formatted(value_a, a.width, 2), formatted(value_b, b.width, 2)
            if v1 != v2:
                row.differences += 1
                if row.first_fs is None:
                    row.first_fs = stamp
                    row.detail = tr("当前 {0}，参考 {1}", v1, v2)
        if not row.checked:
            row.detail = tr("无共同采样数据")
    return rows
