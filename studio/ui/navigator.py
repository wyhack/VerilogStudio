"""Keyboard-first project navigation, backed by a virtualized result list."""

from __future__ import annotations

from PyQt5.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
)
from PyQt5.QtGui import QColor, QFont, QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QLineEdit,
    QListView,
    QShortcut,
    QStyle,
    QStyledItemDelegate,
)

from ..i18n import tr
from ..navigation import KINDS, PREFIX, Entry, parse_query, rank
from .theme import (
    CYAN,
    DIM,
    MINT,
    MUTED,
    TEXT,
    VIOLET,
    button,
    column,
    file_icon,
    font,
    frame,
    icon,
    label,
    row,
    tool,
)


class ResultModel(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and 0 <= index.row() < len(self.rows):
            item = self.rows[index.row()]
            if role in (Qt.DisplayRole, Qt.AccessibleTextRole, Qt.ToolTipRole):
                return "   ".join(x for x in (item.name, item.detail, item.badge) if x)
            if role == Qt.UserRole:
                return item
        return None


class ResultDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(120, 42)

    def paint(self, p, opt, index):
        entry = index.data(Qt.UserRole)
        if entry is None:
            return
        p.save()
        try:
            rect = opt.rect.adjusted(5, 1, -5, -1)
            selected = bool(opt.state & QStyle.State_Selected)
            if selected or opt.state & QStyle.State_MouseOver:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#233f50" if selected else "#1d2a39"))
                p.drawRoundedRect(rect, 5, 5)
            if selected:
                p.fillRect(rect.x(), rect.y() + 7, 3, rect.height() - 14, QColor(MINT))
            mark = entry.glyph
            glyph = (
                file_icon(mark)
                if mark.startswith(".")
                else icon(mark, VIOLET if mark == "terminal" else CYAN, 17)
            )
            glyph.paint(p, QRect(rect.x() + 13, rect.center().y() - 9, 18, 18))
            flags = int(Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine)
            left = rect.x() + 41
            right = rect.right() - 14
            if entry.badge:
                p.setFont(font(12))
                width = min(145, p.fontMetrics().horizontalAdvance(entry.badge) + 4)
                p.setPen(QColor(MINT if selected else MUTED))
                p.drawText(
                    QRect(right - width, rect.y(), width, rect.height()),
                    int(Qt.AlignRight | Qt.AlignVCenter),
                    p.fontMetrics().elidedText(entry.badge, Qt.ElideRight, width),
                )
                right -= width + 14
            p.setFont(font(14, QFont.DemiBold if selected else QFont.Normal))
            p.setPen(QColor("#f5fafc" if selected else TEXT))
            width = right - left
            cap = int(width * 0.67) if entry.detail else width
            title = p.fontMetrics().elidedText(entry.name, Qt.ElideMiddle, max(0, cap))
            p.drawText(QRect(left, rect.y(), cap, rect.height()), flags, title)
            left += p.fontMetrics().horizontalAdvance(title) + 14
            detail = entry.detail
            if mark.startswith(".") and detail.endswith(entry.name):
                detail = detail[: -len(entry.name)].rstrip("/")
            if right - left > 20 and detail:
                p.setFont(font(12))
                p.setPen(QColor("#aac4d5" if selected else DIM))
                p.drawText(
                    QRect(left, rect.y(), right - left, rect.height()),
                    flags,
                    p.fontMetrics().elidedText(detail, Qt.ElideLeft, right - left),
                )
        finally:
            p.restore()


class QuickNavigator(QDialog):
    names = (tr("文件"), tr("模块"), tr("本页符号"), tr("命令"))
    hints = {
        "files": tr("输入文件名或路径，末尾可加 :行号:列号"),
        "modules": tr("按设计模块、实体或源文件查找"),
        "symbols": tr("在当前文件定位端口、参数、寄存器和实例"),
        "commands": tr("输入命令名称或快捷键"),
    }

    def __init__(self, win, mode="files"):
        super().__init__(win, Qt.Dialog | Qt.FramelessWindowHint)
        self.win = win
        self.project = win.project
        self.chosen = None
        self.split = False
        self.cache = {}
        self.mode = self.active = mode if mode in KINDS else "files"
        self.line, self.col = 0, 1
        self.setWindowTitle(tr("快速导航"))
        self.setObjectName("navigator")
        self.height_limit = min(502, win.height() - 112)
        self.setFixedSize(min(724, win.width() - 60), self.height_limit)
        self.setStyleSheet("""
            QDialog#navigator {background:#151e2a;border:1px solid #466178;}
            QFrame#navHead {background:#192532;border-bottom:1px solid #304050;}
            QFrame#navFoot {background:#121a24;border-top:1px solid #2b394a;}
            QPushButton#navMode {color:#abc0d2;padding:4px 12px;border-radius:4px;
                border:1px solid transparent;background:transparent;font-size:13px;}
            QPushButton#navMode:hover {color:#edf6ff;background:#253448;}
            QPushButton#navMode:checked {color:#69e3c3;background:#193c3d;border:1px solid #2f6363;}
            QLineEdit#navText {padding:5px 10px;color:#edf4fc;background:#101822;
                border:1px solid #456276;border-radius:5px;font-size:15px;}
            QLineEdit#navText:focus {border-color:#44c9ae;}
            QListView#navResults {background:transparent;border:none;outline:none;}
        """)
        body = column(self, (1, 1, 1, 1))
        header = frame("navHead", 50)
        bar = row(header, (13, 7, 11, 7), 4)
        self.modes = {}
        for kind, name in zip(KINDS, self.names):
            b = button(name, lambda k=kind: self.change(k), "navMode")
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedHeight(29)
            self.modes[kind] = b
            bar.addWidget(b)
        bar.addStretch()
        self.count = label("", MUTED, 12)
        bar.addWidget(self.count)
        bar.addSpacing(7)
        bar.addWidget(tool("close", tr("关闭  Esc"), self.reject, DIM, 16, 26))
        body.addWidget(header)
        edit = row(margins=(16, 13, 16, 8))
        self.query = QLineEdit()
        self.query.setObjectName("navText")
        self.query.setAccessibleName(tr("搜索文件、模块、符号或命令"))
        self.query.setMaxLength(260)
        self.query.setFixedHeight(39)
        self.query.setClearButtonEnabled(True)
        self.query.addAction(icon("search", MINT, 18), QLineEdit.LeadingPosition)
        edit.addWidget(self.query)
        body.addLayout(edit)
        self.results = QListView()
        self.results.setObjectName("navResults")
        self.results.setFocusPolicy(Qt.NoFocus)
        self.results.setUniformItemSizes(True)
        self.results.setMouseTracking(True)
        self.results.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.model = ResultModel(self.results)
        self.results.setModel(self.model)
        self.results.setItemDelegate(ResultDelegate(self.results))
        self.results.clicked.connect(self.choose)
        content = row(margins=(5, 0, 5, 6))
        content.addWidget(self.results)
        self.empty = label("", MUTED, 14)
        self.empty.setAlignment(Qt.AlignCenter)
        content.addWidget(self.empty, 1)
        body.addLayout(content, 1)
        foot = frame("navFoot", 38)
        bottom = row(foot, (16, 3, 16, 3), 10)
        self.help = label("", DIM, 12)
        bottom.addWidget(self.help, 1)
        bottom.addWidget(label(tr("↑↓ 选择     Enter 打开     Esc 取消"), MUTED, 12))
        body.addWidget(foot)
        self.query.installEventFilter(self)
        self.query.textChanged.connect(self.refresh)
        for key, kind in (("Ctrl+P", "files"), ("Ctrl+T", "modules"), ("Ctrl+Shift+P", "commands")):
            QShortcut(QKeySequence(key), self, activated=lambda k=kind: self.change(k))
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        start = self.win.mapToGlobal(QPoint((self.win.width() - self.width()) // 2, 55))
        screen = self.win.screen().availableGeometry()
        self.move(
            max(screen.left(), min(start.x(), screen.right() - self.width() + 1)),
            max(screen.top(), min(start.y(), screen.bottom() - self.height() + 1)),
        )
        self.query.setFocus()

    def _entries(self, kind):
        if kind in self.cache:
            return self.cache[kind]
        win = self.win
        p = self.project
        entries = []
        if kind == "commands":
            for act in win.commands:
                if act.isEnabled():
                    parent = act.parent()
                    detail = parent.title().replace("&", "") if hasattr(parent, "title") else ""
                    entries.append(
                        Entry(act.text().replace("&", ""), detail, act, "terminal", act.shortcut().toString())
                    )
        elif kind == "files":
            views = {ed.path: ed for ed in win.all_editors()}
            recent = (f for f in getattr(win, "recent_views", []) if f in views)
            excluded = set(p.options.excluded)
            for f in dict.fromkeys([*recent, *views, *p.files]):
                rel = p.rel(f)
                badge = tr("已排除") if rel in excluded else ""
                if f in views:
                    badge = tr("已修改") if views[f].document().isModified() else tr("已打开")
                entries.append(Entry(f.name, rel, f, f.suffix.lower() or "file", badge))
        elif kind == "modules":
            for mod in (*win.index.modules.values(), *win.index.models.values()):
                kind_name = "VHDL" if mod.vhdl else (tr("仿真") if mod.bench else tr("第 {0} 行", mod.line))
                entries.append(Entry(mod.name, p.rel(mod.path), (mod.path, mod.line, 1), "box", kind_name))
        elif kind == "symbols":
            ed = win.current()
            if ed:
                win.prepare_navigation(ed)
                info = win.index.files.get(ed.path)
                for mod in info.modules if info else []:
                    icons = {sub.name: "tree" for sub in mod.instances}
                    icons.update((port.name, "pins") for port in mod.ports)
                    icons.update((name, "settings") for name in mod.parameters)
                    for name, line in mod.symbols.items():
                        entries.append(
                            Entry(
                                name,
                                mod.name,
                                (ed.path, line, 1),
                                icons.get(name, "code"),
                                tr("第 {0} 行", line),
                            )
                        )
                entries.sort(key=lambda item: item.target[1])
        self.cache[kind] = entries
        return entries

    def refresh(self, *_):
        kind, q, self.line, self.col = parse_query(self.query.text(), self.mode)
        self.active = kind
        for name, b in self.modes.items():
            b.setChecked(name == kind)
        self.query.setPlaceholderText(self.hints[kind])
        if kind == "files" and self.line and not q:
            ed = self.win.current()
            entries = (
                [Entry(ed.path.name, self.project.rel(ed.path), ed.path, "cursor", tr("当前文件"))]
                if ed
                else []
            )
        else:
            entries = self._entries(kind)
        rows, n = rank(entries, q)
        self.count.setText(f"{len(rows)} / {n}" if n > len(rows) else tr("{0} 项", n))
        self.model.replace(rows)
        self.empty.setText(
            tr("当前文件没有可定位的符号")
            if kind == "symbols" and not entries
            else tr("没有匹配项，请换个关键词")
        )
        self.empty.setVisible(not rows)
        self.results.setVisible(bool(rows))
        # Anchor the search field while adapting to short lists in small projects.
        self.setFixedHeight(min(self.height_limit, 155 + 42 * max(2, len(rows))))
        if rows:
            self.results.setCurrentIndex(self.model.index(0))
            self.results.scrollToTop()
        if self.line:
            hint = tr("转到第 {0} 行，第 {1} 列", self.line, self.col)
        elif kind == "files":
            hint = tr("# 模块     @ 本页符号     > 命令     Ctrl+Enter 分栏")
        elif kind == "symbols":
            hint = tr("端口、实例、参数与信号     Tab 切换")
        else:
            hint = tr("Tab 切换     Ctrl+P 返回文件")
        self.help.setText(hint)

    def change(self, kind):
        self.mode = kind
        text = self.query.text()
        self.query.blockSignals(True)
        if text[:1] in PREFIX:
            self.query.setText(text[1:].lstrip())
        self.query.blockSignals(False)
        self.query.setFocus()
        self.query.selectAll()
        self.refresh()

    def choose(self, index=None, split=False):
        index = index if isinstance(index, QModelIndex) else self.results.currentIndex()
        if index.isValid():
            self.chosen = index.data(Qt.UserRole)
            self.split = bool(split and self.active != "commands")
            self.accept()

    def eventFilter(self, obj, event):
        if obj is self.query and event.type() == QEvent.KeyPress:
            key = event.key()
            if key in (Qt.Key_Tab, Qt.Key_Backtab):
                step = 1 if key == Qt.Key_Tab else -1
                self.change(KINDS[(KINDS.index(self.active) + step) % len(KINDS)])
                return True
            if key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown):
                delta = 1 if key in (Qt.Key_Down, Qt.Key_PageDown) else -1
                if key in (Qt.Key_PageUp, Qt.Key_PageDown):
                    delta *= max(1, self.results.viewport().height() // 42)
                pos = self.results.currentIndex().row()
                dest = max(0, min(len(self.model.rows) - 1, pos + delta))
                self.results.setCurrentIndex(self.model.index(dest))
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self.choose(split=event.modifiers() & Qt.ControlModifier)
                return True
        return super().eventFilter(obj, event)
