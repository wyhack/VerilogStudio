"""User annotations are saved only as part of the local or exported waveform view."""

from __future__ import annotations

from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import QCheckBox, QDialog, QLineEdit

from ..i18n import tr
from ..marks import LIMIT, TAGS, Mark
from ..vcd import format_fs
from .common import Table, buttons, setup_dialog
from .theme import (
    BG,
    CYAN,
    GOLD,
    MINT,
    MUTED,
    RED,
    VIOLET,
    Combo,
    button,
    font,
    label,
    row,
)

TINT = dict(zip(TAGS, [GOLD, RED, MINT, VIOLET]))
HEIGHT = 24


def summary(mark):
    return (
        mark.tag
        + "  ·  "
        + mark.label
        + "\nA  "
        + format_fs(mark.a)
        + (
            "    B  " + format_fs(mark.b) + "    Δ  " + format_fs(abs(mark.a - mark.b))
            if mark.b is not None
            else ""
        )
        + ("\n" + mark.signal if mark.signal else "")
    )


class MarkEdit(QDialog):
    def __init__(self, parent, canvas, original=None):
        super().__init__(parent)
        self.mark = original
        self.trace = t = canvas.trace
        self.path = (
            original.signal if original else (canvas.signals[canvas.active].path if canvas.signals else "")
        )
        self.fixed = original and not original.available(t)
        a, b = original.times(t) if original and not self.fixed else (canvas.a, canvas.b)
        box = setup_dialog(self, tr("修改波形书签") if original else tr("添加波形书签"), 572, 292)
        head = row(spacing=10)
        self.kind = Combo()
        self.kind.addItems(TAGS)
        self.kind.setMinimumWidth(100)
        self.text = QLineEdit()
        self.text.setMaxLength(160)
        self.text.setPlaceholderText(tr("记录现象或下一步要核对的内容"))
        if original:
            self.kind.setCurrentText(original.tag)
            self.text.setText(original.label)
        head.addWidget(self.kind)
        head.addWidget(self.text, 1)
        box.addLayout(head)
        times = row(spacing=9)
        self.first = QLineEdit(format_fs(original.a) if self.fixed else t.exact(a))
        self.last = QLineEdit(
            (format_fs(original.b) if original.b is not None else "")
            if self.fixed
            else t.exact(b if b is not None else a)
        )
        self.interval = QCheckBox("B")
        self.interval.setChecked(original.b is not None if original else b is not None)
        self.last.setEnabled(self.interval.isChecked() and not self.fixed)
        self.interval.toggled.connect(self.last.setEnabled)
        self.first.setEnabled(not self.fixed)
        self.interval.setEnabled(not self.fixed)
        times.addWidget(label("A", GOLD))
        times.addWidget(self.first, 1)
        times.addWidget(self.interval)
        times.addWidget(self.last, 1)
        box.addLayout(times)
        self.link = QCheckBox(tr("跳转时选中信号"))
        self.link.setEnabled(bool(self.path))
        self.link.setChecked(bool(self.path))
        box.addWidget(self.link)
        path = label("", CYAN, 13, mono=True)
        path.setTextFormat(Qt.PlainText)
        path.setText(path.fontMetrics().elidedText(self.path, Qt.ElideMiddle, 515))
        path.setToolTip(self.path)
        box.addWidget(path)
        self.hint = label(
            tr("此书签未落在当前时间范围或精度内，时间不可编辑。")
            if self.fixed
            else tr("时间可带单位。取消 B 将只标记 A 点。备注会随波形配置保存在本机或导出文件中。"),
            MUTED,
            12,
        )
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        box.addStretch()
        box.addLayout(buttons(self, tr("保存书签")))
        self.text.setFocus()

    def accept(self):
        try:
            t = self.trace
            if self.fixed:
                a, b = self.mark.a, self.mark.b
            else:
                a = t.parse_time(self.first.text()) * t.ticks_fs
                b = t.parse_time(self.last.text()) * t.ticks_fs if self.interval.isChecked() else None
            self.mark = Mark(
                self.text.text().strip(),
                a,
                b,
                self.path if self.link.isChecked() else "",
                self.kind.currentText(),
            ).check()
        except ValueError as exc:
            self.hint.setStyleSheet("color:" + RED)
            self.hint.setText(str(exc))
            return
        super().accept()


class MarksDialog(QDialog):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.target = None
        self.canvas = canvas
        self.trace = canvas.trace
        self.marks = list(canvas.marks)
        self.names = {s.path for s in self.trace.signals}
        box = setup_dialog(self, tr("波形书签"), 925, 486)
        bar = row(spacing=9)
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("按备注、信号或类型筛选"))
        bar.addWidget(self.query, 1)
        bar.addWidget(button(tr("新增"), self.add, image="add"))
        self.modify = button(tr("编辑"), self.edit)
        self.remove = button(tr("删除"), self.delete)
        bar.addWidget(self.modify)
        bar.addWidget(self.remove)
        box.addLayout(bar)
        self.table = Table(
            [tr("类型"), tr("A 点"), tr("B 点"), tr("备注"), tr("信号")], [93, 118, 118, 283, 214]
        )
        box.addWidget(self.table, 1)
        self.hint = label("", MUTED, 12)
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        foot = row(spacing=9)
        foot.addWidget(label(tr("双击可恢复游标位置。未加载的时间段保留书签原值。"), MUTED, 12))
        foot.addStretch()
        foot.addWidget(button(tr("取消"), self.reject))
        foot.addWidget(button(tr("保存"), self.accept))
        self.jump = button(tr("保存并定位"), self.locate, "primary", "cursor")
        foot.addWidget(self.jump)
        box.addLayout(foot)
        self.table.cellDoubleClicked.connect(lambda *_: self.locate())
        self.table.itemSelectionChanged.connect(self.state)
        self.query.textChanged.connect(lambda *_: self.refresh())
        self.refresh()

    def refresh(self, focus=None):
        self.marks.sort(key=lambda m: m.start)
        self.table.setRowCount(0)
        q = self.query.text().strip().casefold()
        sel = 0
        for idx, m in enumerate(self.marks):
            if q and q not in summary(m).casefold():
                continue
            i = self.table.add(
                [m.tag, format_fs(m.a), format_fs(m.b) if m.b is not None else "—", m.label, m.signal or "—"],
                idx,
                TINT[m.tag] if m.available(self.trace) else MUTED,
                "marker",
            )
            if m is focus:
                sel = i
        if self.table.rowCount():
            self.table.selectRow(sel)
        self.state()

    def current(self):
        idx = self.table.data_at()
        return None if idx is None or idx >= len(self.marks) else self.marks[idx]

    def state(self):
        m = self.current()
        self.modify.setEnabled(bool(m))
        self.remove.setEnabled(bool(m))
        self.jump.setEnabled(bool(m and m.available(self.trace)))
        hint = tr("显示 {0} / {1} 个书签", self.table.rowCount(), len(self.marks))
        if m:
            if not m.available(self.trace):
                hint += tr("    ·    时间在范围外或精度不匹配，请打开相应区间。")
            elif m.signal and m.signal not in self.names:
                hint += tr("    ·    此信号未载入，仍可定位游标。")
            elif m.b is not None:
                hint += tr("    ·    时间差 ") + format_fs(abs(m.a - m.b))
        self.hint.setText(hint)

    def add(self):
        self._modify(None)

    def edit(self):
        if self.current():
            self._modify(self.table.data_at())

    def _modify(self, idx):
        if idx is None and len(self.marks) >= LIMIT:
            self.hint.setText(tr("书签已达 {0} 条。请移除不需要的书签。", LIMIT))
            return
        if self.trace is not self.canvas.trace:
            self.reject()
            return
        d = MarkEdit(self, self.canvas, self.marks[idx] if idx is not None else None)
        if d.exec_():
            if idx is None:
                self.marks.append(d.mark)
            else:
                self.marks[idx] = d.mark
            self.query.clear()
            self.refresh(d.mark)
        d.deleteLater()

    def delete(self):
        if self.current():
            del self.marks[self.table.data_at()]
            self.refresh()

    def locate(self):
        m = self.current()
        if m and m.available(self.trace):
            self.target = m
            self.accept()


class MarkerRows:
    def init_marks(self):
        self.marks = []
        self.mark_hits = []
        self.header = 27

    def restore_marks(self, marks):
        self.marks = list(marks)
        self.mark_hits = []
        self.header = 27 + (HEIGHT if any(m.available(self.trace) for m in marks) else 0)

    def add_mark(self):
        if not self.trace:
            self.notify.emit(tr("请先打开波形。"))
            return
        if len(self.marks) >= LIMIT:
            self.notify.emit(tr("书签数量已达到 {0} 条。请先整理波形书签。", LIMIT))
            return
        t = self.trace
        d = MarkEdit(self, self)
        if d.exec_() and self.trace is t:
            self.restore_marks(sorted(self.marks + [d.mark], key=lambda m: m.start))
            self.adjust_bars()
            self.moved.emit()
            self.notify.emit(tr("已添加书签    ") + d.mark.label)
        d.deleteLater()

    def manage_marks(self):
        if not self.trace:
            self.notify.emit(tr("请先打开波形。"))
            return
        t = self.trace
        dlg = MarksDialog(self)
        if dlg.exec_() and self.trace is t:
            self.restore_marks(dlg.marks)
            self.adjust_bars()
            self.moved.emit()
            if dlg.target:
                self.goto_mark(dlg.target)
        dlg.deleteLater()

    def goto_mark(self, m):
        if not self.trace or not m.available(self.trace):
            return
        t = self.trace
        a, b = m.times(t)
        found = not m.signal or self.reveal(m.signal, m.a)
        if b is not None and b != a:
            delta = abs(a - b)
            pad = max(1, delta // 10)
            self.span = min(t.duration, delta + 2 * pad)
            self.left = max(t.begin, min(t.end - self.span, min(a, b) - pad))
        self.b = b
        self.show_time(a)
        self.notify.emit(m.label + ("" if found else tr("    ·    信号未加载，仅定位游标")))
        self.setFocus()

    def next_mark(self, forward=True):
        t = self.trace
        ordered = [m for m in self.marks if m.available(t)] if t else []
        ordered.sort(key=lambda m: m.a)
        if not ordered:
            self.notify.emit(tr("当前载入范围内没有可定位的波形书签。"))
            return
        if not forward:
            ordered.reverse()
        key = self.a * t.ticks_fs
        dest = next((m for m in ordered if (m.a > key if forward else m.a < key)), ordered[0])
        self.goto_mark(dest)

    def mark_hit(self, event):
        if not self.marks or event.y() >= self.header:
            return None
        for rect, m in reversed(self.mark_hits):
            if rect.contains(event.pos()):
                return m
        return None

    def paint_marks(self, p, sx, w, h):
        self.mark_hits = []
        if self.header <= 27:
            return
        t = self.trace
        p.save()
        p.setFont(font(12, QFont.DemiBold))
        p.setPen(QColor(MUTED))
        p.drawText(14, 27, sx - 20, HEIGHT, Qt.AlignVCenter, tr("时间书签   {0}", len(self.marks)))
        p.setClipRect(sx, 27, max(1, w - sx), h - 27, Qt.IntersectClip)
        p.fillRect(sx, 27, w - sx, HEIGHT, QColor(BG))
        occupied = sx - 4
        for m in self.marks:
            if not m.available(t):
                continue
            start, end = m.start // t.ticks_fs, m.end // t.ticks_fs
            if start > self.left + self.span or end < self.left:
                continue
            x = round(self.px(max(self.left, start)))
            right = round(self.px(min(self.left + self.span, end)))
            color = QColor(TINT[m.tag])
            p.fillRect(x, 27, max(2, right - x), 3, color)
            guide = QColor(color)
            guide.setAlpha(72)
            for tick in {start, end}:
                if self.left <= tick <= self.left + self.span:
                    p.fillRect(round(self.px(tick)), 30, 1, h, guide)
            if x < occupied:
                continue
            width = min(w - x - 2, 168, max(47, p.fontMetrics().horizontalAdvance(m.label) + 16))
            if width <= 10:
                continue
            hit = QRect(x, 27, width, HEIGHT - 1)
            guide.setAlpha(46)
            p.fillRect(hit, guide)
            p.setPen(color)
            p.drawText(
                hit.adjusted(6, 2, -4, 1),
                Qt.AlignVCenter,
                p.fontMetrics().elidedText(m.label, Qt.ElideRight, width - 12),
            )
            self.mark_hits.append((hit, m))
            occupied = x + width + 5
        p.restore()
