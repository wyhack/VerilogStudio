"""Project replace, Verilog rename, preview and a guarded compound editor undo."""

from __future__ import annotations

from copy import deepcopy

from PyQt5 import sip
from PyQt5.QtCore import QSignalBlocker, Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QLineEdit,
    QMessageBox,
    QSplitter,
    QTabWidget,
    QTreeWidgetItem,
)

from ..changes import (
    DEFAULT_EXCLUDES,
    HDL_GLOB,
    Search,
    check_preview,
    rename_changes,
    search_changes,
)
from ..history import preview_diff
from ..i18n import tr
from .common import Job, setup_dialog, tree
from .history import code_view, restore_buffer
from .theme import CYAN, MUTED, button, file_icon, label, row


class ChangesDialog(QDialog):
    def __init__(self, main, target=None):
        super().__init__(main)
        self.main = main
        self.target = target
        self.batch = None
        self.job = None
        self.checked = None
        self.chosen = {}
        self.items = {}
        self.memory = main.saved_text()
        self.project = deepcopy(main.project)
        self.top = main.side.top.currentText().strip()
        self.redraw = QTimer(self)
        self.redraw.setSingleShot(True)
        self.redraw.timeout.connect(self.selection)
        body = setup_dialog(self, tr("重命名 Verilog 符号") if target else tr("工程替换"), 1080, 700)
        fields = row(spacing=9)
        self.find = QLineEdit()
        self.replace = QLineEdit()
        self.search = button(tr("生成预览"), self.start, image="search")
        fields.addWidget(label(tr("符号") if target else tr("查找"), MUTED))
        fields.addWidget(self.find, 1)
        fields.addWidget(label(tr("改为"), MUTED))
        fields.addWidget(self.replace, 1)
        fields.addWidget(self.search)
        self.replace.setPlaceholderText(tr("新的标识符") if target else tr("替换文本，留空表示删除"))
        self.replace.returnPressed.connect(self.start)
        body.addLayout(fields)
        if target:
            self.find.setText(target[3])
            self.find.setReadOnly(True)
            self.replace.setText(target[3])
            self.replace.selectAll()
            self.replace.setFocus()
            tip = label(
                tr(
                    "按当前编译集的模块声明、模块内引用和具名连接整组修改。宏、层次路径、约束和编译集以外的调用需另行核对。"
                ),
                MUTED,
                12,
            )
            tip.setWordWrap(True)
            body.addWidget(tip)
        else:
            c = main.current()
            selected = c.textCursor().selectedText() if c else ""
            self.find.setText(
                selected
                if selected and "\u2029" not in selected and len(selected) < 300
                else main.side.query.text()
            )
            self.find.returnPressed.connect(self.start)
            self.find.selectAll()
            self.find.setFocus()
            names = row(spacing=9)
            self.pattern, self.excludes = QLineEdit(HDL_GLOB), QLineEdit(DEFAULT_EXCLUDES)
            for title, entry in ((tr("包含"), self.pattern), (tr("排除"), self.excludes)):
                names.addWidget(label(title, MUTED))
                entry.setToolTip(tr("用英文逗号分隔，路径相对于工程目录。支持 * 和 ?。"))
                names.addWidget(entry, 1)
                entry.textChanged.connect(self.invalidate)
            body.addLayout(names)
            options = row(spacing=16)
            self.case, self.word, self.regex, self.code_only = (
                QCheckBox(x)
                for x in (tr("区分大小写"), tr("完整单词"), tr("正则表达式"), tr("跳过 Verilog 注释和字符串"))
            )
            self.case.setChecked(True)
            for b in (self.case, self.word, self.regex, self.code_only):
                b.toggled.connect(self.invalidate)
                options.addWidget(b)
            options.addStretch()
            options.addWidget(label(tr("正则按行匹配，$1 引用分组，$$ 表示 $"), MUTED, 12))
            body.addLayout(options)
        self.find.textChanged.connect(self.invalidate)
        self.replace.textChanged.connect(self.invalidate)
        status = row(spacing=8)
        self.summary = label(tr("输入条件后按 Enter 生成预览。"), CYAN, 13, QFont.Medium)
        self.summary.setWordWrap(True)
        status.addWidget(self.summary, 1)
        if not target:
            status.addWidget(button(tr("全选"), lambda: self.select_all(True), "quiet"))
            status.addWidget(button(tr("全不选"), lambda: self.select_all(False), "quiet"))
        body.addLayout(status)
        split = QSplitter()
        self.tree = tree()
        self.tree.setMinimumWidth(210)
        self.tree.currentItemChanged.connect(self.render)
        self.tree.itemChanged.connect(lambda *_: self.redraw.start(70))
        split.addWidget(self.tree)
        self.tabs = QTabWidget()
        self.diff = code_view(diff=True)
        self.after = code_view()
        self.diagnostics = code_view()
        self.skipped = code_view()
        for title, page in (
            (tr("差异预览"), self.diff),
            (tr("修改后全文"), self.after),
            (tr("语义预检"), self.diagnostics),
            (tr("跳过"), self.skipped),
        ):
            self.tabs.addTab(page, title)
        split.addWidget(self.tabs)
        split.setSizes([352, 676])
        body.addWidget(split, 1)
        self.hint = label(
            tr("仅写入编辑器，保留磁盘文件。可从“编辑”菜单整组撤销，或在单个文件中使用 Ctrl+Z。"), MUTED, 12
        )
        self.hint.setWordWrap(True)
        body.addWidget(self.hint)
        footer = row(spacing=8)
        self.check = button(tr("本地语义预检"), self.preflight, image="check")
        footer.addWidget(self.check)
        footer.addStretch()
        footer.addWidget(button(tr("取消"), self.reject))
        self.apply = button(tr("应用到编辑器"), self.accept, "primary")
        footer.addWidget(self.apply)
        body.addLayout(footer)
        self.enable_actions(False)

    def enable_actions(self, on):
        self.check.setEnabled(on)
        self.apply.setEnabled(on)
        self.search.setEnabled(not self.job)

    def invalidate(self, *_):
        if self.job:
            self.job.cancel()
            self.job = None
        self.redraw.stop()
        self.batch = None
        self.checked = None
        self.items.clear()
        self.tree.clear()
        self.diff.clear()
        self.after.clear()
        self.skipped.clear()
        self.diagnostics.clear()
        self.summary.setText(tr("条件已更改，请重新生成预览。"))
        self.enable_actions(False)

    def reject(self):
        self.invalidate()
        super().reject()

    def start(self):
        self.invalidate()
        self.summary.setText(tr("正在读取工程和未保存内容…"))
        text = self.replace.text()
        if not self.target:
            args = Search(
                self.find.text(),
                text,
                self.pattern.text(),
                self.excludes.text(),
                self.case.isChecked(),
                self.word.isChecked(),
                self.regex.isChecked(),
                self.code_only.isChecked(),
            )
        proj, memory, target = self.project, self.memory, self.target

        def work(_, stop):
            if target:
                return rename_changes(proj, memory, *target, text, stop.is_set)
            return search_changes(proj, memory, args, stop.is_set)

        def done(batch):
            if self.job is not job:
                return
            self.job = None
            self.show_results(batch)

        def fail(exc):
            if self.job is job:
                self.job = None
                self.summary.setText(str(exc))
                self.enable_actions(False)

        job = self.job = Job(self, work, done, fail).start()
        self.enable_actions(False)

    def show_results(self, batch):
        self.batch = batch
        self.tabs.setCurrentIndex(0)
        self.skipped.setPlainText("\n".join(batch.skipped) or tr("所选范围内没有读取失败或跳过的文件。"))
        with QSignalBlocker(self.tree):
            for index, plan in enumerate(batch.plans):
                header = QTreeWidgetItem(self.tree, [f"{self.project.rel(plan.path)}    {len(plan.edits)}"])
                header.setIcon(0, file_icon(plan.path.suffix.lower()))
                header.setData(0, Qt.UserRole, (index, None))
                header.setToolTip(0, str(plan.path))
                if not self.target:
                    header.setFlags(header.flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable)
                lines = plan.text.split("\n")
                children = []
                for j, edit in enumerate(plan.edits):
                    raw = lines[edit.row - 1].strip()[:200]
                    text = f"{edit.row}    {raw}"
                    child = QTreeWidgetItem(header, [text])
                    child.setToolTip(0, edit.label + "    " + text)
                    child.setData(0, Qt.UserRole, (index, j))
                    children.append(child)
                    if not self.target:
                        child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                        child.setCheckState(0, Qt.Checked)
                self.items[index] = children
                header.setExpanded(index < 3)
            if self.tree.topLevelItemCount():
                self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self.selection()

    def select_all(self, on):
        with QSignalBlocker(self.tree):
            for i in range(self.tree.topLevelItemCount()):
                self.tree.topLevelItem(i).setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self.selection()

    def indices(self, i):
        return [j for j, item in enumerate(self.items[i]) if self.target or item.checkState(0) == Qt.Checked]

    def selection(self):
        if not self.batch:
            return
        if self.job:
            self.job.cancel()
            self.job = None
        self.checked = None
        self.diagnostics.setPlainText(tr("对所选文件按编辑器中的当前内容核对新增的 Verilog 诊断。"))
        counts = [len(self.indices(i)) for i in self.items]
        n = sum(counts)
        self.summary.setText(
            tr(
                "{0}    ·    已选 {1} / {2} 处    ·    {3} 个文件    ·    跳过 {4}",
                self.batch.title,
                n,
                self.batch.total,
                sum(bool(x) for x in counts),
                len(self.batch.skipped),
            )
        )
        self.enable_actions(bool(n))
        self.render()

    def render(self, *_):
        item = self.tree.currentItem()
        if not item or not self.batch:
            return
        i, j = item.data(0, Qt.UserRole)
        plan = self.batch.plans[i]
        value = plan.apply(self.indices(i))
        self.diff.setPlainText(preview_diff(plan.text, value, plan.path.name, tr("拟修改")))
        self.after.setPlainText(value)
        if j is not None:
            line = plan.edits[j].row
            view = self.after
            cursor = view.textCursor()
            block = view.document().findBlockByNumber(line - 1)
            if block.isValid():
                cursor.setPosition(block.position())
                view.setTextCursor(cursor)
                view.centerCursor()

    def get_changes(self):
        result = {}
        for i, plan in enumerate(self.batch.plans):
            selected = self.indices(i)
            if selected:
                result[plan.path] = (plan.text, plan.apply(selected), plan.edits[selected[0]].row)
        return result

    def preflight(self):
        if not self.batch:
            return
        if self.redraw.isActive():
            self.redraw.stop()
            self.selection()
        data = self.get_changes()
        if not data:
            return
        self.tabs.setCurrentIndex(2)
        self.diagnostics.setPlainText(tr("正在按顶层 {0} 对比前后诊断…", self.top))
        changes = {p: after for p, (_, after, _) in data.items()}

        def done(result):
            if self.job is not job:
                return
            self.job = None
            self.enable_actions(True)
            if isinstance(result, Exception):
                self.diagnostics.setPlainText(tr("预检未完成。") + str(result))
                return
            before, after, new = result
            self.checked = (data, sum(i.kind == tr("错误") for i in new))
            details = "\n".join(
                f"{i.kind}  {i.path.name if i.path else '?'}:{i.line}    {i.message}" for i in new
            )
            self.diagnostics.setPlainText(
                tr(
                    "修改前    {0}\n修改后    {1}\n\n新增诊断 {2} 条\n{3}\n\n仅检查当前顶层所选的 Verilog 编译集。测试隔离、厂商模型和约束需另行核对。",
                    before.summary,
                    after.summary,
                    len(new),
                    details or tr("未发现新增诊断。"),
                )
            )

        project, top, memory = self.project, self.top, self.memory
        job = self.job = Job(
            self, lambda _, stop: check_preview(project, top, memory, changes, stop.is_set), done, done
        ).start()
        self.enable_actions(False)

    def accept(self):
        if not self.batch or self.job:
            return
        changes = self.get_changes()
        if not changes:
            return
        if self.checked and self.checked[0] == changes and self.checked[1]:
            if (
                QMessageBox.question(
                    self,
                    tr("预检有新增错误"),
                    tr("本地语义预检新增 {0} 条错误。仍应用到编辑器？", self.checked[1]),
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                != QMessageBox.Yes
            ):
                return
        self.chosen = changes
        super().accept()


class ChangeActions:
    def replace_project(self, rename=False):
        if not self.project or self.loading or self.running:
            return
        self.check_external()
        ed = self.current()
        target = None
        if rename:
            if not ed or not ed.hdl or not ed.word_here():
                self.say(tr("请将光标放到要重命名的 Verilog 符号上。"))
                return
            c = ed.textCursor()
            target = (ed.path, c.blockNumber() + 1, c.positionInBlock() + 1, ed.word_here())
        dialog = ChangesDialog(self, target)
        if dialog.exec_():
            self.apply_changes(dialog.chosen)
        dialog.deleteLater()

    def apply_changes(self, changes):
        if self.loading or self.running or not changes:
            return False
        active = self.current()
        documents = {}
        for path, (old, _, rowno) in changes.items():
            editor = self.open_file(path)
            if not editor or editor.source.changed() or editor.toPlainText() != old:
                self.warn(tr("{0} 已被修改或未能打开。本次未应用任何替换，请重新预览。", path.name))
                return False
            documents[editor] = (old, changes[path][1], rowno)
        for editor, (old, new, rowno) in documents.items():
            restore_buffer(editor, new, rowno)
        self.undo_group = (self.project.location, documents)
        self.sync_index_after_edits(documents, active)
        self.say(tr("已在 {0} 个编辑器中完成替换，尚未保存。可从编辑菜单整组撤销。", len(documents)))
        return True

    def sync_index_after_edits(self, documents, active):
        from ..hdl import inspect_file

        self.semantic_issues = []
        self.run_issues = []
        for e in documents:
            if e.indexable:
                self.index.files[e.path] = inspect_file(self.project, e.path, e.toPlainText())
        self.index.rebuild()
        self.side.set_index(self.index)
        self.refresh_problems()
        if active and not sip.isdeleted(active):
            self.activate_view(active)
            active.setFocus()
        self.tab_changed()

    def undo_changes(self):
        group = getattr(self, "undo_group", None)
        if not group or not self.project or group[0] != self.project.location:
            self.say(tr("当前工程没有可整组撤销的替换。"))
            return False
        editors = group[1]
        for e, (old, new, _) in editors.items():
            if sip.isdeleted(e) or not self.group_of(e) or e.toPlainText() != new or e.source.changed():
                self.say(tr("文件已关闭或继续修改。整组撤销已停止，可用单文件撤销或本地历史。"))
                return False
        for ed, (old, _, where) in editors.items():
            restore_buffer(ed, old, where)
        self.undo_group = None
        self.sync_index_after_edits(editors, self.current())
        self.say(tr("已在编辑器中撤销上次工程替换。"))
        return True
