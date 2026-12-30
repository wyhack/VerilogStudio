"""Read-only, numbered code preview for source ranges."""

from __future__ import annotations

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QColor, QPainter, QTextCursor
from PyQt5.QtWidgets import QPlainTextEdit, QWidget

from .editor import Highlighter
from .theme import BG, LINE, MINT, MUTED, TEXT, font


class LineNumbers(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.ed = editor
        self.setCursor(Qt.PointingHandCursor)

    def mousePressEvent(self, ev):
        block = self.ed.cursorForPosition(QPoint(0, ev.y())).block()
        cur = QTextCursor(block)
        cur.select(QTextCursor.LineUnderCursor)
        self.ed.setTextCursor(cur)
        self.ed.setFocus()

    def paintEvent(self, event):
        ed = self.ed
        p = QPainter(self)
        p.fillRect(event.rect(), QColor(BG))
        p.fillRect(self.width() - 1, 0, 1, self.height(), QColor(LINE))
        p.setFont(font(12, mono=True))
        cur = ed.textCursor()
        start = cur.selectionStart()
        last = max(start, cur.selectionEnd() - 1)
        block = ed.firstVisibleBlock()
        lo, hi = ed.range_hint
        while block.isValid():
            y = int(ed.blockBoundingGeometry(block).translated(ed.contentOffset()).top())
            if y > event.rect().bottom():
                break
            height = int(ed.blockBoundingRect(block).height())
            if block.isVisible() and y + height >= event.rect().top():
                n = block.blockNumber() + ed.first_line
                if block.position() <= last and block.position() + block.length() > start:
                    p.fillRect(0, y, self.width() - 1, height, QColor("#203344"))
                    p.setPen(QColor(TEXT))
                else:
                    p.setPen(QColor(MUTED))
                if lo <= n <= hi:
                    p.fillRect(1, y, 2, height, QColor(MINT))
                p.drawText(4, y, self.width() - 12, height, Qt.AlignRight | Qt.AlignVCenter, str(n))
            block = block.next()


class SourceExcerpt(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(font(14, mono=True))
        self.setLineWrapMode(self.NoWrap)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 4)
        self.first_line = 1
        self.range_hint = (0, 0)
        self.side = LineNumbers(self)
        self.highlighter = None
        self.blockCountChanged.connect(self.refresh_margins)
        self.updateRequest.connect(lambda *_: self.side.update())
        self.selectionChanged.connect(self.side.update)
        self.cursorPositionChanged.connect(self.side.update)
        self.refresh_margins()

    def mark(self, first, last):
        self.range_hint = (first, last)
        self.side.update()

    def refresh_margins(self, *_):
        width = 18 + max(
            2, len(str(self.first_line + self.blockCount() - 1))
        ) * self.fontMetrics().horizontalAdvance("9")
        r = self.contentsRect()
        self.setViewportMargins(width, 0, 0, 0)
        self.side.setGeometry(r.left(), r.top(), width, r.height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if hasattr(self, "side"):
            self.refresh_margins()

    def load(self, source, suffix, start=1):
        if self.highlighter:
            self.highlighter.setDocument(None)
            self.highlighter.deleteLater()
            self.highlighter = None
        self.first_line = start
        self.setPlainText(source)
        self.refresh_margins()
        if len(source) <= 300000 and self.blockCount() <= 12000:
            self.highlighter = Highlighter(self.document(), suffix)

    def focus_line(self, n):
        position = self.document().findBlockByNumber(n - self.first_line)
        if position.isValid():
            self.setTextCursor(QTextCursor(position))
            self.centerCursor()
