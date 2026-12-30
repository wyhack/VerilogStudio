"""Read-only, sortable model for results which are too large for per-cell widgets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QKeySequence
from PyQt5.QtWidgets import QAbstractItemView, QApplication, QTableView

from ..i18n import tr


@dataclass(slots=True)
class Entry:
    values: tuple
    item: object = None
    tone: str = ""
    search: str = ""


class Matrix(QAbstractTableModel):
    def __init__(self, parent, header):
        super().__init__(parent)
        self.header = header
        self.items = []
        self.rows = []
        self.by = -1
        self.reverse = False

    def rowCount(self, index=QModelIndex()):
        return 0 if index.isValid() else len(self.rows)

    def columnCount(self, index=QModelIndex()):
        return 0 if index.isValid() else len(self.header)

    def headerData(self, i, orientation, role):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= i < len(self.header):
            return self.header[i]

    def data(self, idx, role=Qt.DisplayRole):
        if not idx.isValid() or not 0 <= idx.row() < len(self.rows):
            return
        rec = self.rows[idx.row()]
        c = idx.column()
        value = rec.values[c]
        if role == Qt.DisplayRole:
            return str(value) if value is not None else "—"
        if role == Qt.ToolTipRole and value is not None:
            return "<qt>" + escape(str(value)[:2000]) + "</qt>"
        if role == Qt.ForegroundRole and not c and rec.tone:
            return QColor(rec.tone)
        if role == Qt.TextAlignmentRole and (
            isinstance(value, (float, int)) or re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", str(value))
        ):
            return int(Qt.AlignCenter)
        if role == Qt.UserRole:
            return rec.item

    def key(self, r):
        val = r.values[self.by]
        if val is None or val == "—":
            return (2, "")
        if isinstance(val, (float, int)):
            return (0, val)
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", str(val)):
            return (0, float(str(val).rstrip("%")))
        return (1, str(val).casefold())

    def sort(self, col, direction=Qt.AscendingOrder):
        self.by, self.reverse = col, direction == Qt.DescendingOrder
        self.beginResetModel()
        if col >= 0:
            self.rows.sort(key=self.key, reverse=self.reverse)
        self.endResetModel()

    def reset(self, query="", predicate=None):
        terms = query.casefold().split()
        self.beginResetModel()
        self.rows = [
            r
            for r in self.items
            if (not predicate or predicate(r)) and (not terms or all(word in r.search for word in terms))
        ]
        if self.by >= 0:
            self.rows.sort(key=self.key, reverse=self.reverse)
        self.endResetModel()


class Grid(QTableView):
    pick = pyqtSignal(object)

    def __init__(self, headers, widths=()):
        super().__init__()
        self.model_data = Matrix(self, headers)
        self.setModel(self.model_data)
        self.setShowGrid(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setWordWrap(False)
        self.setTextElideMode(Qt.ElideMiddle)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(29)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setSortIndicator(-1, Qt.AscendingOrder)
        self.setSortingEnabled(True)
        self.selectionModel().currentChanged.connect(self._picked)
        self.model_data.modelReset.connect(self._reset)
        for i, w in enumerate(widths):
            self.setColumnWidth(i, w)
        self.setToolTip(tr("点击表头排序。Ctrl+C 复制所选行。"))

    def _picked(self, idx, *_):
        self.pick.emit(idx.data(Qt.UserRole) if idx.isValid() else None)

    def _reset(self):
        if self.count():
            self.setCurrentIndex(self.model_data.index(0, 0))
        else:
            self.pick.emit(None)

    def count(self):
        return len(self.model_data.rows)

    def selected(self):
        return self.currentIndex().data(Qt.UserRole)

    def fill(self, entries):
        data = []
        for entry in entries:
            if len(entry.values) != len(self.model_data.header):
                raise ValueError(tr("表格数据与表头不一致。"))
            entry.search = (entry.search + " " + " ".join(str(s) for s in entry.values)).casefold()
            data.append(entry)
        self.model_data.items = data
        self.model_data.reset()

    def filter(self, query="", predicate=None):
        self.model_data.reset(query, predicate)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy) and self.currentIndex().isValid():
            row = self.model_data.rows[self.currentIndex().row()]
            QApplication.clipboard().setText("\t".join(str(s) if s is not None else "" for s in row.values))
            return
        super().keyPressEvent(event)
