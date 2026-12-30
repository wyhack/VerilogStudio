"""Portable VCD views. Only names, radices and physical times are saved."""

from __future__ import annotations

from dataclasses import asdict

from .i18n import stored_label, tr
from .marks import decode
from .vcd import RADICES


def capture(canvas):
    t = canvas.trace
    if not t or not canvas.signals:
        raise ValueError(tr("请先打开波形并选择要保存的信号。"))
    if len(canvas.signals) > 12000:
        raise ValueError(tr("波形配置限 12,000 根信号。请先筛选要保存的信号。"))
    return {
        "format": "VerilogStudio.wave.1",
        "signals": [[s.path, canvas.radices.get(s.path)] for s in canvas.signals],
        "radix": canvas.radix,
        "selected": canvas.signals[canvas.active].path,
        "a_fs": canvas.a * t.ticks_fs,
        "b_fs": canvas.b * t.ticks_fs if canvas.b is not None else None,
        "left_fs": round(canvas.left) * t.ticks_fs,
        "span_fs": round(canvas.span) * t.ticks_fs,
        "full": canvas.span >= t.duration,
        "label_width": canvas.label_width,
        "row_height": canvas.rh,
        "marks_fs": [dict(asdict(m), tag=stored_label(m.tag)) for m in canvas.marks],
        "plots": {k: [v.mode, v.fraction, v.auto] for k, v in canvas.plots.items()},
    }


def apply(canvas, values):
    t = canvas.trace
    if not t:
        raise ValueError(tr("请先打开目标 VCD 文件。"))
    if not isinstance(values, dict) or values.get("format") != "VerilogStudio.wave.1":
        raise ValueError(tr("不支持的波形配置文件。"))
    source = values.get("signals")
    if not isinstance(source, list) or not 1 <= len(source) <= 12000:
        raise ValueError(tr("波形配置的信号列表无效。"))
    lookup = {item.path: item for item in t.signals}
    ordered, radices = {}, {}
    radix = values.get("radix", 16)
    if type(radix) != int or radix not in RADICES.values():
        raise ValueError(tr("波形配置的全局进制无效。"))
    missing = []
    for pair in source:
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str):
            raise ValueError(tr("波形配置的信号条目有误。"))
        name, base = pair
        if base is not None and (type(base) != int or base not in RADICES.values()):
            raise ValueError(tr("波形配置的单独进制无效。"))
        if name not in lookup:
            missing.append(name)
            continue
        ordered[name] = lookup[name]
        if base is not None:
            radices[name] = base
    if not ordered:
        raise ValueError(tr("配置中没有匹配当前 VCD 的信号，已保留现有显示。"))
    changed = []

    def number(key, default):
        n = values.get(key, default)
        if type(n) != int or n < 0 or n > 10**40:
            raise ValueError(tr("波形配置包含无效数值。"))
        return n

    def time_of(key, cursor=False):
        fs = number(key, 0)
        ticks = fs // t.ticks_fs
        if cursor and (ticks < t.begin or ticks > t.end or fs % t.ticks_fs):
            changed.append(key[:1].upper())
        return max(t.begin, min(t.end, ticks)) if key != "span_fs" else min(t.duration, ticks)

    a = time_of("a_fs", True)
    b = time_of("b_fs", True) if values.get("b_fs") is not None else None
    span = max(1, t.duration if values.get("full") else time_of("span_fs"))
    left = min(time_of("left_fs"), max(t.begin, t.end - span))
    width = max(150, min(700, number("label_width", 212)))
    height = max(24, min(90, number("row_height", 29)))
    from .samples import Style

    plots = {}
    raw = values.get("plots", {})
    if not isinstance(raw, dict) or len(raw) > 24:
        raise ValueError(tr("数值曲线配置无效或超过 24 条。"))
    for name, mode in raw.items():
        if not isinstance(mode, list) or len(mode) != 3:
            raise ValueError(tr("数值曲线配置无效。"))
        if name in ordered:
            plots[name] = Style(*mode).check(ordered[name])
    marks = decode(values.get("marks_fs", []))
    selected = values.get("selected")
    canvas.signals = list(ordered.values())
    canvas.active = list(ordered).index(selected) if isinstance(selected, str) and selected in ordered else 0
    canvas.a, canvas.b = a, b
    canvas.radix, canvas.radices = radix, radices
    canvas.span, canvas.left = span, left
    canvas.rh, canvas.label_width = height, width
    canvas.restore_marks(marks)
    canvas.restore_plots(plots)
    canvas.verticalScrollBar().setSingleStep(height)
    canvas.adjust_bars()
    capacity = max(1, canvas.viewport().height() - canvas.header)
    canvas.verticalScrollBar().setValue(max(0, canvas.offsets[canvas.active + 1] - capacity))
    canvas.moved.emit()
    result = tr("已恢复 {0} 根信号", len(ordered))
    if missing:
        result += tr("，跳过 {0} 根未匹配信号", len(missing))
    stale = sum(not m.available(t) for m in marks)
    if stale:
        result += tr("，保留 {0} 条当前区间或精度无法定位的书签", stale)
    if changed:
        result += tr("，按当前时长或精度调整游标 ") + "、".join(changed)
    return result
