"""Recover editor contents, compare file versions and resolve external edits."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PyQt5 import sip
from PyQt5.QtCore import QLockFile, Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QTabWidget,
    QWidget,
)

from ..history import HISTORY_ERRORS, History, merge_text, preview_diff
from ..i18n import display_label, tr
from ..storage import Document, save_json
from .common import Table, setup_dialog
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, button, column, font, label, row


def code_view(*, editable=False, diff=False):
    box = QPlainTextEdit()
    box.setReadOnly(not editable)
    box.setLineWrapMode(QPlainTextEdit.NoWrap)
    box.setFont(font(14, mono=True))
    if diff:
        from .assistant import DiffColors

        box.colors = DiffColors(box.document())
    return box


def restore_buffer(editor, text, line=1, col=1):
    if editor.toPlainText() != text:
        editor.replace_range(0, editor.document().characterCount() - 1, text)
    editor.document().setModified(text != editor.source.text)
    editor.goto(line, col)


class MergeDialog(QDialog):
    """Collect explicit hunk decisions. No markers/write attempts in the preview."""

    def __init__(self, parent, name, base, local, external, *, save=False, recovering=False):
        super().__init__(parent)
        self.output = None
        self.redirect = False
        self.plan = merge_text(base, local, external)
        self.conflicts = self.plan.conflicts
        self.choices = [None] * len(self.conflicts)
        self.local = local
        self.external = external
        self.left_name = tr("草稿") if recovering else tr("编辑器")
        self.right_name = tr("当前版本") if recovering else tr("磁盘")
        body = setup_dialog(self, tr("合并草稿") if recovering else tr("处理外部修改"), 1030, 685)
        head = row(spacing=10)
        head.addWidget(label(name, TEXT, 15, QFont.DemiBold))
        head.addStretch()
        self.info = label("", GOLD, 13)
        head.addWidget(self.info)
        body.addLayout(head)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)
        if self.conflicts:
            page = QWidget()
            layout = column(page, (0, 8, 0, 0), 8)
            split = QSplitter()
            self.hunks = Table([tr("原行"), tr("处理")], [63])
            self.hunks.setMinimumWidth(134)
            split.addWidget(self.hunks)
            pane = QWidget()
            right = column(pane, (10, 0, 0, 0), 6)
            two = QSplitter()
            for source, caption in (
                ("mine", self.left_name),
                ("theirs", self.right_name),
            ):
                box = QWidget()
                side = column(box, (0, 0, 0, 0), 5)
                side.addWidget(label(caption, CYAN if source == "mine" else GOLD))
                view = code_view()
                setattr(self, source, view)
                side.addWidget(view)
                side.addWidget(button(tr("采用") + caption + tr("片段"), lambda s=source: self.decide(s)))
                two.addWidget(box)
            right.addWidget(two, 2)
            right.addWidget(label(tr("手动合并    ·    可以在下方直接编辑片段，确认后纳入结果。"), MUTED))
            self.custom = code_view(editable=True)
            right.addWidget(self.custom, 1)
            line = row(spacing=8)
            line.addWidget(button(tr("查看共同原文"), self.original))
            line.addStretch()
            line.addWidget(button(tr("采用手动片段"), lambda: self.decide("manual")))
            right.addLayout(line)
            split.addWidget(pane)
            split.setSizes([156, 760])
            layout.addWidget(split)
            self.tabs.addTab(page, tr("逐段处理   {0}", len(self.conflicts)))
            for item in self.conflicts:
                self.hunks.add([item.line, tr("待选择")])
            self.hunks.currentCellChanged.connect(self.show_hunk)
            self.hunks.setCurrentCell(0, 0)
        self.changes = code_view(diff=True)
        self.changes.setPlainText(preview_diff(external, local, self.right_name, self.left_name))
        self.tabs.addTab(self.changes, tr("两份内容的差异"))
        self.preview = code_view(diff=True)
        self.preview_index = self.tabs.addTab(self.preview, tr("合并后差异"))
        self.final = code_view()
        self.tabs.addTab(self.final, tr("合并后全文"))
        self.help = label(
            tr("已保留两边互不重叠的修改。请核对合并结果，共同行的变化需要逐段确认。"),
            MUTED,
            12,
        )
        self.help.setWordWrap(True)
        body.addWidget(self.help)
        foot = row(spacing=8)
        if save:
            foot.addWidget(button(tr("另存编辑器副本…"), self.copy_instead))
        foot.addStretch()
        foot.addWidget(button(tr("取消"), self.reject))
        self.apply = button(tr("合并并保存") if save else tr("合并到编辑器"), self.accept, "primary")
        foot.addWidget(self.apply)
        body.addLayout(foot)
        self.update_state()

    def copy_instead(self):
        self.redirect = True
        self.reject()

    def original(self):
        item = self.conflicts[self.hunks.currentRow()]
        dlg = QDialog(self)
        body = setup_dialog(dlg, tr("共同原文    第 {0} 行", item.line), 660, 380)
        area = code_view()
        area.setPlainText(item.base)
        body.addWidget(area)
        body.addWidget(button(tr("关闭"), dlg.accept))
        dlg.exec_()

    def show_hunk(self, i, *_):
        if i < 0:
            return
        item = self.conflicts[i]
        self.mine.setPlainText(item.local)
        self.theirs.setPlainText(item.external)
        self.custom.setPlainText(self.choices[i] if self.choices[i] is not None else item.local)

    def decide(self, side):
        i = self.hunks.currentRow()
        if i < 0:
            return
        block = self.conflicts[i]
        title, text = {
            "mine": (self.left_name, block.local),
            "theirs": (self.right_name, block.external),
            "manual": (tr("手动"), self.custom.toPlainText()),
        }[side]
        self.choices[i] = text
        self.hunks.item(i, 1).setText(title)
        self.custom.setPlainText(text)
        self.update_state()
        if None in self.choices:
            self.hunks.setCurrentCell(self.choices.index(None), 0)

    def update_state(self):
        pending = self.choices.count(None)
        self.apply.setEnabled(not pending)
        self.tabs.setTabEnabled(self.preview_index, not pending)
        self.tabs.setTabEnabled(self.preview_index + 1, not pending)
        if pending:
            self.info.setText(tr("待处理 {0} / {1} 处冲突", pending, len(self.choices)))
        else:
            self.output = self.plan.resolve(self.choices)
            self.info.setText(
                tr("已处理 {0} 处冲突", len(self.choices)) if self.choices else tr("两边修改可以合并")
            )
            self.preview.setPlainText(
                preview_diff(self.external, self.output, self.right_name, tr("合并结果"))
            )
            self.final.setPlainText(self.output)
            self.tabs.setCurrentIndex(self.preview_index)


class VersionDialog(QDialog):
    def __init__(self, main, drafts=False):
        super().__init__(main)
        self.studio = main
        self.drafts = drafts
        self.record = self.chosen = None
        self.editor = main.current()
        self.data = None
        body = setup_dialog(self, tr("恢复未保存草稿") if drafts else tr("本地文件历史"), 1040, 645)
        self.head = label("", TEXT, 15, QFont.DemiBold)
        body.addWidget(self.head)
        self.header = label("", MUTED, 12)
        self.header.setWordWrap(True)
        self.header.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body.addWidget(self.header)
        split = QSplitter()
        self.listing = Table([tr("本机时间"), tr("文件") if drafts else tr("版本来源")], [149])
        self.listing.setMinimumWidth(255)
        split.addWidget(self.listing)
        tabs = QTabWidget()
        self.diff = code_view(diff=True)
        self.full = code_view()
        tabs.addTab(self.diff, tr("与当前文本比较"))
        tabs.addTab(self.full, tr("记录全文"))
        split.addWidget(tabs)
        split.setSizes([320, 670])
        body.addWidget(split, 1)
        notice = label(
            tr(
                "恢复只修改编辑器，可按 Ctrl+Z 撤销。红色为当前文本，绿色为所选记录。打开的文件有未保存更改时，请先另存或保存。"
            ),
            MUTED,
            12,
        )
        notice.setWordWrap(True)
        body.addWidget(notice)
        foot = row(spacing=8)
        self.forget = button(tr("删除记录"), self.remove, "danger")
        self.copy = button(tr("导出副本…"), self.export)
        foot.addWidget(self.forget)
        foot.addWidget(self.copy)
        foot.addStretch()
        foot.addWidget(button(tr("关闭"), self.reject))
        self.load = button(tr("恢复到编辑器"), self.accept, "primary")
        foot.addWidget(self.load)
        body.addLayout(foot)
        self.listing.currentCellChanged.connect(self.select)
        self.refresh()

    def refresh(self):
        self.listing.setRowCount(0)
        records = self.studio.recoverable() if self.drafts else self.studio.history.records(self.editor.path)
        for record in records:
            stamp = datetime.fromtimestamp(record.stamp / 1e9).strftime("%m-%d %H:%M:%S")
            name = record.path.name if self.drafts else display_label(record.reason)
            self.listing.add((stamp, name), record, MINT)
        self.head.setText(
            (tr("可恢复的草稿") if self.drafts else self.editor.path.name)
            + tr("    ·    {0} 份记录", len(records))
        )
        self.listing.setCurrentCell(0, 0) if records else self.select(-1)

    def select(self, n, *_):
        self.record = r = self.listing.data_at(n)
        self.load.setEnabled(False)
        self.forget.setEnabled(bool(r))
        self.copy.setEnabled(False)
        self.full.clear()
        self.header.setText(r.name if r else tr("没有可用记录。"))
        self.diff.clear()
        if not r:
            return
        try:
            self.data = self.studio.history.read(r)
            self.full.setPlainText(self.data[1])
            self.copy.setEnabled(True)
            ed = next((e for e in self.studio.all_editors() if e.path == r.path), None)
            if not r.path.is_file():
                self.diff.setPlainText(tr("原文件当前不可用，请用“导出副本”恢复到新文件。"))
                return
            self.observed = ed.toPlainText() if ed else Document.load(r.path).text
            self.diff.setPlainText(preview_diff(self.observed, self.data[1]))
            self.load.setEnabled(self.observed != self.data[1] and not (ed and ed.document().isModified()))
            if ed and ed.document().isModified():
                self.header.setText(r.name + tr("    ·    此文件在编辑器中已有未保存的修改。"))
        except HISTORY_ERRORS as exc:
            self.diff.setPlainText(tr("读取记录或磁盘文件失败。") + str(exc))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, tr("将记录导出为新的 UTF-8 文件"), str(self.record.path))
        if not path:
            return
        try:
            with Path(path).open("x", encoding="utf-8", newline="\n") as f:
                f.write(self.data[1])
            self.header.setText(tr("已导出至 {0}", path))
        except FileExistsError:
            self.header.setText(tr("请使用新的文件名，原文件将保留。"))
        except OSError as exc:
            self.header.setText(str(exc))

    def remove(self):
        if (
            QMessageBox.question(
                self,
                tr("删除本地记录"),
                tr("确认删除所选的本地记录？源文件保持不变。\n{0}", self.record.name),
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            != QMessageBox.Yes
        ):
            return
        try:
            self.studio.history.forget(self.record)
            self.refresh()
        except HISTORY_ERRORS as exc:
            self.header.setText(str(exc))

    def accept(self):
        if self.record and self.load.isEnabled():
            self.chosen = self.record
            super().accept()


def _open_history():
    """Build the local store and claim this session before it can write a draft."""
    owner = uuid4().hex
    history = History(owner)
    try:
        lock = QLockFile(str(history.home / (owner + ".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise OSError(tr("无法取得草稿会话锁。"))
        return history, lock
    except Exception:
        history.close()
        raise


class HistoryActions:
    def init_history(self):
        self._history = None
        self.lock = None
        self.history_error = ""
        self.keep_history = self.state.get("keep_history", True)
        self.keep_drafts = self.state.get("keep_drafts", True)
        self.pending_drafts = set()
        self.history_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vs-draft")
        self.history_open = self.history_pool.submit(_open_history)
        self.history_check = QTimer(self)
        self.history_check.setInterval(65)
        self.history_check.timeout.connect(self.check_history)
        self.recent_task = None
        self.recent_pending = False
        self.recent_check = QTimer(self)
        self.recent_check.setInterval(125)
        self.recent_check.timeout.connect(self.recent_finished)
        self.draft_task = None
        self.draft_check = QTimer(self)
        self.draft_check.timeout.connect(self.draft_finished)
        self.draft_timer = QTimer(self)
        self.draft_timer.setSingleShot(True)
        self.draft_timer.timeout.connect(lambda: self.sync_drafts(False))
        self.force_timer = QTimer(self)
        self.force_timer.setSingleShot(True)
        self.force_timer.timeout.connect(lambda: self.sync_drafts(False))

    def check_history(self, wait=False):
        # The editor can accept input while the database and lock are opening.
        # Explicit save, recovery and teardown join that same operation.
        task = self.history_open
        if task is None:
            return
        if not wait and not task.done():
            self.recovery_badge.hide()
            if not self.history_check.isActive():
                self.history_check.start()
            return
        self.history_check.stop()
        self.history_open = None
        try:
            self._history, self.lock = task.result()
        except HISTORY_ERRORS as exc:
            self.history_error = str(exc)
        self.update_recovery()

    @property
    def history(self):
        if self.history_open is not None:
            self.check_history(wait=True)
        return self._history

    def queue_recent(self):
        # File replacement and disk flush can block for seconds on a busy disk.
        # The worker receives only plain data. Keep at most one newer request.
        if self.recent_task is not None:
            self.recent_pending = True
            return
        self.recent_task = self.history_pool.submit(save_json, self.state_path, deepcopy(self.state))
        self.recent_check.start()

    def recent_finished(self, wait=False):
        task = self.recent_task
        if task is None or (not wait and not task.done()):
            return
        self.recent_check.stop()
        self.recent_task = None
        try:
            task.result()
        except OSError as exc:
            self.results.console.log(tr("记录最近工程失败  ") + str(exc))
        pending, self.recent_pending = self.recent_pending, False
        if pending and not wait:
            self.queue_recent()

    def save_session(self):
        # Preferences and shutdown must win over every older background write.
        self.recent_finished(wait=True)
        save_json(self.state_path, self.state)

    def recoverable(self):
        found = {}
        result = []
        for r in self.history.records(drafts=True):
            if r.owner not in found:
                if not re.fullmatch("[0-9a-f]{32}", r.owner):
                    continue
                lock = QLockFile(str(self.history.home / (r.owner + ".lock")))
                lock.setStaleLockTime(0)
                found[r.owner] = lock.tryLock(0)
                if found[r.owner]:
                    lock.unlock()
            if found[r.owner]:
                result.append(r)
        return result

    def update_recovery(self, error=""):
        if error:
            self.history_error = str(error)
        if not self.history_error and self.history:
            try:
                count = len(self.recoverable())
                self.recovery_badge.setVisible(bool(count))
                self.recovery_badge.setText(tr(" 草稿恢复  {0}", count))
                self.recovery_badge.setToolTip(tr("上次会话有未保存的草稿，点击查看和恢复。"))
                return
            except HISTORY_ERRORS as exc:
                self.history_error = str(exc)
        self.recovery_badge.setText(tr(" 草稿保存异常"))
        self.recovery_badge.setToolTip(self.history_error)
        self.recovery_badge.show()

    def queue_draft(self, ed):
        if (self.history_open is not None or self._history) and self.keep_drafts and self.project and self.group_of(ed):
            self.pending_drafts.add(ed.path)
            self.draft_timer.start(1200)
            if not self.force_timer.isActive():
                self.force_timer.start(8000)

    def draft_finished(self, wait=False):
        if not self.draft_task:
            return
        if not wait and not self.draft_task.done():
            return
        self.draft_check.stop()
        try:
            self.draft_task.result()
        except HISTORY_ERRORS as exc:
            self.update_recovery(exc)
        else:
            if self.history_error:
                self.history_error = ""
                self.update_recovery()
        finally:
            self.draft_task = None

    def sync_drafts(self, wait=True):
        self.draft_timer.stop()
        self.force_timer.stop()
        self.draft_finished(wait)
        if self.draft_task:
            self.force_timer.start(300)
            return
        if not self.keep_drafts or not self.pending_drafts:
            return
        if not wait and self.history_open is not None and not self.history_open.done():
            self.force_timer.start(300)
            return
        h = self.history
        if not h:
            return
        location = self.project.location
        snapshots = []
        for e in self.all_editors():
            if e.path not in self.pending_drafts:
                continue
            c = e.textCursor()
            snapshots.append(
                (
                    copy(e.source),
                    e.toPlainText() if e.document().isModified() else None,
                    c.blockNumber() + 1,
                    c.positionInBlock() + 1,
                )
            )
            self.pending_drafts.discard(e.path)

        def write():
            for source, text, line, col in snapshots:
                if text is None:
                    h.end(source.path)
                else:
                    h.draft(location, source, text, line, col)

        self.draft_task = self.history_pool.submit(write)
        if wait:
            self.draft_finished(True)
        else:
            self.draft_check.start(180)

    def discard_draft(self, path=None):
        self.draft_finished(True)
        if path is None:
            self.pending_drafts.clear()
            self.draft_timer.stop()
            self.force_timer.stop()
        else:
            self.pending_drafts.discard(path)
        if self.history:
            try:
                self.history.end(path)
            except HISTORY_ERRORS as exc:
                self.update_recovery(exc)

    def before_write(self, doc, reason=tr("保存前")):
        if self.history and self.keep_history:
            try:
                self.history.remember(self.project.location, doc.path, doc.text, reason)
            except HISTORY_ERRORS as exc:
                self.update_recovery(exc)
                return (
                    QMessageBox.question(
                        self,
                        tr("记录本地版本失败"),
                        tr("{0}\n本次跳过历史记录并保存？", exc),
                        QMessageBox.Yes | QMessageBox.Cancel,
                        QMessageBox.Cancel,
                    )
                    == QMessageBox.Yes
                )
        return True

    def local_settings(self):
        dialog = QDialog(self)
        body = setup_dialog(dialog, tr("草稿与本地历史"), 585, 350)
        drafts = QCheckBox(tr("自动保留未保存的草稿"))
        drafts.setChecked(self.keep_drafts)
        saved = QCheckBox(tr("记录保存前的文件内容"))
        saved.setChecked(self.keep_history)
        body.addWidget(drafts)
        body.addWidget(
            label(
                tr("停笔约 1.2 秒写入，持续编辑约每 8 秒记录。保存或主动放弃后清除当前草稿。"),
                MUTED,
                12,
            )
        )
        body.addWidget(saved)
        note = label(
            tr(
                "每个文件保留最近 32 份保存前文本，所有历史正文压缩后合计不超过 128 MiB。未恢复草稿独立保留。记录含源码和路径，按当前用户存放在本机，未额外加密。关闭自动记录会清除本窗口的活动草稿，保留历史和其他会话的草稿。"
            ),
            MUTED,
            12,
        )
        note.setWordWrap(True)
        body.addWidget(note)
        loc = label(
            str(self.history.path) if self.history else self.history_error,
            CYAN if self.history else RED,
            12,
        )
        loc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        loc.setWordWrap(True)
        body.addWidget(loc)
        body.addStretch()
        foot = row(spacing=8)

        def clear():
            if (
                QMessageBox.question(
                    dialog,
                    tr("清除本地历史"),
                    tr("确认清除所有工程保存前的本地历史？\n保留源文件和未恢复草稿。此操作无法撤销。"),
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                == QMessageBox.Yes
            ):
                try:
                    self.history.clear_versions()
                    loc.setText(tr("已清除本地历史。"))
                except HISTORY_ERRORS as exc:
                    loc.setText(str(exc))

        clear_btn = button(tr("清除已保存的本地历史…"), clear, "danger")
        clear_btn.setEnabled(bool(self.history))
        foot.addWidget(clear_btn)
        foot.addStretch()
        foot.addWidget(button(tr("取消"), dialog.reject))
        foot.addWidget(button(tr("保存设置"), dialog.accept, "primary"))
        body.addLayout(foot)
        if dialog.exec_():
            self.keep_drafts, self.keep_history = drafts.isChecked(), saved.isChecked()
            self.state.update(keep_drafts=self.keep_drafts, keep_history=self.keep_history)
            try:
                self.save_session()
            except OSError as exc:
                self.warn(str(exc))
            if not self.keep_drafts:
                self.discard_draft()
            else:
                for e in self.all_editors():
                    if e.document().isModified():
                        self.queue_draft(e)

    def restore_history(self, drafts=False):
        if not self.history:
            self.warn(tr("本地历史不可用。\n") + self.history_error)
            return
        if self.loading or not self.project or (not drafts and not self.current()):
            self.say(tr("请先打开文件。"))
            return
        try:
            self.check_external()
            dlg = VersionDialog(self, drafts)
            accepted = dlg.exec_()
            self.update_recovery()
            if not accepted or not dlg.chosen:
                return
            r = dlg.chosen
            base, text = dlg.data
            ed = self.open_file(r.path)
            if (
                not ed
                or ed.document().isModified()
                or ed.toPlainText() != dlg.observed
                or ed.source.changed()
            ):
                self.warn(tr("当前内容已变动，请重新查看记录。"))
                return
            if base is not None and base != dlg.observed:
                merge = MergeDialog(self, ed.path.name, base, text, dlg.observed, recovering=True)
                if not merge.exec_():
                    return
                text = merge.output
            if sip.isdeleted(ed) or ed.toPlainText() != dlg.observed or ed.source.changed():
                self.warn(tr("合并期间文件有变化，请重新查看记录。"))
                return
            restore_buffer(ed, text, r.line, r.column)
            if drafts and self.keep_drafts and text != dlg.observed:
                self.queue_draft(ed)
                self.sync_drafts()
                if ed.path not in self.pending_drafts and not self.history_error:
                    self.history.forget(r)
            self.update_recovery()
            self.say(tr("已载入本地记录，原文件尚未修改。Ctrl+Z 可撤销，Ctrl+S 保存。"))
        except HISTORY_ERRORS as exc:
            self.warn(str(exc))

    def merge_disk(self, ed, save=False):
        if not ed or not ed.source.changed():
            self.say(tr("磁盘文件没有变化。"))
            return False
        if not ed.path.is_file():
            if (
                QMessageBox.question(
                    self,
                    tr("文件已移走"),
                    tr("原文件已删除或移走。将编辑器内容另存为新文件？"),
                    QMessageBox.Save | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                == QMessageBox.Save
            ):
                return self.save_as(ed)
            return False
        try:
            disk = Document.load(ed.path)
        except (OSError, ValueError) as exc:
            self.warn(tr("不能读取磁盘版本，已保留当前编辑。可另存副本。\n") + str(exc))
            return False
        observed = ed.toPlainText()
        dialog = MergeDialog(self, ed.path.name, ed.source.text, observed, disk.text, save=save)
        if not dialog.exec_():
            return self.save_as(ed) if dialog.redirect else False
        if disk.changed() or ed.toPlainText() != observed:
            self.warn(tr("处理期间磁盘或编辑器内容已变化，请重新合并。"))
            return False
        if dialog.output != observed and not self.before_write(
            Document(ed.path, observed, ed.source.encoding, ed.source.eol, ""), tr("合并前")
        ):
            return False
        cursor = ed.textCursor()
        line, col = cursor.blockNumber() + 1, cursor.positionInBlock() + 1
        ed.source = disk
        ed.has_conflict = False
        self.disk_badge.hide()
        ed.setPlainText(disk.text)
        restore_buffer(ed, dialog.output, line, col)
        self.inspect_now(ed)
        self.cursor_changed()
        if ed.document().isModified():
            self.queue_draft(ed)
            self.sync_drafts()
        else:
            self.discard_draft(ed.path)
        if save:
            return self.save(ed)
        self.say(tr("已合并到编辑器，原磁盘版本可用 Ctrl+Z 找回。"))
        return True
