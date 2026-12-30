"""Choose a bounded set of VCD signals and a physical time interval."""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QProgressBar,
    QTableView,
)

from ..i18n import tr
from ..segments import catalog, read_segment
from ..storage import json_data
from ..vcd import format_fs
from .common import Job, setup_dialog
from .dialogs import field
from .theme import CYAN, GOLD, MUTED, TEXT, button, label, row


class Variables(QAbstractTableModel):
    changed = pyqtSignal()
    error = pyqtSignal(str)
    headers = (tr("选取"), tr("类型"), tr("位宽"), tr("层次信号"))

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.chosen = {}
        self.items = []
        self.keys = []

    def assign(self, items, preferred):
        self.items = items
        self.keys = [(v.path + " " + v.kind + " " + v.span).casefold() for v in items]
        common = {v.path for v in items}
        self.chosen = dict.fromkeys([s for s in preferred if s in common][:12000])
        if not self.chosen:
            top = min(v.path.count(".") for v in items)
            names = [v.path for v in items if v.path.count(".") == top]
            self.chosen = dict.fromkeys(names[:16])
        self.refine()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, n, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.headers[n]

    def data(self, idx, role):
        if not idx.isValid() or not 0 <= idx.row() < len(self.rows):
            return
        v = self.rows[idx.row()]
        col = idx.column()
        if col == 0 and role == Qt.CheckStateRole:
            return Qt.Checked if v.path in self.chosen else Qt.Unchecked
        if role == Qt.DisplayRole:
            return ("", v.kind, v.width, v.path + (" " + v.span if v.span else ""))[col]
        if role == Qt.TextAlignmentRole and col < 3:
            return int(Qt.AlignCenter)
        if role == Qt.ToolTipRole:
            from html import escape

            return "<qt>" + escape(v.path) + "</qt>"

    def flags(self, idx):
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        return flags | Qt.ItemIsUserCheckable if idx.column() == 0 else flags

    def setData(self, idx, val, role):
        if role != Qt.CheckStateRole or not idx.isValid() or idx.column() != 0:
            return False
        k = self.rows[idx.row()].path
        if val == Qt.Checked:
            if k not in self.chosen and len(self.chosen) >= 12000:
                self.error.emit(tr("最多选择 12,000 根信号。"))
                return False
            self.chosen[k] = None
        else:
            self.chosen.pop(k, None)
        self.dataChanged.emit(idx, idx, [Qt.CheckStateRole])
        self.changed.emit()
        return True

    def refine(self, q="", only=False):
        terms = q.casefold().split()
        self.beginResetModel()
        self.rows = [
            v
            for key, v in zip(self.keys, self.items)
            if (not only or v.path in self.chosen) and (not terms or all(t in key for t in terms))
        ]
        self.endResetModel()
        self.changed.emit()


class SegmentDialog(QDialog):
    def __init__(self, parent, path, *, preferred=(), region=None):
        super().__init__(parent)
        self.path = Path(path)
        self.cat = self.job = self.trace = None
        self.preferred = preferred
        area = setup_dialog(self, tr("按信号与时段打开波形"), 943, 685)
        top = row(spacing=12)
        top.addWidget(label(tr("按需读取 VCD"), TEXT, 16, QFont.DemiBold))
        self.source = label(self.path.name, CYAN, 13)
        self.source.setWordWrap(True)
        self.source.setToolTip(str(path))
        top.addWidget(self.source, 1)
        area.addLayout(top)
        self.summary = label(tr("正在读取信号声明…"), MUTED)
        area.addWidget(self.summary)
        line = row(spacing=8)
        self.first = field(region[0] if region else "0 ns", "0 ns")
        self.end = field(region[1] if region else "", tr("留空读至文件末尾"))
        for caption, w in ((tr("起点"), self.first), (tr("终点"), self.end)):
            line.addWidget(label(caption))
            line.addWidget(w, 1)
        line.addWidget(label(tr("边界包含在内，省略单位按 ns 处理"), MUTED, 12))
        area.addLayout(line)
        line = row(spacing=7)
        self.query = field(hint=tr("按层次、名称或类型过滤，多个关键词用空格隔开"))
        self.only = QCheckBox(tr("只看已选"))
        self.quick = button(tr("勾选匹配项"), self.matched)
        self.clear_btn = button(tr("全部清除"), self.empty)
        self.from_view = button(tr("导入波形配置…"), self.load_view, image="open")
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self.refresh)
        self.query.textChanged.connect(lambda *_: self.delay.start(130))
        self.only.toggled.connect(self.refresh)
        line.addWidget(self.query, 1)
        for w in (self.only, self.quick, self.clear_btn, self.from_view):
            line.addWidget(w)
        area.addLayout(line)
        self.grid = QTableView()
        self.model = Variables(self.grid)
        self.grid.setModel(self.model)
        self.grid.setAlternatingRowColors(True)
        self.grid.setShowGrid(False)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(28)
        self.grid.setWordWrap(False)
        self.grid.setTextElideMode(Qt.ElideMiddle)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.grid.setSelectionMode(QAbstractItemView.SingleSelection)
        self.grid.horizontalHeader().setStretchLastSection(True)
        for i, w in enumerate([64, 110, 100]):
            self.grid.setColumnWidth(i, w)
        self.grid.clicked.connect(self.clicked)
        area.addWidget(self.grid, 1)
        self.counter = label("", MUTED)
        area.addWidget(self.counter)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setMaximumHeight(16)
        self.bar.hide()
        area.addWidget(self.bar)
        tip = label(
            tr(
                "顺序扫描至终点，仅保留所选信号和区间开始前的最后值。最多 300 万次变化或 96 MiB 采样文本。握手检查不能回溯未载入的前一拍。"
            ),
            MUTED,
            12,
        )
        tip.setWordWrap(True)
        area.addWidget(tip)
        end = row(spacing=10)
        self.note = label("", GOLD, 12)
        self.note.setWordWrap(True)
        end.addWidget(self.note, 1)
        self.close_btn = button(tr("取消"), self.reject)
        self.run = button(tr("载入所选波形"), self.read, "primary", "wave")
        end.addWidget(self.close_btn)
        end.addWidget(self.run)
        area.addLayout(end)
        self.model.changed.connect(self.count)
        self.model.error.connect(self.note.setText)
        path = self.path
        self.job = Job(self, lambda e, s: catalog(path, s.is_set), self.loaded, self.fail).start()
        self.ready()

    def loaded(self, cat):
        self.job = None
        self.cat = cat
        end = (
            tr("文件尾部标记  {0}", format_fs(cat.tail * cat.step))
            if cat.tail is not None
            else tr("末尾时间未知")
        )
        self.summary.setText(
            tr(
                "{0:,.2f} MiB    ·    {1:,} 根信号    ·    时间步长 {2}    ·    {3}",
                cat.size / 1024**2,
                len(cat.variables),
                format_fs(cat.step),
                end,
            )
        )
        self.model.assign(cat.variables, self.preferred)
        self.ready()

    def fail(self, exc):
        self.job = None
        self.note.setText(str(exc) or tr("已停止。"))
        if self.cat is None:
            self.summary.setText(tr("未能读取文件头。"))
        self.ready()

    def ready(self):
        active = self.job is None and self.cat is not None
        self.bar.setVisible(bool(self.job and self.cat))
        for w in (
            self.first,
            self.end,
            self.grid,
            self.query,
            self.only,
            self.quick,
            self.from_view,
            self.clear_btn,
        ):
            w.setEnabled(active)
        self.count()

    def count(self):
        self.run.setEnabled(not self.job and bool(self.cat and self.model.chosen))
        self.counter.setText(
            tr(
                "匹配 {0:,}    ·    已选 {1:,}    ·    单击名称切换选择",
                len(self.model.rows),
                len(self.model.chosen),
            )
        )

    def refresh(self, *_):
        self.delay.stop()
        self.model.refine(self.query.text(), self.only.isChecked())

    def matched(self):
        self.refresh()
        new = {v.path: None for v in self.model.rows}
        if len(set(new) | self.model.chosen.keys()) > 12000:
            self.note.setText(tr("结果超过 12,000 根信号。请缩小筛选范围。"))
            return
        self.model.chosen.update(new)
        self.refresh()

    def empty(self):
        self.model.chosen.clear()
        self.refresh()

    def clicked(self, idx):
        if idx.column() > 0:
            row = self.model.index(idx.row(), 0)
            val = Qt.Unchecked if row.data(Qt.CheckStateRole) == Qt.Checked else Qt.Checked
            self.model.setData(row, val, Qt.CheckStateRole)
        if self.only.isChecked():
            self.refresh()

    def load_view(self):
        p, _ = QFileDialog.getOpenFileName(
            self, tr("载入配置中的信号名"), str(self.path.parent), tr("波形配置 (*.json)")
        )
        if not p:
            return
        try:
            if Path(p).stat().st_size > 8 * 1024 * 1024:
                raise ValueError(tr("配置文件过大。"))
            data = json_data(Path(p))
            if data.get("format") != "VerilogStudio.wave.1" or not isinstance(data.get("signals"), list):
                raise ValueError(tr("请选择有效的波形配置。"))
            names = {
                x[0]: None for x in data["signals"] if isinstance(x, list) and x and isinstance(x[0], str)
            }
            have = {v.path for v in self.cat.variables}
            keep = {name: None for name in names if name in have}
            if not 1 <= len(keep) <= 12000:
                raise ValueError(tr("配置没有匹配信号或选择数量超过上限。"))
            self.model.chosen = keep
            self.refresh()
            self.note.setText(tr("已选 {0} 根，跳过 {1} 根未匹配信号。", len(keep), len(names) - len(keep)))
        except (ValueError, OSError) as exc:
            self.note.setText(str(exc))

    def read(self):
        if self.job or not self.cat:
            return
        cat = self.cat
        try:
            first = cat.parse(self.first.text() or "0")
            last = cat.parse(self.end.text()) if self.end.text().strip() else None
            selected = list(self.model.chosen)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        self.note.setText(tr("正在顺序扫描，进度按整个文件的字节数计算…"))
        self.bar.setValue(0)

        def work(emit, s):
            return read_segment(cat, selected, first, last, cancel=s.is_set, progress=emit)

        def loaded(trace):
            self.job = None
            self.trace = trace
            self.accept()

        self.job = Job(self, work, loaded, self.fail, self.bar.setValue).start()
        self.ready()

    def reject(self):
        if self.job:
            self.job.cancel()
        super().reject()
