"""A cancellable local check shared by edit suggestions and new test previews."""

from PyQt5.QtWidgets import QFrame, QPlainTextEdit

from ..i18n import tr
from .common import Job
from .theme import DIM, GOLD, MINT, RED, button, column, font, label, row


class ProposalPanel(QFrame):
    def __init__(self, parent, editor, request):
        super().__init__(parent)
        self.request = request
        self.editor = editor
        self.job = None
        self.outcome = None
        layout = column(self, (0, 0, 0, 0), 5)
        bar = row(spacing=9)
        self.action = button(tr("本地预检"), self.run, "", "check")
        self.action.setAutoDefault(False)
        self.action.setToolTip(tr("用当前顶层和编辑器内容在内存里展开。不会调用模型、运行仿真或写入文件。"))
        self.status = label(tr("使用当前工程和未保存内容。仅检查语义和规范，不运行仿真。"), DIM, 12)
        self.status.setWordWrap(True)
        bar.addWidget(self.action)
        bar.addWidget(self.status, 1)
        layout.addLayout(bar)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(font(13, mono=True))
        self.detail.setFixedHeight(122)
        self.detail.hide()
        layout.addWidget(self.detail)
        editor.textChanged.connect(self.changed)
        parent.finished.connect(self.abort)

    def abort(self, *_):
        if self.job:
            self.job.cancel()
            self.job = None
        self.action.setText(tr("本地预检"))

    def changed(self, *_):
        if self.job or self.outcome or self.detail.isVisible():
            self.abort()
            self.outcome = None
            self.detail.hide()
            self.message(tr("建议文本已改动，请重新检查。"), DIM)

    def message(self, text, tone):
        self.status.setStyleSheet(f"color: {tone}")
        self.status.setText(text)

    def run(self):
        if self.job:
            self.abort()
            self.message(tr("预检已取消。"), DIM)
            return
        text = self.editor.toPlainText()
        request = self.request
        self.outcome = None
        self.detail.hide()
        self.message(tr("正在内存中检查候选版本…"), DIM)
        self.action.setText(tr("取消预检"))

        def done(result, exc=None):
            if self.job is not task:
                return
            self.job = None
            self.action.setText(tr("本地预检"))
            if self.editor.toPlainText() != text:
                self.message(tr("建议文本已改动，请重新检查。"), DIM)
            elif exc:
                self.message(tr("未完成预检"), GOLD)
                self.detail.setPlainText(str(exc))
                self.detail.show()
            else:
                self.outcome = result
                tone = (
                    RED
                    if result.after.errors
                    else GOLD
                    if result.after.issues or result.after.limited
                    else MINT
                )
                self.message(result.title, tone)
                self.detail.setPlainText(result.render(request.project))
                self.detail.show()

        task = self.job = Job(
            self, lambda emit, stop: request.check(text, stop.is_set), done, lambda exc: done(None, exc)
        ).start()
