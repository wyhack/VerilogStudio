"""Triage current or historical simulator messages without hiding their multiplicities."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QDialog, QFileDialog, QLineEdit, QSizePolicy, QWidget

from ..diagnostics import (
    Collection,
    compare,
    csv_data,
    display_path,
    hint_for,
    rule_id,
    sarif_data,
)
from ..i18n import tr
from ..storage import atomic_write, json_data
from .common import Table, setup_dialog
from .grid import Entry, Grid
from .history import code_view
from .theme import (
    CYAN,
    DIM,
    GOLD,
    MINT,
    MUTED,
    RED,
    TEXT,
    Combo,
    button,
    column,
    frame,
    icon,
    label,
    row,
    tool,
)


def color(k):
    return RED if k == tr("错误") else GOLD if k == tr("警告") else CYAN


def can_open(p, i):
    if not i or not i.path or not p or not (i.path.is_relative_to(p.root) or i.path in p.files):
        return False
    return i.path.is_file() and i.path.suffix.lower() in (
        ".v",
        ".sv",
        ".svh",
        ".vh",
        ".inc",
        ".vhd",
        ".vhdl",
        ".xdc",
        ".sdc",
        ".tcl",
        ".f",
        ".flist",
        ".filelist",
        ".prj",
    )


class ProblemDisplay:
    def init_issues(self):
        self.current_issues = Collection()
        pane = QWidget()
        box = column(pane)
        bar = frame("bar", 39)
        bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        controls = row(bar, (7, 4, 7, 4), 6)
        self.priority = Combo()
        self.priority.setFixedWidth(100)
        self.priority.addItems([tr("全部级别"), tr("错误"), tr("警告"), tr("规范"), tr("提示")])
        controls.addWidget(self.priority)
        self.problem_filter = QLineEdit()
        self.problem_filter.setClearButtonEnabled(True)
        self.problem_filter.setPlaceholderText(tr("筛选文件、编号、说明"))
        controls.addWidget(self.problem_filter, 1)
        self.tally = label("", MUTED, 12)
        self.tally.setMinimumWidth(0)
        self.tally.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        controls.addWidget(self.tally)
        controls.addWidget(tool("previous", tr("上一项  Shift+F8"), lambda: self.next_problem(-1)))
        controls.addWidget(tool("next", tr("下一项  F8"), lambda: self.next_problem(1)))
        controls.addWidget(button(tr("诊断对比"), lambda: self.inspect_issues(), image="compare"))
        box.addWidget(bar)
        self.problems = Table(
            [tr("级别"), tr("出现"), tr("来源"), tr("文件"), tr("行"), tr("说明")], [78, 61, 91, 165, 66]
        )
        self.problems.cellDoubleClicked.connect(self.navigate_problem)
        self.problems.setContextMenuPolicy(Qt.CustomContextMenu)
        self.problems.customContextMenuRequested.connect(self.problem_menu)
        box.addWidget(self.problems, 1)
        self.stack.addWidget(pane)
        self.priority.currentIndexChanged.connect(self.filter_issues)
        self.problem_filter.textChanged.connect(self.filter_issues)

    def clear_issue_filters(self):
        with QSignalBlocker(self.problem_filter):
            self.problem_filter.clear()
        with QSignalBlocker(self.priority):
            self.priority.setCurrentIndex(0)

    def set_problems(self, issues, counted=None):
        self.current_issues = Collection()
        if counted:
            self.current_issues.omitted = counted.omitted
        for i in issues:
            self.current_issues.add(i, counted.counts.get(i, 1) if counted else 1)
        self.error_count = sum(i.kind == tr("错误") for i in issues)
        self.filter_issues()
        self.tabs.setTabText(2, tr("问题 {0}", len(issues)) if issues else tr("问题"))
        self.tabs.setTabIcon(2, icon("warning", RED if self.error_count else GOLD if issues else DIM, 16))

    def filter_issues(self, *_):
        self.problems.setUpdatesEnabled(False)
        try:
            self.problems.setRowCount(0)
            terms = self.problem_filter.text().casefold().split()
            level = self.priority.currentText() if self.priority.currentIndex() > 0 else ""
            n = 0
            total = 0
            for entry in compare(self.current_issues):
                i = entry.issue
                if level and i.kind != level:
                    continue
                if terms:
                    full = (
                        f"{i.kind} {i.source} {i.path or ''} {i.line} {i.message} {hint_for(i)[0]}".casefold()
                    )
                    if any(term not in full for term in terms):
                        continue
                n += 1
                total += entry.now
                if n > 2500:
                    continue
                self.problems.add(
                    (i.kind, entry.now, i.source, i.path.name if i.path else "—", i.line or "—", i.message),
                    i,
                    color(i.kind),
                    "error" if i.kind == tr("错误") else "warning" if i.kind == tr("警告") else "code",
                )
            text = tr("{0} 项 · {1} 次", n, total)
            if n > 2500:
                text = tr("前 2500 / ") + text
            self.tally.setText(text)
            self.tally.setToolTip(
                tr("同一级别、来源、位置和消息合为一项。可从诊断对比窗口筛选所有已记录的项目。")
            )
        finally:
            self.problems.setUpdatesEnabled(True)

    def next_problem(self, step):
        self.show_page(2)
        table = self.problems
        if table.rowCount():
            n = table.currentRow()
            idx = (n + step) % table.rowCount() if n >= 0 else (0 if step > 0 else table.rowCount() - 1)
            table.setCurrentCell(idx, 0)
            table.selectRow(idx)
            table.scrollToItem(table.item(idx, 0))
            self.navigate_problem(idx, 0)

    def inspect_issues(self, record=None):
        if not self.project:
            self.status.emit(tr("请先打开工程。"))
            return
        d = IssueReview(self, self.project, self.current_issues, self.historical, record)
        if d.exec_() and d.target:
            issue, ask = d.target
            if ask:
                self.reviewIssue.emit(issue)
            elif can_open(self.project, issue):
                self.goto.emit((issue.path, issue.line, issue.column))
        d.deleteLater()


class IssueReview(QDialog):
    def __init__(self, parent, project, live, records=(), initial=None):
        super().__init__(parent)
        self.project = project
        self.live = live
        self.target = None
        self.issues = self.baseline = None
        box = setup_dialog(self, tr("诊断对比与导出"), 1136, 695)
        pair = row(spacing=8)
        self.current = Combo()
        self.previous = Combo()
        self.current.addItem(tr("当前问题面板"), None)
        self.previous.addItem(tr("不作对比"), None)
        handled = set()
        for r in ([initial] if initial else []) + list(records):
            if r.folder in handled or not (r.folder / "diagnostics.json").is_file():
                continue
            handled.add(r.folder)
            name = f"{r.folder.name[:15]}   {r.backend}  ·  {r.top}"
            for menu in (self.current, self.previous):
                menu.addItem(name, r.folder)
                menu.setItemData(menu.count() - 1, str(r.folder), Qt.ToolTipRole)
        for menu, title in ((self.current, tr("本次")), (self.previous, tr("基准"))):
            pair.addWidget(label(title, MUTED))
            pair.addWidget(menu, 1)
            pair.addWidget(
                tool("open", tr("从运行目录打开 diagnostics.json"), lambda m=menu: self.import_run(m))
            )
        box.addLayout(pair)
        self.cards = []
        stats = row(spacing=8)
        for title, tone in (
            (tr("错误项目"), RED),
            (tr("警告项目"), GOLD),
            (tr("全部出现次数"), TEXT),
            (tr("新增项目"), CYAN),
            (tr("本次未见"), MINT),
        ):
            part = frame("card")
            part.setStyleSheet("QFrame#card{background:#192431;border-radius:5px}")
            data = column(part, (12, 6, 10, 5), 2)
            data.addWidget(label(title, MUTED, 12))
            v = label("—", tone, 19, QFont.DemiBold, True)
            data.addWidget(v)
            self.cards.append(v)
            stats.addWidget(part, 1)
        box.addLayout(stats)
        bar = row(spacing=7)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(tr("筛选编号、文件、位置、提示内容，空格分隔多个条件"))
        bar.addWidget(self.search, 1)
        self.kind = Combo()
        self.state = Combo()
        self.rule = Combo()
        self.kind.addItems([tr("全部级别"), tr("错误"), tr("警告"), tr("规范"), tr("提示")])
        self.state.addItems(
            [tr("全部变化"), tr("新增"), tr("仍有"), tr("次数增加"), tr("次数减少"), tr("本次未见")]
        )
        for w, width in ((self.kind, 111), (self.state, 125), (self.rule, 180)):
            w.setMinimumWidth(width)
            bar.addWidget(w)
        box.addLayout(bar)
        self.grid = Grid(
            (
                tr("级别"),
                tr("变化"),
                tr("本次"),
                tr("基准"),
                tr("编号"),
                tr("类别"),
                tr("文件"),
                tr("行"),
                tr("说明"),
            ),
            [65, 97, 54, 54, 147, 106, 165, 61, 300],
        )
        self.grid.pick.connect(self.show_detail)
        self.grid.doubleClicked.connect(lambda *_: self.choose(False))
        box.addWidget(self.grid, 1)
        self.details = code_view()
        self.details.setMinimumHeight(88)
        self.details.setMaximumHeight(127)
        self.details.setLineWrapMode(self.details.WidgetWidth)
        box.addWidget(self.details)
        self.note = label("", MUTED, 12)
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.PlainText)
        box.addWidget(self.note)
        foot = row(spacing=8)
        self.total = label("", CYAN, 12)
        foot.addWidget(self.total)
        self.export_csv = button(tr("导出 CSV"), lambda: self.export("csv"), image="save")
        self.export_sarif = button(tr("导出 SARIF"), lambda: self.export("sarif"))
        foot.addWidget(self.export_csv)
        foot.addWidget(self.export_sarif)
        foot.addStretch()
        self.ai = button(tr("AI 排查…"), lambda: self.choose(True), image="spark")
        self.locate = button(tr("定位源码"), lambda: self.choose(False), "primary", "code")
        foot.addWidget(button(tr("关闭"), self.reject))
        foot.addWidget(self.ai)
        foot.addWidget(self.locate)
        box.addLayout(foot)
        if initial and initial.folder in handled:
            self.current.setCurrentIndex(1)
        self.current.currentIndexChanged.connect(self.refresh)
        self.previous.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.filter)
        for w in (self.kind, self.state, self.rule):
            w.currentIndexChanged.connect(self.filter)
        self.refresh()
        if initial and initial.folder not in handled:
            self.note.setText(tr("所选历史记录没有诊断快照，现显示当前问题面板。"))

    def import_run(self, menu):
        name, _ = QFileDialog.getOpenFileName(
            self, tr("选择诊断快照"), str(self.project.root), tr("诊断快照 (diagnostics.json)")
        )
        if not name:
            return
        folder = Path(name).parent
        try:
            if Path(name).name != "diagnostics.json":
                raise ValueError(tr("请选择本工具的 diagnostics.json 文件。"))
            Collection.read(folder, self.project)
        except (ValueError, OSError) as exc:
            self.note.setText(str(exc))
            return
        menu.addItem(tr("导入  ") + folder.name, folder)
        menu.setItemData(menu.count() - 1, str(folder), Qt.ToolTipRole)
        menu.setCurrentIndex(menu.count() - 1)

    def refresh(self, *_):
        left = self.current.currentData()
        right = self.previous.currentData()
        try:
            self.issues = Collection.read(left, self.project) if left else self.live
            self.baseline = Collection.read(right, self.project) if right else None
        except (OSError, ValueError) as exc:
            self.issues = self.baseline = None
            self.grid.fill([])
            self.total.clear()
            self.note.setText(str(exc))
            self.export_csv.setEnabled(False)
            self.export_sarif.setEnabled(False)
            for c in self.cards:
                c.setText("—")
            return
        data = self.issues
        rows = compare(data, self.baseline)
        bykind = Counter(i.kind for i in data.counts)
        bystate = Counter(r.state for r in rows)
        for widget, value in zip(
            self.cards,
            (
                bykind[tr("错误")],
                bykind[tr("警告")],
                data.total,
                bystate[tr("新增")] if self.baseline else None,
                bystate[tr("本次未见")] if self.baseline else None,
            ),
        ):
            widget.setText(f"{value:,}" if value is not None else "—")
        labels = sorted({rule_id(r.issue) for r in rows})
        with QSignalBlocker(self.rule):
            self.rule.clear()
            self.rule.addItems([tr("全部编号"), *labels])
        self.state.setEnabled(bool(self.baseline))
        if not self.baseline:
            self.state.setCurrentIndex(0)
        values = []
        for item in rows:
            i = item.issue
            hint = hint_for(i)[0]
            path = display_path(self.project, i)
            values.append(
                Entry(
                    (
                        i.kind,
                        item.state,
                        item.now,
                        item.previous,
                        rule_id(i),
                        hint or "—",
                        i.path.name if i.path else "—",
                        i.line or None,
                        i.message,
                    ),
                    item,
                    color(i.kind) if item.now else DIM,
                    f"{i.source} {path}",
                )
            )
        self.grid.fill(values)
        self.filter()
        info = tr(
            "按来源、文件、位置和内容精确匹配。行号移动会算作不同项目。“本次未见”只说明本次未记录，并不能证明问题已修复。"
        )
        if left and right:
            a = json_data(left / "result.json")
            b = json_data(right / "result.json")
            if any(a.get(k) != b.get(k) for k in ("top", "backend", "mode")):
                info = tr("注意，两次顶层、引擎或运行方式不同。") + info
        if data.omitted or (self.baseline and self.baseline.omitted):
            info = tr("部分明细达到上限，差异可能不完整。") + info
        if left or right:
            info += tr("  历史位置按当前工程文件打开，请先核对版本。")
        self.note.setText(info)

    def filter(self, *_):
        def match(r):
            i = r.item
            return (
                (self.kind.currentIndex() <= 0 or self.kind.currentText() == i.issue.kind)
                and (self.state.currentIndex() <= 0 or i.state == self.state.currentText())
                and (self.rule.currentIndex() <= 0 or self.rule.currentText() == rule_id(i.issue))
            )

        self.grid.filter(self.search.text(), match)
        n = self.grid.count()
        self.total.setText(tr("显示 {0} / {1} 项", n, len(self.grid.model_data.items)))
        self.export_csv.setEnabled(bool(n))
        self.export_sarif.setEnabled(bool(n))

    def show_detail(self, r):
        allowed = bool(r and can_open(self.project, r.issue))
        self.locate.setEnabled(allowed)
        self.ai.setEnabled(bool(allowed and r.now))
        if not r:
            self.details.clear()
            return
        item = r.issue
        text = f"{item.source}    ·    {display_path(self.project, item) or tr('无源码位置')}"
        if item.line:
            text += tr("    行 {0}    列 {1}", item.line, item.column)
        tip = hint_for(item)[1]
        self.details.setPlainText(text + "\n" + item.message + (tr("\n核对建议    ") + tip if tip else ""))

    def choose(self, ask):
        r = self.grid.selected()
        if r and can_open(self.project, r.issue) and (not ask or r.now):
            self.target = (r.issue, ask)
            self.accept()

    def export(self, ext):
        name, _ = QFileDialog.getSaveFileName(
            self,
            tr("导出已筛选的诊断条目"),
            str(self.project.root / ("diagnostics." + ext)),
            f"{ext.upper()} (*.{ext})",
        )
        if not name:
            return
        try:
            if Path(name).suffix.lower() != "." + ext:
                raise ValueError(tr("请使用 .") + ext + tr(" 扩展名。"))
            dest = Path(name)
            if dest.resolve() in self.project.files:
                raise ValueError(tr("请另选文件名，避免覆盖工程文件。"))
            items = [r.item for r in self.grid.model_data.rows]
            body = sarif_data(items, self.project) if ext == "sarif" else csv_data(items, self.project)
            atomic_write(dest, body)
            self.note.setText(tr("已导出 {0} 项    {1}", len(items), name))
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
