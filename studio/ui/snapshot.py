"""A read-only run inspector. It never changes the project or writes the old files back."""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QApplication, QDialog, QPlainTextEdit, QSplitter

from ..i18n import tr
from ..runner import STATUS
from ..snapshot_diff import inspect_run, render_change
from .common import Job, Table, setup_dialog
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, button, font, label, row


class SnapshotDialog(QDialog):
    def __init__(self, parent, project, result, memory):
        super().__init__(parent)
        self.job = None
        self.target = None
        self.jump = None
        self.memory = memory
        body = setup_dialog(self, tr("对比仿真快照与当前源码"), 1060, 630)
        heading = f"{result.top}   ·   {result.backend}   ·   {STATUS[result.status]}     /     {result.folder.name}"
        body.addWidget(label(heading, TEXT, 15, QFont.DemiBold))
        self.summary = label(tr("正在核对源码清单和文件内容…"), CYAN, 13)
        self.summary.setWordWrap(True)
        body.addWidget(self.summary)
        split = QSplitter(Qt.Horizontal)
        self.table = Table([tr("状态"), tr("当前来源"), tr("文件")], [86, 86])
        self.table.setMinimumWidth(255)
        split.addWidget(self.table)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.text.setFont(font(14, mono=True))
        from .assistant import DiffColors

        self.highlighter = DiffColors(self.text.document())
        split.addWidget(self.text)
        split.setSizes([360, 660])
        body.addWidget(split, 1)
        hint = label(
            tr("只核对该次清单中的源码、头文件和配置。当前内容优先采用已打开的编辑器，含未保存的改动。"),
            MUTED,
            12,
        )
        hint.setWordWrap(True)
        body.addWidget(hint)
        footer = row(spacing=8)
        self.copy = button(tr("复制预览"), lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        self.copy.setEnabled(False)
        footer.addWidget(self.copy)
        footer.addStretch()
        footer.addWidget(button(tr("关闭"), self.reject))
        self.go = button(tr("打开当前源码"), self.accept, "primary")
        self.go.setEnabled(False)
        footer.addWidget(self.go)
        body.addLayout(footer)
        self.table.currentCellChanged.connect(self.choose)
        self.job = Job(
            self,
            lambda emit, stop: inspect_run(project, result, memory, stop.is_set),
            self.ready,
            self.failed,
        ).start()

    def failed(self, exc):
        self.job = None
        self.summary.setText(tr("核对未完成  ") + str(exc))

    def ready(self, rows):
        self.job = None
        self.table.setUpdatesEnabled(False)
        for c in rows:
            color = MINT if c.state == tr("一致") else RED if c.state in (tr("缺失"), tr("未核验")) else GOLD
            self.table.add((c.state, c.location, c.name), c, color)
        self.table.setUpdatesEnabled(True)
        same = sum(c.state == tr("一致") for c in rows)
        unknown = sum(c.state == tr("未核验") for c in rows)
        self.summary.setText(
            tr(
                "{0} 项变动     ·     {1} 项一致     ·     {2} 项未核验        红色为快照原文，绿色为当前内容",
                len(rows) - same - unknown,
                same,
                unknown,
            )
        )
        if rows:
            self.table.setCurrentCell(0, 0)

    def choose(self, n, *args):
        c = self.table.data_at(n)
        if not c:
            return
        if self.job:
            self.job.cancel()
        self.go.setEnabled(False)
        self.copy.setEnabled(False)
        self.jump = None
        self.text.setPlainText(tr("正在生成预览…"))

        def done(pair):
            if self.job is not task:
                return
            self.job = None
            content, line = pair
            self.text.setPlainText(content)
            self.copy.setEnabled(True)
            if line and c.path and (c.path in self.memory or c.path.is_file()):
                self.go.setText(tr("跳到首处改动") if c.changed else tr("打开当前源码"))
                self.go.setEnabled(True)
                self.jump = (c.path, line, 1)

        task = self.job = Job(
            self, lambda emit, stop: render_change(c, self.memory), done, lambda exc: done((str(exc), None))
        ).start()

    def accept(self):
        if self.jump:
            self.target = self.jump
            super().accept()

    def reject(self):
        if self.job:
            self.job.cancel()
            self.job = None
        super().reject()
