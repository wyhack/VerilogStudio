"""UI helpers. Worker callbacks are always delivered on the main thread."""

from __future__ import annotations

import threading

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
)

from ..i18n import tr
from .theme import DIM, button, column, icon, row


class Job(QObject):
    """A small daemon task. No widget is read or touched from the worker."""

    complete = pyqtSignal(object, object)
    stream = pyqtSignal(object)
    active = set()

    def __init__(self, owner, work, done, failed=None, update=None):
        super().__init__()
        self.owner = owner
        self.done = done
        self.failed = failed or (lambda exc: QMessageBox.warning(owner, tr("操作失败"), str(exc)))
        self.update = update
        self.work = work
        self.stopping = threading.Event()
        self.stream.connect(self._update, Qt.QueuedConnection)
        self.complete.connect(self._finish, Qt.QueuedConnection)
        self.active.add(self)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        try:
            value = self.work(self.stream.emit, self.stopping)
        except Exception as exc:
            self.complete.emit(None, exc)
        else:
            self.complete.emit(value, None)

    @pyqtSlot(object)
    def _update(self, value):
        if self.update and not sip.isdeleted(self.owner) and not self.stopping.is_set():
            self.update(value)

    @pyqtSlot(object, object)
    def _finish(self, value, error):
        self.active.discard(self)
        if not sip.isdeleted(self.owner):
            if error is None:
                self.done(value)
            else:
                self.failed(error)

    def cancel(self):
        self.stopping.set()


class Table(QTableWidget):
    def __init__(self, headers, widths=()):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(29)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.horizontalHeader().setStretchLastSection(True)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        for i, w in enumerate(widths):
            self.setColumnWidth(i, w)

    def add(self, values, payload=None, tone=None, glyph=None):
        n = self.rowCount()
        self.insertRow(n)
        for col, text in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            if col == 0:
                item.setData(Qt.UserRole, payload)
                if tone:
                    item.setForeground(QColor(tone))
                if glyph:
                    item.setIcon(icon(glyph, tone or DIM))
            self.setItem(n, col, item)
        return n

    def data_at(self, n=None):
        selected = self.currentRow() if n is None else n
        item = self.item(selected, 0) if selected >= 0 else None
        return item.data(Qt.UserRole) if item else None


class BranchTree(QTreeWidget):
    def drawBranches(self, painter, rect, index):
        if self.model().hasChildren(index):
            mark = icon("down" if self.isExpanded(index) else "forward", DIM, 12)
            mark.paint(painter, rect.right() - 13, rect.center().y() - 5, 12, 12)


def tree():
    widget = BranchTree()
    widget.setHeaderHidden(True)
    widget.setIndentation(16)
    widget.setUniformRowHeights(True)
    widget.setAnimated(False)
    widget.setExpandsOnDoubleClick(False)
    widget.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    widget.setTextElideMode(Qt.ElideMiddle)
    return widget


def buttons(dialog, caption=tr("确定"), fn=None):
    layout = row(spacing=8)
    layout.addStretch()
    layout.addWidget(button(tr("取消"), dialog.reject))
    ok = button(caption, fn or dialog.accept, "primary")
    ok.setDefault(True)
    layout.addWidget(ok)
    return layout


def setup_dialog(dialog, title, width=660, height=450):
    dialog.setWindowTitle(title + "  ·  Verilog Studio")
    dialog.resize(width, height)
    return column(dialog, (20, 17, 20, 17), 12)


def action(menu, title, func, key=None, glyph=None):
    act = QAction(title, menu)
    act.triggered.connect(lambda checked=False: func())
    if key:
        act.setShortcut(key)
        act.setShortcutVisibleInContextMenu(True)
    if glyph:
        act.setIcon(icon(glyph))
    menu.addAction(act)
    return act
