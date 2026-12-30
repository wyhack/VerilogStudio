"""Step-value charts and time-weighted signal statistics."""

from __future__ import annotations

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QCheckBox, QDialog, QSpinBox, QWidget

from ..i18n import tr
from ..samples import Series, Style, real_signal
from ..vcd import format_fs
from .common import Job, setup_dialog
from .theme import (
    BG,
    CYAN,
    MINT,
    MUTED,
    TEXT,
    Combo,
    button,
    column,
    font,
    frame,
    label,
    row,
)


def short(x):
    return "—" if x is None else f"{x:.7g}"


def draw_series(p, series, left, span, sx, y, w, h, color):
    p.save()
    p.setClipRect(QRectF(sx, y, w, h), Qt.IntersectClip)
    top, bottom = y + 6, y + h - 7
    low, high = series.limits(left, left + span)

    def py(v):
        return bottom - (bottom - top) * ((v - low) / (high - low))

    if low < 0 < high:
        p.setPen(QPen(QColor("#38485e"), 1, Qt.DashLine))
        p.drawLine(QPointF(sx, py(0)), QPointF(sx + w, py(0)))
    line = QPainterPath()
    bars = QPainterPath()
    p.setRenderHint(QPainter.Antialiasing, False)
    last = None
    gap_start = None
    for i, (before, after, minimum, maximum, gap) in enumerate(series.columns(left, span, w)):
        x = sx + i + 0.5
        if gap and gap_start is None:
            gap_start = sx + i
        if not gap and gap_start is not None:
            p.fillRect(QRectF(gap_start, top, sx + i - gap_start, bottom - top), QColor(255, 99, 119, 64))
            gap_start = None
        if last is not None and (gap or before != last or after != last or minimum != maximum):
            line.lineTo(x, py(last))
        if gap:
            last = None
        if minimum <= maximum:
            if minimum < maximum:
                bars.moveTo(x, py(minimum))
                bars.lineTo(x, py(maximum))
            if not gap and last is None:
                line.moveTo(x, py(before))
            if not gap and before != after:
                line.lineTo(x, py(after))
            if not gap:
                last = after
    if last is not None:
        line.lineTo(sx + w, py(last))
    if gap_start is not None:
        p.fillRect(QRectF(gap_start, top, sx + w - gap_start, bottom - top), QColor(255, 99, 119, 64))
    tint = QColor(color)
    p.setPen(QPen(tint, 1.4))
    p.drawPath(bars)
    p.drawPath(line)
    p.restore()
    return low, high


class Strip(QWidget):
    def __init__(self):
        super().__init__()
        self.series = None
        self.left = 0
        self.span = 1
        self.setMinimumHeight(126)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG))
        p.setFont(font(13, mono=True))
        if self.series:
            x = 93
            width = max(1, self.width() - x - 12)
            for i in range(11):
                p.fillRect(x + int(width * i / 10), 0, 1, self.height(), QColor("#203041"))
            lo, hi = draw_series(p, self.series, self.left, self.span, x, 7, width, self.height() - 14, MINT)
            p.setPen(QColor(MUTED))
            p.drawText(7, 5, 78, 22, Qt.AlignRight | Qt.AlignVCenter, short(hi))
            p.drawText(7, self.height() - 28, 78, 22, Qt.AlignRight | Qt.AlignVCenter, short(lo))
        else:
            p.setPen(QColor(MUTED))
            p.drawText(self.rect(), Qt.AlignCenter, tr("等待曲线数据"))


class PlotDialog(QDialog):
    def __init__(self, canvas, sig):
        super().__init__(canvas)
        self.signal = sig
        self.series = None
        self.style = None
        self.job = None
        t = self.trace = canvas.trace
        self.first, self.last = (
            sorted([canvas.a, canvas.b])
            if canvas.b is not None and canvas.b != canvas.a
            else (t.begin, t.end)
        )
        initial = canvas.plots.get(sig.path, Style("r" if real_signal(sig) else "u"))
        area = setup_dialog(self, tr("总线数值曲线与统计"), 808, 480)
        title = label(sig.path + "   " + sig.span, TEXT, 15, QFont.DemiBold, True)
        title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        title.setWordWrap(True)
        area.addWidget(title)
        bar = row(spacing=8)
        bar.addWidget(label(tr("数值解释"), MUTED))
        self.mode = Combo()
        self.mode.setMinimumWidth(137)
        self.codes = ["r"] if real_signal(sig) else ["u", "s"]
        self.mode.addItems([tr("实数")] if real_signal(sig) else [tr("无符号整数"), tr("有符号补码")])
        self.mode.setCurrentIndex(self.codes.index(initial.mode))
        bar.addWidget(self.mode)
        self.frac = QSpinBox()
        self.frac.setRange(0, min(64, sig.width))
        self.frac.setValue(initial.fraction)
        self.frac.setMinimumWidth(76)
        self.frac.setEnabled(not real_signal(sig))
        bar.addWidget(label(tr("小数位数"), MUTED))
        bar.addWidget(self.frac)
        self.auto = QCheckBox(tr("按可见范围缩放"))
        self.auto.setChecked(initial.auto)
        self.auto.setEnabled(not real_signal(sig))
        bar.addWidget(self.auto)
        bar.addStretch()
        self.compute = button(tr("更新统计"), self.refresh, image="refresh")
        bar.addWidget(self.compute)
        area.addLayout(bar)
        area.addWidget(
            label(
                tr("统计区间   {0} ～ {1}    ·    ", t.exact(self.first), t.exact(self.last))
                + (tr("A / B 游标") if canvas.b is not None and canvas.b != canvas.a else tr("当前载入范围")),
                CYAN,
            )
        )
        self.strip = Strip()
        area.addWidget(self.strip, 1)
        cards = row(spacing=8)
        self.values = []
        for title in (tr("最小值"), tr("最大值"), tr("峰峰值"), tr("时间均值"), tr("有效值 RMS")):
            block = frame("sample")
            block.setStyleSheet("QFrame#sample{background:#192431;border-radius:5px}")
            vals = column(block, (10, 8, 10, 8), 5)
            vals.addWidget(label(title, MUTED, 12))
            v = label("—", MINT, 16, QFont.DemiBold, True)
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            vals.addWidget(v)
            self.values.append(v)
            cards.addWidget(block, 1)
        area.addLayout(cards)
        self.info = label("", CYAN, 13)
        self.info.setWordWrap(True)
        area.addWidget(self.info)
        note = label(
            tr(
                "按每段保持时间加权，包含左端点，右端点只作为时间边界。X/Z 或无效值以红色标记并排除。绘图与统计使用双精度，复制游标值保留定点精度。"
            ),
            MUTED,
            12,
        )
        note.setWordWrap(True)
        area.addWidget(note)
        bottom = row(spacing=8)
        self.revert = button(tr("恢复数字显示"), self.digital)
        self.revert.setEnabled(sig.path in canvas.plots)
        bottom.addWidget(self.revert)
        bottom.addStretch()
        bottom.addWidget(button(tr("取消"), self.reject))
        self.ok = button(tr("应用到波形"), self.accept, "primary", "wave")
        bottom.addWidget(self.ok)
        area.addLayout(bottom)
        self.frac.valueChanged.connect(self.changed)
        self.mode.currentIndexChanged.connect(self.changed)
        self.auto.toggled.connect(self.changed)
        self.refresh()

    def digital(self):
        self.series = self.style = None
        self.accept()

    def changed(self, *_):
        if self.job:
            self.job.cancel()
        self.job = None
        self.ok.setEnabled(False)
        self.compute.setEnabled(True)
        self.strip.series = None
        self.strip.update()
        self.info.setText(tr("设置已改变，点击“更新统计”查看预览。"))
        for label0 in self.values:
            label0.setText("—")

    def refresh(self):
        self.changed()
        self.compute.setEnabled(False)
        self.info.setText(tr("正在计算窗口内的保持时长与幅值…"))
        sig = self.signal
        style = Style(self.codes[self.mode.currentIndex()], self.frac.value(), self.auto.isChecked())
        start, stop = self.first, self.last

        def worker(emit, c):
            series = Series(sig, style, c.is_set)
            return series, series.stats(start, stop, c.is_set)

        def finished(result):
            if self.job is not job:
                return
            self.job = None
            self.compute.setEnabled(True)
            series, stat = result
            self.series = series
            self.style = style
            self.strip.series = series
            self.strip.left = start
            self.strip.span = stop - start
            self.strip.update()
            pp = stat.maximum - stat.minimum if stat.known else None
            for lbl, v in zip(self.values, (stat.minimum, stat.maximum, pp, stat.mean, stat.rms)):
                lbl.setText(short(v))
                lbl.setToolTip(str(v) if v is not None else tr("无有效样本"))
            self.info.setText(
                style.title(sig)
                + tr("    ·    有效时长 {0:.2%}    ·    未知时长 ", stat.known / (stop - start))
                + format_fs(stat.unknown * self.trace.ticks_fs)
            )
            self.ok.setEnabled(True)

        def failed(exc):
            if self.job is job:
                self.job = None
                self.compute.setEnabled(True)
                self.info.setText(str(exc))

        job = self.job = Job(self, worker, finished, failed).start()

    def reject(self):
        if self.job:
            self.job.cancel()
        super().reject()


class PlotRows:
    def init_plots(self):
        self.plots = {}
        self.series = {}
        self.plot_job = None
        self.offsets = [0]

    def restore_plots(self, styles):
        if self.plot_job:
            self.plot_job.cancel()
            self.plot_job = None
        self.plots = styles
        self.series = {}
        if not styles:
            return
        missing = [s for s in self.signals if s.path in styles]
        settings = dict(styles)

        def work(_, stop):
            data = {}
            cache = {}
            for sig in missing:
                style = settings[sig.path]
                key = (id(sig.track), sig.width, style)
                if key not in cache:
                    cache[key] = Series(sig, style, stop.is_set)
                data[sig.path] = cache[key]
            return data

        def done(values):
            if self.plot_job is not job:
                return
            self.plot_job = None
            for name, series in values.items():
                if self.plots.get(name) == series.style:
                    self.series[name] = series
            self.viewport().update()

        def fail(exc):
            if self.plot_job is not job:
                return
            self.plot_job = None
            self.plots.clear()
            self.series.clear()
            self.adjust_bars()
            self.notify.emit(str(exc))

        job = self.plot_job = Job(self, work, done, fail).start()

    def row_offsets(self):
        heights = [0]
        active = self.plots
        h = self.rh
        if not active:
            self.offsets = range(0, (len(self.signals) + 1) * h, h)
            return
        for sig in self.signals:
            heights.append(heights[-1] + (max(74, 2 * h) if sig.path in active else h))
        self.offsets = heights

    def configure_plot(self):
        if not self.trace or not 0 <= self.active < len(self.signals):
            self.notify.emit(tr("请先在波形中选中一根数字总线或实数信号。"))
            return
        sig = self.signals[self.active]
        if sig.path not in self.plots and len(self.plots) >= 24:
            self.notify.emit(tr("最多同时开启 24 根数值曲线，请将部分曲线恢复为数字显示。"))
            return
        t = self.trace
        d = PlotDialog(self, sig)
        if d.exec_() and t is self.trace and sig in self.signals:
            self.active = self.signals.index(sig)
            if d.style is None:
                self.plots.pop(sig.path, None)
                self.series.pop(sig.path, None)
            else:
                self.plots[sig.path] = d.style
                self.series[sig.path] = d.series
            self.adjust_bars()
            start = self.offsets[self.active]
            end = self.offsets[self.active + 1]
            bar = self.verticalScrollBar()
            bar.setValue(min(start, max(bar.value(), end - bar.pageStep())))
            self.moved.emit()
        d.deleteLater()

    def sampled(self, sig, t, base, compact=False):
        style = self.plots.get(sig.path)
        return style.label(sig.track.at(t), sig.width, compact) if style else sig.value(t, base)

    def paint_plot(self, p, sig, y, height, sx, color):
        series = self.series.get(sig.path)
        p.setFont(font(11, mono=True))
        p.setPen(QColor(MUTED))
        if not series:
            p.drawText(sx + 12, y, 230, height, Qt.AlignVCenter, tr("正在计算曲线…"))
            return
        lo, hi = draw_series(p, series, self.left, self.span, sx, y, self.area, height, color)
        p.setPen(QColor(MUTED))
        p.drawText(sx - 62, y + 2, 61, 16, Qt.AlignCenter, short(hi))
        p.drawText(sx - 62, y + height - 19, 61, 16, Qt.AlignCenter, short(lo))
        title = self.plots[sig.path].title(sig)
        p.setFont(font(11))
        p.drawText(
            22,
            y + height - 24,
            sx - 89,
            16,
            Qt.AlignVCenter,
            p.fontMetrics().elidedText(title, Qt.ElideRight, sx - 89),
        )
