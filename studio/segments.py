"""Bounded VCD signal / interval reader. No index or temporary file beside a waveform."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .i18n import tr
from .vcd import SCALE, Signal, Trace, Track, check_duration, decimal_divisor

MAX_HEADER = 64 * 1024 * 1024
MAX_EVENTS = 3_000_000
MAX_PAYLOAD = 96 * 1024 * 1024
MAX_TOKEN = 512 * 1024
MAX_TICK = 2**64 - 1
BATCH = 256 * 1024


@dataclass(frozen=True, slots=True)
class Variable:
    path: str
    kind: str
    width: int
    name: str
    span: str
    code: bytes


@dataclass
class Catalog:
    file: Path
    variables: list[Variable]
    step: int
    offset: int
    size: int
    modified: int
    tail: int | None

    def parse(self, text, default="ns"):
        return parse_tick(text, self.step, default)

    def valid(self):
        stat = self.file.stat()
        return (stat.st_size, stat.st_mtime_ns) == (self.size, self.modified)


def parse_tick(text, step, default):
    raw = text.strip().lower().replace("µ", "u").replace("μ", "u")
    m = re.fullmatch(r"(\d{1,40})(?:\.(\d{1,32}))?\s*(fs|ps|ns|us|ms|s)?", raw)
    if not m:
        raise ValueError(tr("请输入非负时间，可带 fs、ps、ns、us、ms 或 s 单位。"))
    fraction = m[2] or ""
    fs = int(m[1] + fraction) * SCALE[m[3] or default]
    tick, rem = divmod(fs, decimal_divisor(fraction) * step)
    if rem:
        raise ValueError(tr("时间未对齐到波形最小步长 {0} fs。", step))
    if tick > MAX_TICK:
        raise ValueError(tr("时间超过支持的 VCD 时间戳范围。"))
    return tick


def _blocks(stream, cancel, progress, size, limit=None):
    carry = b""
    last_percent = -1
    while True:
        if cancel():
            raise InterruptedError
        if limit and stream.tell() > limit:
            raise ValueError(tr("VCD 头部超过 64 MiB。请检查文件格式。"))
        # A simulator may still be appending. Never follow a moving EOF.
        part = stream.read(min(BATCH, max(0, size - stream.tell())))
        if not part:
            if carry:
                yield [carry]
            break
        if progress:
            current = min(99, stream.tell() * 100 // max(1, size))
            if current != last_percent:
                progress(current)
                last_percent = current
        raw = carry + part
        tokens = raw.split()
        carry = b"" if raw[-1:].isspace() else tokens.pop()
        if len(carry) > MAX_TOKEN:
            raise ValueError(tr("VCD 中有过长的连续字段。"))
        yield tokens


def _header_tokens(stream, cancel):
    carry = b""
    while True:
        if cancel():
            raise InterruptedError
        if stream.tell() > MAX_HEADER:
            raise ValueError(tr("VCD 头部超过 64 MiB 或缺少定义结束标记。"))
        part = stream.read(65536)
        raw = carry + part
        base = stream.tell() - len(raw)
        boundary = len(raw)
        if part and raw and not raw[-1:].isspace():
            boundary -= len(raw.rsplit(None, 1)[-1])
        carry = raw[boundary:]
        if len(carry) >= MAX_TOKEN:
            raise ValueError(tr("VCD 头部字段过长。"))
        for token in re.finditer(rb"\S+", raw[:boundary]):
            yield token[0], base + token.end()
        if not part:
            break


def catalog(path, cancel=lambda: False):
    path = Path(path).resolve()
    info = path.stat()
    scope = []
    items = []
    scale = SCALE["ns"]
    tail = None
    offset = 0
    with path.open("rb") as stream:
        tokens = _header_tokens(stream, cancel)
        for tok, _ in tokens:
            tok = tok.removeprefix(b"\xef\xbb\xbf")
            if not tok.startswith(b"$"):
                raise ValueError(tr("无法识别此 VCD 的信号声明。"))
            if tok == b"$end":
                continue
            args = []
            for arg, pos in tokens:
                if arg == b"$end":
                    break
                if len(args) < 512 and tok in (b"$var", b"$scope", b"$timescale"):
                    args.append(arg)
            else:
                raise ValueError(tr("VCD 文件头不完整。"))
            if tok == b"$enddefinitions":
                offset = pos
                break
            if tok == b"$scope" and len(args) >= 2:
                if len(scope) > 1024:
                    raise ValueError(tr("VCD 层级过深。"))
                scope.append(args[1].decode("utf8", "replace"))
            elif tok == b"$upscope" and scope:
                scope.pop()
            elif tok == b"$timescale":
                m = re.fullmatch(rb"(1|10|100)([fpnum]?s)", b"".join(args).lower())
                if not m:
                    raise ValueError(tr("无法识别 VCD 时间单位。"))
                scale = int(m[1]) * SCALE[m[2].decode()]
            elif tok == b"$var" and len(args) >= 4:
                if len(items) >= 150000:
                    raise ValueError(tr("波形信号超过 150,000 根，请缩小仿真记录层次。"))
                kind, n, code, reference = args[:4]
                if not n.isdigit() or len(n) > 6 or not 1 <= int(n) <= 65536:
                    raise ValueError(tr("VCD 信号位宽无效或超过 65,536 位。"))
                name = reference.decode("utf8", "replace")
                span = b"".join(args[4:]).decode("utf8", "replace")
                full = ".".join([*scope, name])
                if len(full) > 4096 or len(code) > 256:
                    raise ValueError(tr("VCD 层次名或标识符过长。"))
                items.append(Variable(full, kind.decode("utf8", "replace"), int(n), name, span, code))
        if not items or not offset:
            raise ValueError(tr("未找到 VCD 定义结束标记或信号列表。"))
        stream.seek(max(offset, info.st_size - 1024 * 1024))
        for m in re.finditer(rb"(?:^|[\r\n])\s*#([0-9]{1,20})(?=\s|$)", stream.read(1024 * 1024)):
            tail = int(m[1])
    result = Catalog(path, items, scale, offset, info.st_size, info.st_mtime_ns, tail)
    if not result.valid():
        raise ValueError(tr("波形正在变化，请等仿真结束后重新载入。"))
    return result


def _tokens(stream, cancel, progress, size):
    for parts in _blocks(stream, cancel, progress, size):
        yield from parts


def read_segment(
    cat,
    selected,
    first=0,
    last=None,
    *,
    cancel=lambda: False,
    progress=None,
    max_events=MAX_EVENTS,
    max_payload=MAX_PAYLOAD,
):
    """Keep one real pre-window value per selected code, and absolute timestamps."""
    if cancel():
        raise InterruptedError
    if not cat.valid():
        raise ValueError(tr("波形文件已变化，请重新读取信号目录。"))
    if (
        type(first) is not int
        or not 0 <= first <= MAX_TICK
        or (last is not None and (type(last) is not int or not first <= last <= MAX_TICK))
    ):
        raise ValueError(tr("起止时间无效，终点须大于或等于起点。"))
    selected = list(dict.fromkeys(selected))
    if not 1 <= len(selected) <= 12000:
        raise ValueError(tr("请选择 1～12,000 根信号。"))
    wanted = set(selected)
    found = set()
    trace = Trace(cat.file, ticks_fs=cat.step, begin=first, segmented=True)
    tracks = {}
    for v in cat.variables:
        if v.path not in wanted:
            continue
        if v.path in found:
            raise ValueError(tr("VCD 存在重复层次名称，请避免选择歧义信号  ") + v.path)
        found.add(v.path)
        if v.code not in tracks:
            tracks[v.code] = Track()
        trace.signals.append(Signal(v.path, v.name, v.width, tracks[v.code], v.span, v.kind))
    if wanted != found:
        raise ValueError(tr("所选的信号不在当前波形中。"))
    positions = {name: i for i, name in enumerate(selected)}
    trace.signals.sort(key=lambda x: positions[x.path])
    from . import wave_reader

    # A portable retry (e.g. an unsupported producer-specific token) must
    # never move a visible progress bar backwards.
    percent = -1

    def report(value):
        nonlocal percent
        if progress and value > percent:
            progress(value)
            percent = value

    stats = wave_reader.read(
        cat, tracks, first, last, max_events, max_payload, cancel, report if progress else None
    )
    if stats is None:
        tick, count, reached = _portable_segment(
            cat, tracks, first, last, max_events, max_payload, cancel, report if progress else None
        )
    else:
        tick, count, status = stats
        trace.reader = "native"
        reached = status == wave_reader.END_OF_WINDOW
    for track in tracks.values():
        track.prepare_activity(cancel)
    if not cat.valid():
        raise ValueError(tr("读取期间波形文件发生变化，请等仿真结束后重试。"))
    if not count:
        raise ValueError(tr("所选信号在此时间之前没有记录的值。"))
    trace.end = tick
    if not reached:
        trace.vcd_end = tick
        if cat.file.name == "wave.vcd" and (last is None or last > tick):
            check_duration(trace, cancel)
            if last is not None:
                trace.end = min(last, trace.end)
    if first > trace.end:
        raise ValueError(tr("所选起点晚于波形最后时刻。"))
    if progress:
        progress(100)
    return trace


def _portable_segment(cat, tracks, first, last, max_events, max_payload, cancel, progress):
    count = payload = tick = 0
    reached = False
    with cat.file.open("rb") as stream:
        stream.seek(cat.offset)
        tokens = _tokens(stream, cancel, progress, cat.size)
        for token in tokens:
            op = token[0]
            if op == 35:
                if len(token) > 21 or not token[1:].isdigit():
                    raise ValueError(tr("波形中的时间戳无效。"))
                now = int(token[1:])
                if now < tick or now > MAX_TICK:
                    raise ValueError(tr("VCD 时间戳倒退或越界。"))
                if last is not None and now > last:
                    tick = last
                    reached = True
                    break
                tick = now
                continue
            if op == 36:
                if token in (b"$end", b"$dumpall", b"$dumpvars", b"$dumpon", b"$dumpoff", b"$dumpports"):
                    continue
                if token in (b"$var", b"$scope", b"$timescale"):
                    raise ValueError(tr("检测到 VCD 分段拼接。请分别载入原始文件。"))
                for word in tokens:
                    if word == b"$end":
                        break
                else:
                    raise ValueError(tr("VCD 指令不完整。"))
                continue
            if op in b"bBrRsS":
                key = next(tokens, None)
                if not key:
                    raise ValueError(tr("VCD 向量记录不完整。"))
                track = tracks.get(key)
                if track is None:
                    continue
                val = (token[1:].lower() if op in b"bB" else token[:1].lower() + token[1:]).decode(
                    "utf-8", "replace"
                )
                if op in b"bB" and (not val or re.fullmatch("[01xz]+", val) is None):
                    raise ValueError(tr("VCD 选定向量的采样值无效。"))
            elif op in b"01xXzZ":
                track = tracks.get(token[1:])
                if track is None:
                    continue
                val = chr(op).lower()
            else:
                continue
            if tick < first and track.t:
                payload += len(val) - len(track.v[-1])
                track.t[-1] = tick
                track.v[-1] = val
            else:
                old = len(track.t)
                size = len(track.v[-1]) if old else 0
                track.push(tick, val)
                if len(track.t) != old:
                    payload += len(val)
                    count += 1
                else:
                    payload += len(val) - size
            if count > max_events or payload > max_payload:
                raise ValueError(
                    tr(
                        "选定范围超过 {0:,} 次变化或 {1} MiB 净载荷。请缩短时段或减少信号。",
                        max_events,
                        max_payload // 1024 // 1024,
                    )
                )
    return tick, count, reached
