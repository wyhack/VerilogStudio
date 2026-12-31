"""Interactive waveform viewer. Drawing is bounded by screen pixels even for dense clocks."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from pathlib import Path

from PyQt5.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QCursor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QDialog,
    QFileDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QSizePolicy,
    QWidget,
)

from .. import layout
from ..i18n import tr
from ..storage import app_home, json_data, save_json
from ..vcd import RADICES, activity_kind, compare, format_fs, formatted, load_vcd
from ..wave_data import Window
from .common import Job, Table, action, buttons, setup_dialog
from .marks import MarkerRows, summary
from .measurement import WaveMeasurements
from .plots import PlotRows
from .stream import HandshakeDialog
from .theme import (
    BG,
    BLUE,
    CYAN,
    DIM,
    GOLD,
    LINE,
    MINT,
    MUTED,
    RED,
    TEXT,
    VIOLET,
    Combo,
    button,
    column,
    font,
    frame,
    label,
    row,
    separator,
    tool,
)

COLORS = [MINT, CYAN, BLUE, VIOLET, GOLD, "#6dd8cf", "#b1d78d", "#df9bbc"]


def interval(space):
    mag = 10 ** math.floor(math.log10(max(1, space)))
    f = space / mag
    return int(mag * (1 if f <= 1 else 2 if f <= 2 else 5 if f <= 5 else 10))


class Canvas(QAbstractScrollArea, PlotRows, MarkerRows):
    notify = pyqtSignal(str)
    moved = pyqtSignal()
    selectSignals = pyqtSignal()
    gotoSignal = pyqtSignal(str)
    exportRange = pyqtSignal()
    measureRequested = pyqtSignal()
    inspectStream = pyqtSignal()
    analyzeRange = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.trace = None
        self.signals = []
        self.left = 0
        self.span = 1
        self.a = 0
        self.b = None
        self.active = 0
        self.radix = 16
        self.radices = {}
        self.rh = 29
        self.init_plots()
        self.init_marks()
        self.label_width = 212
        self.drag = None
        self.drag_start = 0
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(85)
        self.setMinimumWidth(320)
        self.verticalScrollBar().setSingleStep(self.rh)
        self.horizontalScrollBar().valueChanged.connect(self._scroll_time)
        self.verticalScrollBar().valueChanged.connect(self.viewport().update)
        self.setViewportMargins(0, 0, 0, 0)
        self.viewport().setAttribute(Qt.WA_OpaquePaintEvent)
        self._frame = None
        self._revision = 0
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(110)
        self._settle.timeout.connect(self.finish_resize)
        self.setStyleSheet("QAbstractScrollArea {border:0;background:#10151e}")

    def set_trace(self, trace, reuse=False):
        previous = [s.path for s in self.signals]
        self.restore_marks([])
        self.restore_plots({})
        self.trace = trace
        self.drag = None
        lookup = {s.path: s for s in trace.signals}
        signals = [lookup[s] for s in previous if s in lookup] if reuse else []
        self.signals = list(trace.signals) if trace.segmented else signals or trace.defaults()
        self.active = 0
        self.a = trace.begin + round(trace.duration * 0.6)
        self.b = None
        if not reuse:
            self.radices.clear()
        self.fit()

    @property
    def start_x(self):
        return min(self.label_width, max(130, int(self.viewport().width() * 0.45)))

    @property
    def area(self):
        return max(1, self.viewport().width() - self.start_x - 16)

    def px(self, t):
        return self.start_x + (t - self.left) * self.area / self.span

    def tm(self, x):
        return min(
            self.trace.end,
            max(self.trace.begin, round((x - self.start_x) / self.area * self.span + self.left)),
        )

    def picked_time(self, event):
        t = self.tm(event.x())
        if event.modifiers() & Qt.ControlModifier and self.signals:
            return max(self.trace.begin, self.signals[self.active].track.nearest(t))
        return t

    def _scroll_time(self, val):
        if self.trace and self.horizontalScrollBar().maximum():
            self.left = self.trace.begin + val / 1000000 * max(0, self.trace.duration - self.span)
            self.viewport().update()

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    def adjust_bars(self):
        # Selection order, per-row styles and offsets are recalculated together.
        # This path is independent of window resize and exposure.
        self._revision += 1
        if not self.trace:
            return
        lv = max(0, self.trace.duration - self.span)
        bar = self.horizontalScrollBar()
        bar.blockSignals(True)
        bar.setRange(0, 1000000 if lv > 0 else 0)
        bar.setPageStep(min(100000000, max(1, round(1000000 * self.span / lv))) if lv else 1000000)
        bar.setSingleStep(max(1, bar.pageStep() // 12))
        bar.setValue(round((self.left - self.trace.begin) / lv * 1000000) if lv else 0)
        bar.blockSignals(False)
        self.row_offsets()
        self._vertical_range()
        self.viewport().update()

    def _vertical_range(self):
        visible = max(1, self.viewport().height() - self.header)
        self.verticalScrollBar().setRange(0, max(0, self.offsets[-1] - visible))
        self.verticalScrollBar().setPageStep(visible)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if not self.trace:
            return
        # The time range and row heights do not depend on the viewport width.
        if self._frame is not None:
            self._settle.start()
        if e.size().height() != e.oldSize().height():
            self._vertical_range()
        self.viewport().update()

    def finish_resize(self):
        self._settle.stop()
        if self._frame is not None and self._frame[1] != self.viewport().size():
            self.viewport().update()

    def fit(self):
        if self.trace:
            self.left, self.span = self.trace.begin, max(1, self.trace.duration)
            self.adjust_bars()
            self.moved.emit()

    def zoom(self, factor, x=None):
        if not self.trace:
            return
        if x is None:
            x = (
                self.px(self.a)
                if self.left < self.a < self.left + self.span
                else self.start_x + self.area * 0.5
            )
        anchor = max(0, min(1, (x - self.start_x) / self.area))
        span = max(1, min(self.trace.duration, self.span * factor))
        self.left = max(
            self.trace.begin, min(self.trace.end - span, self.left + (self.span - span) * anchor)
        )
        self.span = span
        self.adjust_bars()

    def show_time(self, t):
        if not self.trace:
            return
        self.a = int(max(self.trace.begin, min(t, self.trace.end)))
        if not self.left < self.a < self.left + self.span:
            self.left = max(self.trace.begin, min(self.trace.end - self.span, self.a - self.span / 2))
        self.adjust_bars()
        self.moved.emit()

    def reveal(self, name, when=None):
        if not self.trace:
            return False
        sig = next((s for s in self.trace.signals if s.path == name), None)
        if sig is None:
            return False
        if sig not in self.signals:
            self.signals.append(sig)
        self.active = self.signals.index(sig)
        self.adjust_bars()
        self.verticalScrollBar().setValue(self.offsets[max(0, self.active - 1)])
        self.show_time(when // self.trace.ticks_fs if when is not None else self.a)
        return True

    def edge(self, sign):
        if not self.trace or not self.signals:
            return
        track = self.signals[self.active].track
        pos = bisect_right(track.t, self.a) if sign > 0 else bisect_left(track.t, self.a) - 1
        if 0 <= pos < len(track.t) and self.trace.begin <= track.t[pos] <= self.trace.end:
            self.show_time(track.t[pos])

    def row_at(self, y):
        return (
            bisect_right(self.offsets, y - self.header + self.verticalScrollBar().value()) - 1
            if y >= self.header
            else -1
        )

    def _view_key(self):
        return (
            id(self.trace),
            self.left,
            self.span,
            self.a,
            self.b,
            self.active,
            self.radix,
            self.rh,
            self.label_width,
            self.verticalScrollBar().value(),
            id(self.signals),
            len(self.signals),
            len(self.series),
            self._revision,
            id(self.marks),
            self.header,
            self.viewport().devicePixelRatioF(),
        )

    def has_frame(self):
        return bool(self.trace and self._frame and self._frame[3] == self._view_key())

    def paint_preview(self, p):
        if not self.has_frame():
            return False
        pix, size, old_x, _ = self._frame
        if size == self.viewport().size():
            p.drawPixmap(0, 0, pix)
            return True
        w, h = self.viewport().width(), self.viewport().height()
        sx = self.start_x
        # Keep the legend and row heights at native resolution. Only the time
        # axis is resampled. Always use the original frame, never a preview.
        if h > size.height():
            p.fillRect(0, size.height(), w, h - size.height(), QColor(BG))
        if w == size.width():
            p.drawPixmap(0, 0, pix)
            return True
        if sx > old_x:
            p.fillRect(old_x, 0, sx - old_x, h, QColor(BG))
        p.save()
        p.setClipRect(0, 0, min(sx, old_x), h, Qt.IntersectClip)
        p.drawPixmap(0, 0, pix)
        p.restore()
        ratio = pix.devicePixelRatioF()
        src = QRectF(old_x * ratio, 0, (size.width() - old_x - 16) * ratio, size.height() * ratio)
        p.drawPixmap(QRectF(sx, 0, w - sx - 16, size.height()), pix, src)
        p.drawPixmap(
            QRectF(w - 16, 0, 16, size.height()),
            pix,
            QRectF((size.width() - 16) * ratio, 0, 16 * ratio, src.height()),
        )
        # Keep the time axis, bookmarks and cursor flags sharp. The cached
        # trace uses the old grid, so place labels on a subset of its ticks.
        old_area = max(1, size.width() - old_x - 16)
        step = interval(82 * self.span / old_area)
        gap = step * self.area / self.span
        step *= max(1, math.ceil(52 / gap))
        p.save()
        old_hits = self.mark_hits
        try:
            p.setClipRect(0, 0, w, self.header, Qt.IntersectClip)
            # The grid is already part of the resampled trace. Its labels
            # and the cursor flags are the only things that need new glyphs.
            # A flag at the very left can extend into the name column.
            # Redraw that area too if the old flag or a bookmark overlaps it.
            redraw = sx != old_x or self.header > 27 or any(
                cursor is not None and 0 <= (cursor - self.left) * old_area <= 8 * self.span
                for cursor in (self.a, self.b)
            )
            self._scale(p, w, self.header, sx, self.header, step, legend=redraw)
            self.paint_marks(p, sx, w, h)
            self._cursors(p, h, self.header)
        finally:
            self.mark_hits = old_hits
            p.restore()
        return True

    def paintEvent(self, event):
        view = self.viewport()
        p = QPainter(view)
        key = self._view_key()
        if (
            self._frame
            and (self._settle.isActive() or self._frame[1] == view.size())
            and self.paint_preview(p)
        ):
            return
        self._settle.stop()
        width = math.ceil(view.width() * view.devicePixelRatioF())
        height = math.ceil(view.height() * view.devicePixelRatioF())
        if not self.trace or width * height > 12 * 1024 * 1024 or not width or not height:
            self._frame = None
            self._draw(p)
            return
        # Reuse one bounded, high-DPI backing image for the life of this trace.
        if (
            self._frame
            and self._frame[1] == view.size()
            and self._frame[0].devicePixelRatioF() == view.devicePixelRatioF()
        ):
            pix = self._frame[0]
        else:
            pix = QPixmap(width, height)
            if pix.isNull():
                self._frame = None
                self._draw(p)
                return
            pix.setDevicePixelRatio(view.devicePixelRatioF())
        painter = QPainter(pix)
        try:
            self._draw(painter)
        finally:
            painter.end()
        self._frame = (pix, view.size(), self.start_x, key)
        p.drawPixmap(0, 0, pix)

    def _draw(self, p):
        p.fillRect(self.viewport().rect(), QColor(BG))
        if not self.trace:
            p.setFont(font(14))
            p.setPen(QColor(DIM))
            p.drawText(self.viewport().rect(), Qt.AlignCenter, tr("按 F5 运行仿真，或打开已有 VCD 文件"))
            return
        w, h = self.viewport().width(), self.viewport().height()
        sx = self.start_x
        header = self.header
        self._scale(p, w, h, sx, header)
        p.save()
        p.setClipRect(0, header, w, h - header)
        skip = self.verticalScrollBar().value()
        if len(self.offsets) != len(self.signals) + 1:
            self.row_offsets()
        begin = max(0, bisect_right(self.offsets, skip) - 1)
        end = min(len(self.signals), bisect_left(self.offsets, skip + h))
        for i in range(begin, end):
            s = self.signals[i]
            y = header + self.offsets[i] - skip
            height = self.offsets[i + 1] - self.offsets[i]
            color = COLORS[i % len(COLORS)]
            if i == self.active:
                p.fillRect(0, y, w, height, QColor(47, 78, 90, 45))
            p.fillRect(0, y + height - 1, w, 1, QColor("#1c2632"))
            p.fillRect(11, y + height // 2 - 5, 3, 11, QColor(color))
            p.setFont(font(13, mono=True))
            p.setPen(QColor(TEXT))
            span = s.span or (f"[{s.width - 1}:0]" if s.width > 1 else "")
            needed = sx - 88
            name = s.name + (" " + span if span else "")
            p.drawText(
                22,
                y,
                needed,
                height,
                Qt.AlignVCenter,
                p.fontMetrics().elidedText(name, Qt.ElideMiddle, needed),
            )
            base = self.radices.get(s.path, self.radix)
            value = self.sampled(s, self.a, base, True)
            p.setPen(QColor(RED if value.upper() == "X" else color))
            p.drawText(
                sx - 58, y, 55, height, Qt.AlignCenter, p.fontMetrics().elidedText(value, Qt.ElideLeft, 54)
            )
            if s.path in self.plots:
                self.paint_plot(p, s, y, height, sx, color)
                continue
            p.save()
            p.setClipRect(sx, max(header, y), w - sx, self.rh, Qt.IntersectClip)
            self.paint_signal(p, s, base, y, color)
            p.restore()
        p.restore()
        p.fillRect(sx - 63, 0, 1, h, QColor(LINE))
        p.fillRect(sx - 1, 0, 1, h, QColor("#334151"))
        self.paint_marks(p, sx, w, h)
        self._cursors(p, h, header)

    def _scale(self, p, w, h, sx, header, step=None, *, legend=True):
        if legend:
            p.fillRect(0, 0, w, header, QColor("#182230"))
            p.setFont(font(12))
            p.setPen(QColor("#9aadc4"))
            p.drawText(15, 0, sx - 75, 27, Qt.AlignVCenter, tr("信号名"))
            p.drawText(sx - 60, 0, 57, 27, Qt.AlignCenter, tr("值 @ A"))
        else:
            p.fillRect(sx, 0, w - sx, header, QColor("#182230"))
        p.save()
        p.setClipRect(sx, 0, max(1, w - sx), h, Qt.IntersectClip)
        # The viewport cannot change during this paint. Avoid querying Qt for
        # its geometry again for every tick, subdivision and cursor.
        area = max(1, w - sx - 16)
        span, left = self.span, self.left
        if step is None:
            step = interval(82 * span / area)
        first = (
            -(-left // step) * step if type(left) is int else math.ceil(left / step) * step
        )
        unit = self.trace.unit(span)
        cursors = [sx + (c - left) * area / span for c in (self.a, self.b) if c is not None]
        subdivisions = [n * step / 5 * area / span for n in range(1, 5)] if step >= 5 else ()
        grid, major, minor = QColor("#23303f"), QColor("#53667b"), QColor("#3d5063")
        p.setPen(QColor("#9aadc3"))
        p.setFont(font(12, mono=True))
        metrics = p.fontMetrics()
        occupied = sx
        for tick in range(first, int(left + span) + 1, step):
            exact = sx + (tick - left) * area / span
            x = round(exact)
            t = self.trace.label(tick, unit)
            if h > header:
                p.fillRect(x, header, 1, h - header, grid)
            p.fillRect(x, 20, 1, 7, major)
            tw = metrics.horizontalAdvance(t)
            tx = min(x + 5, w - tw - 4)
            if tx >= occupied and not any(tx - 9 < c < tx + tw + 9 for c in cursors):
                p.drawText(tx, 1, tw + 1, 22, Qt.AlignVCenter, t)
                occupied = tx + tw + 6
            for offset in subdivisions:
                p.fillRect(round(exact + offset), 23, 1, 4, minor)
        p.restore()
        p.fillRect(0, header - 1, w, 1, QColor(LINE))

    def _cursors(self, p, h, header):
        for pos, color, name in ((self.b, VIOLET, "B"), (self.a, "#f3bd67", "A")):
            if pos is None or not self.left <= pos <= self.left + self.span:
                continue
            x = round(self.px(pos))
            p.fillRect(x, header - 7, 1, h, QColor(color))
            p.fillRect(x - 7, 1, 15, 18, QColor(color))
            p.setFont(font(12, QFont.Bold, True))
            p.setPen(QColor(BG))
            p.drawText(x - 7, 0, 15, 18, Qt.AlignCenter, name)
            p.setBrush(QColor(color))
            p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(x - 7, 19), QPointF(x + 8, 19), QPointF(x + 0.5, 24)]))

    def paint_signal(self, p, s, radix, y, color):
        t, v = s.track.t, s.track.v
        left, span, sx, area = self.left, self.span, self.start_x, self.area
        right = left + span
        per_pixel = span / area
        # A vector needs room for both sides of its 1.55 px outline.
        # Group unresolved transitions without bridging a stable interval.
        dense_width = 0.85 if s.width == 1 else 3.1
        max_step = dense_width * per_pixel
        shades = (color, RED, "#9babc5")
        pens = tuple(QPen(QColor(c), 1.55) for c in shades)
        fills = [QColor(c) for c in shades]
        activity = [QColor(c) for c in shades]
        for tint in fills:
            tint.setAlpha(22)
        activity[0].setAlpha(160)
        activity[1].setAlpha(235)
        activity[2].setAlpha(220)
        alerts = {1: [], 2: []}
        dense_mode = None
        dense_left = dense_right = 0.0
        j = bisect_right(t, left) - 1
        upper, lower = y + 6, y + self.rh - 7
        mid = (upper + lower) / 2
        p.setFont(font(12, QFont.Medium, True))
        p.setRenderHint(QPainter.Antialiasing, True)

        def band(begin, end, kind):
            if kind:
                x = round(begin)
                alerts[kind].append((x, max(1, round(end) - x)))
            else:
                p.fillRect(QRectF(begin, upper, end - begin, lower - upper), activity[kind])

        while j < len(t):
            start = max(left, t[j]) if j >= 0 else left
            if start >= right:
                break
            stop = min(right, t[j + 1]) if j + 1 < len(t) else right
            x1 = sx + (start - left) * area / span
            x2 = sx + (stop - left) * area / span
            if x2 - x1 < dense_width and j + 1 < len(t):
                j, mode = s.track.activity_span(j, min(right, start + per_pixel), max_step)
                if mode != dense_mode:
                    if dense_mode is not None:
                        band(dense_left, dense_right, dense_mode)
                    dense_mode, dense_left = mode, x1
                dense_right = max(x1 + 1.25, sx + (min(right, t[j]) - left) * area / span)
                continue
            if dense_mode is not None:
                band(dense_left, dense_right, dense_mode)
                dense_mode = None
            value = v[j] if j >= 0 else "x"
            mode = activity_kind(value)
            p.setPen(pens[mode])
            if s.width == 1 and value in ("0", "1", "x", "z"):
                y0 = upper if value == "1" else (lower if value == "0" else mid)
                if j > 0 and start == t[j]:
                    old = upper if v[j - 1] == "1" else lower if v[j - 1] == "0" else mid
                    p.drawLine(QPointF(x1, old), QPointF(x1, y0))
                if value == "1":
                    p.fillRect(QRectF(x1, upper, x2 - x1, lower - upper), fills[mode])
                p.drawLine(QPointF(x1, y0), QPointF(x2, y0))
            else:
                d = min(3.5, (x2 - x1) / 2)
                shape = QPolygonF(
                    [
                        QPointF(x1, mid),
                        QPointF(x1 + d, upper),
                        QPointF(x2 - d, upper),
                        QPointF(x2, mid),
                        QPointF(x2 - d, lower),
                        QPointF(x1 + d, lower),
                    ]
                )
                p.setBrush(fills[mode])
                p.drawPolygon(shape)
                if x2 - x1 > 15:
                    txt = formatted(value, s.width, radix)
                    p.setPen(QColor(TEXT))
                    p.drawText(
                        QRectF(x1 + 4, upper - 2, x2 - x1 - 8, lower - upper + 4),
                        Qt.AlignCenter,
                        p.fontMetrics().elidedText(txt, Qt.ElideMiddle, int(x2 - x1) - 9),
                    )
            j += 1
        if dense_mode is not None:
            band(dense_left, dense_right, dense_mode)
        # Fractional edges of neighboring spans must not blend away a transient.
        # Paint Z, then X, aligned to a whole pixel. Cursor lines remain on top.
        for kind in (2, 1):
            for x, width in alerts[kind]:
                p.fillRect(x, upper, width, lower - upper, activity[kind])

    def wheelEvent(self, e):
        if not self.trace:
            return
        if e.modifiers() & Qt.ShiftModifier:
            self.left = max(
                self.trace.begin,
                min(self.trace.end - self.span, self.left - e.angleDelta().y() / 1200 * self.span),
            )
            self.adjust_bars()
        elif e.modifiers() & Qt.AltModifier:
            self.rh = min(90, max(24, self.rh + (3 if e.angleDelta().y() > 0 else -3)))
            self.verticalScrollBar().setSingleStep(self.rh)
            self.adjust_bars()
        elif e.pos().x() < self.start_x:
            super().wheelEvent(e)
        else:
            self.zoom(0.72 if e.angleDelta().y() > 0 else 1 / 0.72, e.pos().x())

    def menu(self, idx):
        if not 0 <= idx < len(self.signals):
            return
        sig = self.signals[idx]
        menu = QMenu(self)
        action(menu, tr("跳转源码"), lambda: self.gotoSignal.emit(sig.path), glyph="forward")
        action(menu, tr("数值曲线与定点统计…"), self.configure_plot, glyph="pulse")
        action(menu, tr("查找与测量…"), self.measureRequested.emit, glyph="search")
        action(menu, tr("逐拍检查 Valid / Ready…"), self.inspectStream.emit, glyph="wave")
        action(menu, tr("添加波形书签…"), self.add_mark, glyph="marker")
        action(menu, tr("管理波形书签…"), self.manage_marks)
        action(menu, tr("复制层次名"), lambda: QApplication.clipboard().setText(sig.path), glyph="copy")
        action(
            menu,
            tr("复制 A 点值"),
            lambda: QApplication.clipboard().setText(
                self.sampled(sig, self.a, self.radices.get(sig.path, self.radix))
            ),
        )
        action(menu, tr("导出显示信号 CSV…"), self.exportRange.emit, glyph="save")
        action(menu, tr("AI 分析游标区间…"), self.analyzeRange.emit, glyph="spark")
        sub = menu.addMenu(tr("此信号进制"))
        for title, code in RADICES.items():
            action(sub, title, lambda b=code: self.set_radix(b, sig.path))
        menu.addSeparator()
        action(menu, tr("上移"), lambda: self.reorder(idx, -1), glyph="up").setEnabled(idx > 0)
        action(menu, tr("下移"), lambda: self.reorder(idx, 1), glyph="down").setEnabled(
            idx + 1 < len(self.signals)
        )
        action(menu, tr("移出显示"), lambda: self.reorder(idx, 0), glyph="close")
        menu.exec_(QCursor.pos())

    def set_radix(self, radix, name=None):
        self._revision += 1
        if name:
            self.radices[name] = radix
        else:
            self.radix = radix
            self.radices.clear()
        self.viewport().update()

    def reorder(self, idx, offset):
        entry = self.signals.pop(idx)
        if offset:
            self.signals.insert(idx + offset, entry)
        else:
            self.plots.pop(entry.path, None)
            self.series.pop(entry.path, None)
        self.active = max(0, min(idx + offset, len(self.signals) - 1))
        self.adjust_bars()
        self.moved.emit()

    def mousePressEvent(self, e):
        if self._settle.isActive():
            self.finish_resize()
            self.viewport().repaint()
        if self.trace is None:
            return
        x = e.x()
        if 27 <= e.y() < self.header:
            mark = self.mark_hit(e)
            if mark and e.button() == Qt.LeftButton:
                self.goto_mark(mark)
            elif x < self.start_x or e.button() == Qt.RightButton:
                self.manage_marks()
            return
        idx = self.row_at(e.y())
        if 0 <= idx < len(self.signals):
            self.active = idx
            self.viewport().update()
        if e.button() == Qt.MiddleButton:
            self.drag = ("pan", x, self.left)
            self.viewport().setCursor(Qt.ClosedHandCursor)
        elif abs(x - self.start_x) < 5 and e.button() == Qt.LeftButton and e.y() < self.header:
            self.drag = ("resize", x, 0)
        elif x < self.start_x:
            if e.button() == Qt.RightButton:
                self.menu(idx)
        elif e.button() == Qt.RightButton or e.modifiers() & Qt.ShiftModifier:
            self.b = self.picked_time(e)
            self.drag = ("B", x, 0)
        else:
            self.a = self.picked_time(e)
            self.drag = ("A", x, 0)
        self.moved.emit()
        self.viewport().update()

    def mouseDoubleClickEvent(self, e):
        if not self.trace:
            return
        if 27 <= e.y() < self.header:
            return
        if e.x() < self.start_x:
            idx = self.row_at(e.y())
            if 0 <= idx < len(self.signals):
                self.gotoSignal.emit(self.signals[idx].path)
            else:
                self.selectSignals.emit()
        else:
            self.fit()

    def mouseMoveEvent(self, e):
        if not self.trace:
            return
        if self.drag:
            mode, x, origin = self.drag
            if mode == "resize":
                self.label_width = min(700, max(150, e.x()))
            elif mode == "pan":
                self.left = max(
                    self.trace.begin,
                    min(self.trace.end - self.span, origin - (e.x() - x) * self.span / self.area),
                )
                self.adjust_bars()
            elif mode == "A":
                self.a = self.picked_time(e)
            elif mode == "B":
                self.b = self.picked_time(e)
            self.viewport().update()
            self.moved.emit()
        else:
            idx = self.row_at(e.y())
            self.viewport().setCursor(
                Qt.SplitHCursor
                if abs(e.x() - self.start_x) < 5 and e.y() < self.header
                else Qt.CrossCursor
                if e.x() >= self.start_x
                else Qt.ArrowCursor
            )
            if mark := self.mark_hit(e):
                self.viewport().setCursor(Qt.PointingHandCursor)
                self.viewport().setToolTip(summary(mark))
            elif e.x() < self.start_x and 0 <= idx < len(self.signals):
                sig = self.signals[idx]
                self.viewport().setToolTip(
                    tr(
                        "{0}   ·   {1} 位\nA = {2}",
                        sig.path,
                        sig.width,
                        self.sampled(sig, self.a, self.radices.get(sig.path, self.radix)),
                    )
                )
            else:
                self.viewport().setToolTip(
                    tr(
                        "左键 A  ·  右键 B  ·  按住 Ctrl 吸附跳变  ·  中键平移  ·  滚轮缩放  ·  Alt+滚轮调整行高"
                    )
                )

    def mouseReleaseEvent(self, e):
        self.drag = None
        self.viewport().unsetCursor()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_M and not e.modifiers():
            self.add_mark()
        elif e.key() == Qt.Key_Left:
            self.edge(-1)
        elif e.key() == Qt.Key_Right:
            self.edge(1)
        elif e.key() == Qt.Key_Escape:
            self.b = None
            self.moved.emit()
            self.viewport().update()
        elif e.key() == Qt.Key_Delete and self.signals:
            self.reorder(self.active, 0)
        elif e.key() in (Qt.Key_Equal, Qt.Key_Plus):
            self.zoom(0.5)
        elif e.key() == Qt.Key_Minus:
            self.zoom(2)
        elif e.key() == Qt.Key_Home:
            self.fit()
        else:
            super().keyPressEvent(e)


class SignalPicker(QDialog):
    def __init__(self, parent, trace, selected):
        super().__init__(parent)
        lay = setup_dialog(self, tr("选择波形信号"), 680, 540)
        self.names = [s.path for s in selected]
        self.signals = trace.signals
        self.chosen = set(self.names)
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("按层次路径或信号名过滤"))
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self.refresh)
        lay.addWidget(self.query)
        bar = row(spacing=6)
        bar.addWidget(button(tr("全选匹配项"), lambda: self.mark(True)))
        bar.addWidget(button(tr("取消匹配项"), lambda: self.mark(False)))
        bar.addWidget(button(tr("仅顶层"), self.default))
        bar.addStretch()
        self.hint = label("", DIM)
        bar.addWidget(self.hint)
        lay.addLayout(bar)
        self.list = QListWidget()
        self.list.setFont(font(14, mono=True))
        self.list.itemChanged.connect(self.changed)
        lay.addWidget(self.list, 1)
        lay.addLayout(buttons(self, tr("应用")))
        self.refresh()

    def refresh(self, *_):
        self.list.blockSignals(True)
        self.list.clear()
        q = self.query.text().strip().lower()
        self.visible = [s for s in self.signals if q in s.path.lower()]
        for s in self.visible[:3000]:
            item = QListWidgetItem(f"{s.path}  {s.span}   ·   {s.kind}")
            item.setData(Qt.UserRole, s.path)
            item.setCheckState(Qt.Checked if s.path in self.chosen else Qt.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.update_count()

    def update_count(self):
        text = tr("已选 {0}   /   匹配 {1}", len(self.chosen), len(self.visible))
        self.hint.setText(text + (tr("（列出前 3000）") if len(self.visible) > 3000 else ""))

    def mark(self, on):
        for s in self.visible:
            (self.chosen.add if on else self.chosen.discard)(s.path)
        self.refresh()

    def default(self):
        depth = min(s.path.count(".") for s in self.signals)
        self.chosen = {s.path for s in self.signals if s.path.count(".") == depth}
        self.refresh()

    def changed(self, item):
        name = item.data(Qt.UserRole)
        (self.chosen.add if item.checkState() == Qt.Checked else self.chosen.discard)(name)
        self.update_count()

    def result_signals(self):
        ordered = {v: i for i, v in enumerate(self.names)}
        return sorted(
            [s for s in self.signals if s.path in self.chosen],
            key=lambda s: ordered.get(s.path, len(ordered)),
        )


class WaveView(QWidget):
    inspectStream = pyqtSignal()
    status = pyqtSignal(str)
    external = pyqtSignal(object)
    jump = pyqtSignal(str)
    ready = pyqtSignal()
    analyzeRange = pyqtSignal()

    def __init__(self):
        super().__init__()
        outer = column(self)
        bar = frame("bar", 39)
        bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        top = row(bar, (9, 3, 8, 4), 4)
        self.canvas = Canvas()
        self.canvas.notify.connect(self.status.emit)
        self.canvas.selectSignals.connect(self.choose)
        self.canvas.gotoSignal.connect(self.jump)
        self.canvas.analyzeRange.connect(self.analyzeRange)
        self.canvas.exportRange.connect(self.export_csv)
        self.canvas.measureRequested.connect(self.measure)
        self.canvas.inspectStream.connect(self.inspectStream)
        self.canvas.moved.connect(self.update_state)
        self.directory = Path.home()
        self.save_directory = Path.home()
        self.project_key = ""
        self.view_key = ""
        self.view_path = app_home() / "wave-views.json"
        self.job = None
        self.export_job = None
        self.serial = 0
        self.caption = ""
        self.selector = tool("list", tr("挑选信号和层次"), self.choose, text=tr("信号"), role="ghost")
        self.radix = Combo()
        self.radix.setFixedWidth(110)
        self.radix.addItems(RADICES.keys())
        self.radix.setToolTip(tr("全局进制。右击信号名可单独设置。"))
        self.radix.currentTextChanged.connect(lambda s: self.canvas.set_radix(RADICES[s]))
        self.tools = [
            tool("open", tr("打开 VCD 文件"), self.pick_file),
            self.selector,
            separator(),
            tool("zoom_in", tr("放大（滚轮上）"), lambda: self.canvas.zoom(0.5)),
            tool("zoom_out", tr("缩小（滚轮下）"), lambda: self.canvas.zoom(2)),
            tool("fit", tr("适应窗口（Home）"), self.canvas.fit),
            separator(),
            tool("previous", tr("选中信号的上一跳变（←）"), lambda: self.canvas.edge(-1)),
            tool("next", tr("选中信号的下一跳变（→）"), lambda: self.canvas.edge(1)),
            tool("cursor", tr("输入精确时间定位 A、B 游标"), self.position_cursors),
            self.radix,
        ]
        for widget in self.tools:
            top.addWidget(widget)
        top.addStretch()
        self.cursor = label("", GOLD, 12, QFont.Medium, True)
        self.delta = label("", VIOLET, 12, QFont.Medium, True)
        self.reset_b = tool("close", tr("清除 B 游标（Esc）"), self.clear_b, side=20, size=13)
        self.title = label("", DIM, 12)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.title, 1)
        top.addWidget(self.cursor)
        top.addWidget(self.delta)
        top.addWidget(self.reset_b)
        self.extra_sep = separator()
        top.addWidget(self.extra_sep)
        self.mark_button = tool(
            "marker", tr("管理波形书签  Ctrl+Shift+B    ·    M 新增书签"), self.canvas.manage_marks
        )
        top.addWidget(self.mark_button)
        self.measure_button = tool("search", tr("查找跳变、指定值与测量时钟  Ctrl+Alt+F"), self.measure)
        top.addWidget(self.measure_button)
        self.ai_button = tool("spark", tr("AI 分析 A、B 游标间显示的信号"), self.analyzeRange.emit, VIOLET)
        top.addWidget(self.ai_button)
        self.csv_button = tool("save", tr("导出显示信号 CSV，有 B 时只导出游标区间"), self.export_csv)
        top.addWidget(self.csv_button)
        self.compare_button = tool("compare", tr("与参考 VCD 比对当前显示信号"), self.compare_file)
        self.ext_button = tool("ext", tr("用外部查看器打开"), self.open_external)
        top.addWidget(self.compare_button)
        top.addWidget(self.ext_button)
        outer.addWidget(bar)
        outer.addWidget(self.canvas, 1)
        self.update_state()

    def remember_view(self):
        if not self.view_key or not self.canvas.trace or not self.canvas.signals:
            return
        try:
            values = json_data(self.view_path)
            values.pop(self.view_key, None)
            values[self.view_key] = layout.capture(self.canvas)
            save_json(self.view_path, dict(list(values.items())[-25:]))
        except (OSError, ValueError) as exc:
            self.status.emit(str(exc))

    def apply_view(self, values):
        result = layout.apply(self.canvas, values)
        with QSignalBlocker(self.radix):
            self.radix.setCurrentIndex(list(RADICES.values()).index(self.canvas.radix))
        return result

    def defaults(self):
        c = self.canvas
        if c.trace:
            c.label_width, c.rh = 212, 29
            c.verticalScrollBar().setSingleStep(c.rh)
            c.verticalScrollBar().setValue(0)
            self.radix.setCurrentIndex(0)
            marks = c.marks
            c.set_trace(c.trace, False)
            c.restore_marks(marks)
            c.adjust_bars()
            self.status.emit(tr("已恢复默认显示。"))

    def save_view(self):
        try:
            values = layout.capture(self.canvas)
            path, _ = QFileDialog.getSaveFileName(
                self,
                tr("保存波形配置"),
                str(self.save_directory / "signals.wave.json"),
                tr("波形配置 (*.json)"),
            )
            if path:
                if Path(path).suffix.lower() != ".json":
                    raise ValueError(tr("请使用 .json 扩展名。"))
                save_json(Path(path), values)
                self.status.emit(tr("已保存波形配置  ") + path)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("无法保存配置"), str(exc))

    def open_view(self):
        if not self.canvas.trace:
            self.status.emit(tr("请先打开波形。"))
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("加载波形配置"), str(self.save_directory), tr("波形配置 (*.json)")
        )
        if path:
            try:
                if Path(path).stat().st_size > 8 * 1024 * 1024:
                    raise ValueError(tr("波形配置超过 8 MiB，请核对文件。"))
                self.status.emit(self.apply_view(json_data(Path(path))))
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, tr("无法加载配置"), str(exc))

    def measure(self):
        c = self.canvas
        if not c.trace or not c.signals:
            self.status.emit(tr("请先打开波形并添加待测信号。"))
            return
        if c.trace.note:
            self.status.emit(tr("波形载入不完整，请缩小波形范围再测量。"))
            return
        d = WaveMeasurements(self, c)
        d.exec_()
        d.deleteLater()

    def handshake(self):
        c = self.canvas
        if not c.trace or not c.signals or c.trace.note:
            self.status.emit(tr("请先打开完整 VCD 并在“信号”中选择时钟和握手接口。"))
            return
        if len(c.signals) > 2048:
            self.status.emit(tr("请先在“信号”中将显示列表缩小至 2048 根以内，再选择待测接口。"))
            return
        dialog = HandshakeDialog(self, c, self.save_directory)
        dialog.located.connect(self.status)
        dialog.exec_()
        dialog.deleteLater()

    def ai_context(self):
        return Window.from_canvas(self.canvas, require_b=True).context()

    def export_csv(self):
        if self.export_job:
            return
        try:
            data = Window.from_canvas(self.canvas)
        except ValueError as exc:
            self.status.emit(str(exc))
            return
        title = tr("导出 A、B 游标间信号") if data.b is not None else tr("导出显示信号的完整时段")
        filename, _ = QFileDialog.getSaveFileName(
            self, title, str(self.save_directory / "signals.csv"), "CSV (*.csv)"
        )
        if not filename:
            return
        progress = QProgressDialog(tr("正在按信号跳变时刻导出…"), tr("取消"), 0, 0, self)
        progress.setWindowTitle("Verilog Studio")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(250)

        def finish(count, error=None):
            self.export_job = None
            progress.close()
            progress.deleteLater()
            if isinstance(error, InterruptedError):
                self.status.emit(tr("已取消导出，目标文件未修改。"))
            elif error:
                QMessageBox.warning(self, tr("波形导出失败"), str(error))
            else:
                self.status.emit(
                    tr("已导出 {0} 根信号、{1:,} 个时刻到 {2}", len(data.signals), count, filename)
                )

        self.export_job = Job(
            self,
            lambda emit, cancel: data.write_csv(Path(filename), cancel.is_set),
            finish,
            lambda error: finish(0, error),
        )
        progress.canceled.connect(self.export_job.cancel)
        self.export_job.start()

    def position_cursors(self):
        c = self.canvas
        t = c.trace
        if not t:
            self.status.emit(tr("请先打开一份 VCD 波形。"))
            return
        d = QDialog(self)
        lay = setup_dialog(d, tr("定位波形游标"), 478, 252)
        lay.addWidget(
            label(
                tr(
                    "范围  {0} ～ {1}    ·    省略单位按 {2} 处理",
                    t.exact(t.begin),
                    t.exact(t.end),
                    t.unit(),
                ),
                DIM,
            )
        )
        edits = []
        for name, value in [("A", c.a), ("B", c.b)]:
            line = row(spacing=13)
            line.addWidget(label(name, GOLD if name == "A" else VIOLET, 15, QFont.DemiBold))
            edit = QLineEdit(t.exact(value) if value is not None else "")
            edit.setPlaceholderText(tr("留空清除 B") if name == "B" else tr("例如 120 ns"))
            line.addWidget(edit)
            edits.append(edit)
            lay.addLayout(line)
        alert = label(tr("支持 fs、ps、ns、us、ms、s。按住 Ctrl 点击波形可吸附跳变。"), MUTED, 12)
        alert.setWordWrap(True)
        lay.addWidget(alert)

        def apply_times():
            if c.trace is not t:
                d.reject()
                return
            try:
                a = t.parse_time(edits[0].text())
                b = t.parse_time(edits[1].text()) if edits[1].text().strip() else None
            except ValueError as exc:
                alert.setText(str(exc))
                alert.setStyleSheet(f"color:{GOLD}")
                return
            c.b = b
            if b is not None and abs(b - a) >= c.span:
                c.fit()
            c.show_time(a)
            if b is not None and not c.left <= b <= c.left + c.span:
                c.left = max(t.begin, min(t.end - c.span, (a + b - c.span) / 2))
                c.adjust_bars()
            d.accept()

        lay.addLayout(buttons(d, tr("定位"), apply_times))
        edits[0].selectAll()
        edits[0].setFocus()
        d.exec_()

    def clear_b(self):
        self.canvas.b = None
        self.canvas.viewport().update()
        self.update_state()

    def clear(self, keep_selection=False):
        self.remember_view()
        self.view_key = ""
        self.serial += 1
        if self.job:
            self.job.cancel()
        self.canvas.restore_marks([])
        self.canvas.restore_plots({})
        self.canvas.trace = None
        self.canvas._frame = None
        self.canvas._settle.stop()
        self.canvas.drag = None
        self.canvas.b = None
        if not keep_selection:
            self.canvas.signals = []
        self.canvas.horizontalScrollBar().setRange(0, 0)
        self.canvas.verticalScrollBar().setRange(0, 0)
        self.canvas.viewport().update()
        self.caption = ""
        self.update_state()

    def update_state(self):
        c = self.canvas
        t = c.trace
        for w in self.tools[1:]:
            w.setEnabled(t is not None)
        self.selector.setText(tr(" 信号") + (f" {len(c.signals)}" if t else ""))
        self.cursor.setText("A  " + t.label(c.a) if t else "")
        self.cursor.setToolTip(t.exact(c.a) if t else "")
        show_b = t is not None and c.b is not None
        self.reset_b.setVisible(show_b)
        self.delta.setText(f"  B  {t.label(c.b)}    Δ  {t.label(abs(c.b - c.a))}" if show_b else "")
        self._delta_width = (
            self.cursor.sizeHint().width() + self.delta.sizeHint().width() + 228 if show_b else 0
        )
        self.delta.setToolTip(f"B  {t.exact(c.b)}    Δ  {t.exact(abs(c.b - c.a))}" if show_b else "")
        self.title.setToolTip(str(t.file) if t else "")
        self._arrange_tools()

    def _arrange_tools(self):
        c, t = self.canvas, self.canvas.trace
        show_b = t is not None and c.b is not None
        if show_b:
            gap = "\n" if self.width() < self._delta_width else "  "
            self.delta.setText(f"  B  {t.label(c.b)}{gap}  Δ  {t.label(abs(c.b - c.a))}")
        self.title.setText(self.caption if not show_b and self.width() >= 850 else "")
        self.compact_tools()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_delta_width") and e.size().width() != e.oldSize().width():
            low, high = getattr(self, "_tool_range", (0, 0))
            if not low <= self.width() < high:
                self._arrange_tools()

    def compact_tools(self):
        # Reserve the measured labels and essential buttons before offering optional controls.
        both = self.canvas.trace and self.canvas.b is not None
        required = self.cursor.sizeHint().width() + 8
        if both:
            required += self.delta.sizeHint().width() + 28
        width = self.width()
        room = width - required - 192
        low, high = 0, 1 << 30

        # All choices remain identical until the first threshold in either
        # direction. Derive both bounds from the actual text metrics.
        def fits(threshold):
            nonlocal low, high
            if width < threshold:
                high = min(high, threshold)
                return False
            low = max(low, threshold)
            return True

        fits(self._delta_width if both else 850)

        def allocate(cost):
            nonlocal room
            if not fits(width - room + cost):
                return False
            room -= cost
            return True

        self.measure_button.setVisible(allocate(32))
        self.mark_button.setVisible(allocate(32))
        text_width = self.selector.fontMetrics().horizontalAdvance(self.selector.text()) + 48
        show_text = allocate(text_width - 34)
        self.selector.setToolButtonStyle(
            Qt.ToolButtonTextBesideIcon if show_text else Qt.ToolButtonIconOnly
        )
        self.selector.setFixedWidth(text_width if show_text else 34)
        self.radix.setVisible(allocate(114))
        zoom = allocate(64)
        for i in (3, 4):
            self.tools[i].setVisible(zoom)
        self.ai_button.setVisible(allocate(32))
        self.compare_button.setVisible(allocate(32))
        edges = allocate(69)
        for i in (6, 7, 8):
            self.tools[i].setVisible(edges)
        self.csv_button.setVisible(allocate(32))
        self.ext_button.setVisible(allocate(32))
        self.extra_sep.setVisible(not self.measure_button.isHidden())
        self.title.setVisible(fits(width - room + 111) and not both)
        self._tool_range = low, high

    def choose(self):
        c = self.canvas
        if c.trace:
            dlg = SignalPicker(self, c.trace, c.signals)
            if dlg.exec_():
                c.signals = dlg.result_signals()
                names = {s.path for s in c.signals}
                c.plots = {k: v for k, v in c.plots.items() if k in names}
                c.series = {k: v for k, v in c.series.items() if k in names}
                c.active = 0
                c.adjust_bars()
                self.update_state()

    def pick_file(self):
        p, _ = QFileDialog.getOpenFileName(self, tr("打开波形"), str(self.directory), "VCD (*.vcd)")
        if p:
            self.load(Path(p))

    def focus_failure(self, stamp):
        t = self.canvas.trace
        if not t or stamp is None:
            return
        tick, remainder = divmod(stamp, t.ticks_fs)
        if remainder or tick > t.end or tick < t.begin:
            self.status.emit(tr("失败时刻不在此波形记录范围内，或没有对齐波形步长。"))
            return
        self.canvas.b = None
        self.canvas.show_time(tick)
        self.status.emit(tr("已定位首次失败  A = {0}  ·  左键和右键可测量失败前后的间隔", t.exact(tick)))

    def pick_segment(self, current=False):
        if current:
            if self.canvas.trace is None:
                self.status.emit(tr("请先打开波形。"))
                return
            self.load(self.canvas.trace.file, segment=True)
        else:
            name, _ = QFileDialog.getOpenFileName(
                self, tr("按信号与时段打开"), str(self.directory), "VCD (*.vcd)"
            )
            if name:
                self.load(name, segment=True)

    def load(self, path, caption="", reuse=False, focus=None, failure_fs=None, *, segment=False):
        path = Path(path)
        self.directory = path.parent
        self.serial += 1
        request_id = self.serial
        if self.job:
            self.job.cancel()

        def done(trace):
            if self.serial != request_id:
                return
            self.job = None
            self.remember_view()
            self.caption = caption or trace.file.name
            top = trace.signals[0].path.partition(".")[0]
            self.view_key = (
                (self.project_key + "|" + top) if self.project_key and not trace.segmented else ""
            )
            self.canvas.set_trace(trace, reuse and not self.view_key)
            saved = json_data(self.view_path).get(self.view_key) if self.view_key else None
            if saved:
                try:
                    self.status.emit(self.apply_view(saved))
                except ValueError as exc:
                    self.status.emit(str(exc))
            if trace.segmented:
                self.caption = tr("区间  ") + trace.exact(trace.begin) + " ～ " + trace.exact(trace.end)
                self.update_state()
                self.status.emit(
                    tr("已按区间读取 {0} 根信号    ·    {1}", len(trace.signals), self.caption)
                )
            if focus:
                name, when = focus
                if not self.canvas.reveal(name, when):
                    self.status.emit(tr("此侧缺少信号 ") + name)
            if failure_fs is not None:
                self.focus_failure(failure_fs)
            if trace.note:
                self.caption = tr("部分波形")
                self.update_state()
                self.status.emit(trace.note)
            elif trace.vcd_end is not None and trace.end > trace.vcd_end and failure_fs is None:
                self.status.emit(
                    tr(
                        "VCD 末次时间戳 {0}，已按 XSim 报告显示至 {1}。",
                        trace.exact(trace.vcd_end),
                        trace.exact(trace.end),
                    )
                )
            self.ready.emit()

        def failed(exc):
            if self.serial != request_id:
                return
            self.job = None
            self.status.emit(str(exc))
            QMessageBox.warning(self, tr("波形加载失败"), str(exc))

        try:
            segment = segment or path.stat().st_size > 256 * 1024 * 1024
        except OSError as exc:
            failed(exc)
            return
        if segment:
            from .segments import SegmentDialog

            self.job = None
            prev = self.canvas.trace
            wanted, region = [], None
            if prev and prev.file == path.resolve():
                wanted = [s.path for s in self.canvas.signals]
                if self.canvas.b is not None:
                    region = tuple(prev.exact(t) for t in sorted((self.canvas.a, self.canvas.b)))
                elif prev.segmented:
                    region = (prev.exact(prev.begin), prev.exact(prev.end))
            if focus and focus[0] not in wanted:
                wanted.append(focus[0])
            dlg = SegmentDialog(self, path, preferred=wanted, region=region)
            if dlg.exec_() and dlg.trace:
                done(dlg.trace)
            else:
                self.status.emit(tr("已取消波形读取。"))
            dlg.deleteLater()
        else:
            self.job = Job(
                self, lambda emit, cancel: load_vcd(path, cancel=cancel.is_set), done, failed
            ).start()

    def open_external(self):
        if self.canvas.trace:
            self.external.emit(self.canvas.trace.file)
        else:
            p, _ = QFileDialog.getOpenFileName(
                self, tr("选择外部波形"), str(self.directory), tr("波形 (*.vcd *.fst *.ghw)")
            )
            if p:
                self.external.emit(Path(p))

    def compare_file(self, ref=None):
        t = self.canvas.trace
        if not t or not self.canvas.signals:
            self.status.emit(tr("请先打开一份 VCD 并添加要比对的信号。"))
            return
        if not ref:
            path, _ = QFileDialog.getOpenFileName(
                self, tr("选择参考波形"), str(self.directory), "VCD (*.vcd)"
            )
            if not path:
                return
            ref = Path(path)
        selected = [s.path for s in self.canvas.signals]

        def worker(emit, cancel):
            if t.segmented or Path(ref).stat().st_size > 256 * 1024 * 1024:
                from ..segments import catalog, read_segment

                cat = catalog(ref, cancel.is_set)
                available = {v.path for v in cat.variables}
                keep = [name for name in selected if name in available]
                if not keep:
                    raise ValueError(tr("参考文件没有任何同名信号。"))
                # Round outwards to avoid losing the endpoint of a finer-timescale window.
                lo = t.begin * t.ticks_fs // cat.step
                hi = (t.end * t.ticks_fs + cat.step - 1) // cat.step
                b = read_segment(cat, keep, lo, hi, cancel=cancel.is_set)
            else:
                b = load_vcd(ref, cancel=cancel.is_set)
            return b.end * b.ticks_fs, compare(t, b, selected, cancel.is_set)

        def done(data):
            if self.canvas.trace is not t:
                return
            dur, rows = data
            dlg = QDialog(self)
            lay = setup_dialog(dlg, tr("波形比对"), 900, 490)
            bad = sum(bool(d.detail) for d in rows)
            checks = sum(d.checked for d in rows)
            lay.addWidget(
                label(
                    tr(
                        "比对 {0} 根信号  ·  {1:,} 个采样点  ·  {2} 根有差异或缺少数据",
                        len(rows),
                        checks,
                        bad,
                    ),
                    GOLD if bad else MINT,
                    15,
                    QFont.DemiBold,
                )
            )
            note = label(
                tr(
                    "参考文件  {0}\n按完整层次名匹配，在共同时间范围的变化时刻比较。双击差异定位 A 游标。",
                    ref,
                ),
                MUTED,
            )
            note.setWordWrap(True)
            lay.addWidget(note)
            if t.segmented:
                lay.addWidget(
                    label(
                        tr(
                            "仅对比所选区间  {0} ～ {1}",
                            t.exact(t.begin),
                            format_fs(min(dur, t.end * t.ticks_fs)),
                        ),
                        GOLD,
                    )
                )
            elif dur != t.end * t.ticks_fs:
                lay.addWidget(label(tr("两份波形时长不同，超出共同范围的部分没有参与比对。"), GOLD))
            table = Table(
                [tr("层次名"), tr("采样点"), tr("差异点"), tr("首次差异"), tr("说明")], [300, 80, 74, 120]
            )
            for d in rows:
                when = "—" if d.first_fs is None else format_fs(d.first_fs, t.unit())
                table.add(
                    (d.name, d.checked, d.differences, when, d.detail or tr("一致")),
                    d,
                    GOLD if d.detail else MINT,
                )

            def goto(n, _):
                diff = table.data_at(n)
                if diff.first_fs is not None:
                    self.canvas.active = selected.index(diff.name)
                    self.canvas.show_time(diff.first_fs // t.ticks_fs)
                    dlg.accept()

            table.cellDoubleClicked.connect(goto)
            lay.addWidget(table, 1)
            lay.addWidget(button(tr("关闭"), dlg.accept))
            dlg.exec_()

        self.status.emit(tr("正在比对所选信号…"))
        Job(self, worker, done).start()
