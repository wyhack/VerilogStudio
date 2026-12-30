"""Visible context and explicit local conversation excerpts, independent of the selected AI API."""

from __future__ import annotations

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtGui import QFont, QTextCursor
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QWidget,
)

from ..ai import ACTIONS
from ..context import (
    MAX_ATTACHMENTS,
    MAX_KEEP,
    MAX_REQUEST,
    Clip,
    Conversation,
    Quote,
    Sources,
    attach_text,
    scope_identity,
)
from ..i18n import tr
from ..project import natural
from .common import Table, buttons, setup_dialog
from .excerpt import SourceExcerpt
from .history import code_view
from .theme import CYAN, GOLD, MUTED, RED, TEXT, button, column, label, row, tool


class FileContextDialog(QDialog):
    def __init__(self, parent, sources, index, initial=(), current=None):
        super().__init__(parent)
        self.sources = sources
        self.chosen = list(initial)
        self.source = None
        self.path = None
        self.current = current
        self.catalog = []
        for path in sorted(
            sources.allowed,
            key=lambda p: (p != current, p not in sources.overlays, natural(sources.project.rel(p))),
        ):
            text = sources.project.rel(path)
            index_entry = index.files.get(path) if index else None
            units = ", ".join(m.name for m in index_entry.modules) if index_entry else ""
            ed = sources.overlays.get(path)
            state = tr("已修改") if ed and ed.document().isModified() else tr("编辑中") if ed else ""
            self.catalog.append((path, text, state, (text + " " + units + " " + state).casefold(), units))
        box = setup_dialog(self, tr("添加工程源码或约束"), 960, 685)
        bar = row(spacing=10)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("筛选文件名、目录、模块名"))
        bar.addWidget(self.search, 1)
        self.opened = QCheckBox(tr("只看已打开"))
        bar.addWidget(self.opened)
        self.count = label("", MUTED, 12)
        bar.addWidget(self.count)
        box.addLayout(bar)
        split = QSplitter()
        self.files = QListWidget()
        self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.files.setUniformItemSizes(True)
        self.files.setMinimumWidth(180)
        split.addWidget(self.files)
        block = QWidget()
        layout = column(block, (9, 0, 0, 0), 7)
        self.filename = label("", CYAN, 13)
        self.filename.setTextFormat(Qt.PlainText)
        layout.addWidget(self.filename)
        self.code = SourceExcerpt()
        self.code.setMinimumHeight(114)
        self.code.setLineWrapMode(QPlainTextEdit.NoWrap)
        layout.addWidget(self.code, 1)
        controls = row(spacing=7)
        self.first = QSpinBox()
        self.last = QSpinBox()
        for box0 in (self.first, self.last):
            box0.valueChanged.connect(lambda *_: self.code.mark(self.first.value(), self.last.value()))
            box0.editingFinished.connect(lambda w=box0: self.code.focus_line(w.value()))
        for field in (self.first, self.last):
            field.setMinimumWidth(83)
        controls.addWidget(label(tr("行"), MUTED))
        controls.addWidget(self.first)
        controls.addWidget(label(tr("至"), MUTED))
        controls.addWidget(self.last)
        self.all = button(tr("全文"), self.use_all)
        self.selection = button(tr("用选区"), self.use_selection)
        self.add = button(tr("加入片段"), self.include, "", "add")
        controls.addWidget(self.all)
        controls.addWidget(self.selection)
        controls.addStretch()
        controls.addWidget(self.add)
        layout.addLayout(controls)
        split.addWidget(block)
        split.setSizes([284, 640])
        box.addWidget(split, 3)
        sub = row(spacing=8)
        self.caption = label("", TEXT, 13, QFont.DemiBold)
        sub.addWidget(self.caption, 1)
        self.remove = button(tr("移除选中"), self.drop)
        self.wipe = button(tr("全部移除"), self.clear)
        sub.addWidget(self.remove)
        sub.addWidget(self.wipe)
        box.addLayout(sub)
        self.table = Table([tr("行范围"), tr("字符数"), tr("来源"), tr("工程相对路径")], [125, 91, 121])
        self.table.setMinimumHeight(69)
        box.addWidget(self.table, 1)
        self.hint = label("", MUTED, 12)
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        box.addLayout(buttons(self, tr("确定选择")))
        self.search.textChanged.connect(self.filter)
        self.opened.toggled.connect(self.filter)
        self.files.currentItemChanged.connect(self.pick)
        self.table.itemSelectionChanged.connect(self.changed)
        self.table.cellDoubleClicked.connect(self.show_clip)
        self.code.selectionChanged.connect(
            lambda: self.selection.setEnabled(bool(self.source and self.code.textCursor().hasSelection()))
        )
        self.filter()
        self.refresh()

    def message(self, msg, color=MUTED):
        self.hint.setStyleSheet(f"color:{color}")
        self.hint.setText(str(msg))

    def filter(self, *_):
        q = self.search.text().strip().casefold()
        opened = self.opened.isChecked()
        with QSignalBlocker(self.files):
            self.files.clear()
            total = 0
            for path, name, state, key, units in self.catalog:
                if q not in key or (opened and path not in self.sources.overlays):
                    continue
                total += 1
                if total > 1600:
                    continue
                item = QListWidgetItem((state + "   " if state else "") + name)
                item.setToolTip(name + "\n" + units)
                item.setData(Qt.UserRole, path)
                self.files.addItem(item)
        self.count.setText((tr("前 1600 / {0}", total) if total > 1600 else str(total)) + tr(" 个文件"))
        if self.files.count():
            self.files.setCurrentRow(0)
        else:
            self.pick(None)

    def pick(self, item, *_):
        self.path = self.source = None
        self.selection.setEnabled(False)
        self.code.clear()
        self.filename.setText(tr("没有匹配的源码"))
        if item:
            try:
                p = item.data(Qt.UserRole)
                self.source, dirty = self.sources.source(p)
                self.path = p
                self.code.load(self.source, p.suffix.lower())
                desc = (
                    p.name
                    + tr("    ·    {0:,} 行", self.code.blockCount())
                    + (tr("    ·    包含未保存修改") if dirty else "")
                )
                self.filename.setText(self.filename.fontMetrics().elidedText(desc, Qt.ElideMiddle, 480))
                self.filename.setToolTip(desc)
                self.use_all()
            except (ValueError, OSError) as exc:
                self.filename.setText(tr("当前文件无法预览"))
                self.message(exc, RED)
        for w in (self.first, self.last, self.add, self.all):
            w.setEnabled(self.path is not None)

    def use_all(self):
        n = self.code.blockCount()
        for w in (self.first, self.last):
            w.setRange(1, n)
        self.first.setValue(1)
        self.last.setValue(n)
        self.code.mark(1, n)

    def use_selection(self):
        cur = self.code.textCursor()
        if cur.hasSelection():
            doc = self.code.document()
            self.first.setValue(doc.findBlock(cur.selectionStart()).blockNumber() + 1)
            self.last.setValue(doc.findBlock(cur.selectionEnd() - 1).blockNumber() + 1)

    def include(self):
        if not self.path:
            return
        end = (
            self.last.value()
            if self.last.value() != self.code.blockCount() or self.first.value() != 1
            else None
        )
        clip = Clip(self.path, self.first.value(), end)
        try:
            self.sources.resolve(self.chosen + [clip])
            self.chosen.append(clip)
            self.refresh()
            self.table.selectRow(len(self.chosen) - 1)
        except (ValueError, OSError) as exc:
            self.message(exc, RED)

    def refresh(self):
        self.table.setRowCount(0)
        size = 0
        invalid = 0
        for clip in self.chosen:
            try:
                piece = self.sources.get(clip)
                size += len(piece.block())
                self.table.add(
                    [
                        tr("全文") if clip.last is None else f"{clip.first}～{piece.stop}",
                        f"{len(piece.text):,}",
                        tr("未保存") if piece.dirty else tr("工程"),
                        piece.name,
                    ],
                    clip,
                    GOLD if piece.dirty else CYAN,
                )
            except (OSError, ValueError):
                self.table.add([tr("已失效"), "—", tr("请移除"), clip.path.name], clip, RED)
                invalid += 1
        self.changed()
        self.caption.setText(
            tr(
                "已选 {0} / {1} 个片段    ·    {2:,} 字符（含文件信息）",
                len(self.chosen),
                MAX_ATTACHMENTS,
                size,
            )
        )
        if invalid:
            self.message(tr("存在无法读取的片段，请先移除并重新选择。"), RED)
        else:
            self.message(
                tr(
                    "只会加入下表列出的范围。使用预览时的编辑器内容，未保存的改动也会附带。确认选择后仍须预览并手动发送。"
                )
            )

    def changed(self):
        self.remove.setEnabled(self.table.currentRow() >= 0)
        self.wipe.setEnabled(bool(self.chosen))

    def show_clip(self, n, _):
        clip = self.chosen[n]
        self.opened.setChecked(False)
        self.search.setText(self.sources.project.rel(clip.path))
        for i in range(self.files.count()):
            if self.files.item(i).data(Qt.UserRole) == clip.path:
                self.files.setCurrentRow(i)
                if self.path != clip.path:
                    return
                self.first.setValue(clip.first)
                self.last.setValue(clip.last or self.code.blockCount())
                doc = self.code.document()
                a = doc.findBlockByNumber(self.first.value() - 1)
                b = doc.findBlockByNumber(self.last.value() - 1)
                cur = QTextCursor(doc)
                cur.setPosition(a.position())
                cur.setPosition(b.position() + b.length() - 1, QTextCursor.KeepAnchor)
                self.code.setTextCursor(cur)
                self.code.ensureCursorVisible()
                return

    def drop(self):
        n = self.table.currentRow()
        if 0 <= n < len(self.chosen):
            self.chosen.pop(n)
            self.refresh()
            if self.chosen:
                self.table.selectRow(min(n, len(self.chosen) - 1))

    def clear(self):
        self.chosen.clear()
        self.refresh()

    def accept(self):
        try:
            self.sources.resolve(self.chosen)
        except (ValueError, OSError) as exc:
            self.message(exc, RED)
            return
        super().accept()


class Dialogue(QDialog):
    def __init__(self, parent, log, selection):
        super().__init__(parent)
        self.log = log
        self.selected = ()
        box = setup_dialog(self, tr("本机会话与追问"), 945, 602)
        note = label(
            tr(
                "勾选需要引用的轮次。仅引用可见的请求正文和回答，按先后顺序插入下一次可编辑预览。引用不含服务端的隐藏状态。"
            ),
            MUTED,
            13,
        )
        note.setWordWrap(True)
        box.addWidget(note)
        split = QSplitter()
        self.list = QListWidget()
        self.list.setMinimumWidth(196)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.ElideRight)
        for t in log.items:
            title = tr("#{0}   {1}    ·    {2:,} 字符", t.number, ACTIONS[t.mode], t.size)
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, t.number)
            item.setCheckState(Qt.Checked if t.number in selection else Qt.Unchecked)
            item.setToolTip(title + "\n" + t.model)
            self.list.addItem(item)
        split.addWidget(self.list)
        self.tabs = QTabWidget()
        self.response = code_view()
        self.request = code_view()
        self.tabs.addTab(self.response, tr("模型回答"))
        self.tabs.addTab(self.request, tr("请求正文"))
        split.addWidget(self.tabs)
        split.setSizes([243, 665])
        box.addWidget(split, 1)
        note = label(
            tr(
                "本机内存至多保留 {0} 轮、24 万字符。切换工程、服务地址、模型或密钥会清空。会话记录不写入本地文件，已发送内容由所选服务处理。",
                MAX_KEEP,
            ),
            MUTED,
            12,
        )
        note.setWordWrap(True)
        box.addWidget(note)
        self.hint = label("", CYAN, 13)
        self.hint.setWordWrap(True)
        box.addWidget(self.hint)
        foot = row(spacing=8)
        foot.addWidget(button(tr("取消勾选"), lambda: self.select(())))
        self.link = button(tr("勾选此轮及前文"), self.ancestors)
        self.link.setEnabled(bool(log.items))
        foot.addWidget(self.link)
        foot.addStretch()
        foot.addWidget(button(tr("取消"), self.reject))
        self.apply = button(tr("应用到下次预览"), self.accept, "primary")
        foot.addWidget(self.apply)
        box.addLayout(foot)
        self.list.currentRowChanged.connect(self.show_item)
        self.list.itemChanged.connect(self.summary)
        self.list.setCurrentRow(len(log.items) - 1)
        self.summary()

    def show_item(self, n):
        if 0 <= n < len(self.log.items):
            t = self.log.items[n]
            self.response.setPlainText(t.response)
            self.request.setPlainText(t.request)

    def ancestors(self):
        n = self.list.currentRow()
        if 0 <= n < len(self.log.items):
            self.select(self.log.follow(self.log.items[n]))

    def select(self, numbers):
        with QSignalBlocker(self.list):
            for i in range(self.list.count()):
                item = self.list.item(i)
                item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in numbers else Qt.Unchecked)
        self.summary()

    def summary(self, *_):
        self.selected = tuple(
            self.list.item(i).data(Qt.UserRole)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.Checked
        )
        try:
            value = self.log.quote(self.selected)
            self.hint.setText(
                tr(
                    "已选 {0} 轮    ·    {1:,} 字符    ·    剩余 {2:,} 字符可用于正文",
                    len(value.numbers),
                    len(value.text),
                    MAX_REQUEST - len(value.text),
                )
            )
            self.apply.setEnabled(True)
        except ValueError as exc:
            self.apply.setEnabled(False)
            self.hint.setText(str(exc))


class ContextControls:
    """The visible editor is the entire user message. Nothing is appended at send time."""

    def init_context(self, layout, workspace):
        self.workspace_info = workspace or (lambda: (None, (), None))
        self.dialogue = Conversation()
        self.ident = None
        self.quoting = ()
        self.clips = ()
        self.last_turn = None
        self.pending = None
        bar = row(spacing=5)
        self.files_btn = button(tr("选文件"), self.choose_files)
        self.files_btn.setToolTip(tr("从工程中选择源码或约束，可指定行范围。仅加入下次手动预览。"))
        self.past_btn = button(tr("会话"), self.choose_turns)
        self.past_btn.setToolTip(tr("查看当前本机会话，挑选要引用的问答。"))
        self.follow_btn = button(tr("追问"), self.follow_answer)
        self.follow_btn.setToolTip(tr("引用最近一次完整请求、可见回答及其前文，不自动附加当前选区。"))
        self.clear_btn = tool(
            "close", tr("清空本机会话、附件、问题和预览"), self.clear_dialogue, side=25, size=14
        )
        self.raw_btn = tool(
            "code", tr("查看本次 API 请求正文，不含认证信息"), self.raw_payload, side=25, size=15
        )
        for btn in (self.files_btn, self.past_btn, self.follow_btn):
            bar.addWidget(btn, 1)
        bar.addWidget(self.raw_btn)
        bar.addWidget(self.clear_btn)
        layout.addLayout(bar)
        self.context_widgets = (self.files_btn, self.past_btn, self.follow_btn, self.raw_btn, self.clear_btn)
        self.buttons_state()

    def buttons_state(self):
        n = len(self.clips)
        self.files_btn.setText(tr("文件 {0}", n) if n else tr("选文件"))
        self.past_btn.setText(
            tr("引用 {0}", len(self.quoting)) if self.quoting else tr("会话 {0}", len(self.dialogue.items))
        )
        self.follow_btn.setEnabled(bool(self.last_turn) and not self.job)
        self.raw_btn.setEnabled(bool(self.draft) and not self.job)

    def clear_context(self):
        self.dialogue.clear()
        self.pending = self.last_turn = None
        self.clips = self.quoting = ()
        self.ident = None
        self.buttons_state()

    def clear_dialogue(self):
        if self.job:
            return
        self.reset()
        self.include_log.setChecked(False)
        self.include_dut.setChecked(False)
        self.tabs.setCurrentIndex(0)
        self.notify(tr("已清空当前本机会话、问题、预览和文件选择。"))

    def check_scope(self):
        key = scope_identity(self.workspace_info()[0], self.profiles.current())
        if self.ident is None:
            self.ident = key
        if self.ident == key:
            return True
        sensitive = bool(
            self.dialogue.items or self.clips or self.quoting or self.draft or self.output.toPlainText()
        )
        self.clear_context()
        self.ident = key
        if sensitive:
            self.output.clear()
            self.question.clear()
            self.include_log.setChecked(False)
            self.include_dut.setChecked(False)
            self.invalidate()
            self.notify(tr("工程、模型或 API 设置已切换，已清空上次会话与预览。"))
        return not sensitive

    def resolve_files(self, clips):
        if not clips:
            return ()
        project, editors, _ = self.workspace_info()
        if not project:
            raise ValueError(tr("工程已关闭，请重新选择文件。"))
        return Sources(project, editors).resolve(clips)

    def choose_files(self):
        if self.job:
            return
        self.check_scope()
        p, eds, index = self.workspace_info()
        if not p:
            self.notify(tr("请先打开工程。"))
            return
        e = self.current()
        dialog = FileContextDialog(self.window(), Sources(p, eds), index, self.clips, e.path if e else None)
        if dialog.exec_() and self.check_scope():
            self.clips = tuple(dialog.chosen)
            self.invalidate()
            self.tabs.setCurrentIndex(0)
            self.notify(tr("已选择 {0} 个片段。点“预览上下文”核对本次发送内容。", len(self.clips)))
        dialog.deleteLater()

    def choose_turns(self):
        if self.job:
            return
        self.check_scope()
        d = Dialogue(self.window(), self.dialogue, self.quoting)
        if d.exec_() and self.check_scope():
            self.quoting = d.selected
            self.invalidate()
            self.tabs.setCurrentIndex(0)
            self.notify(tr("准备引用 {0} 轮对话。发送前可直接删改预览中的内容。", len(self.quoting)))
        d.deleteLater()

    def follow_answer(self):
        if self.job or not self.check_scope():
            return
        try:
            chain = self.dialogue.follow(self.last_turn)
            self.dialogue.quote(chain)
        except ValueError as exc:
            self.notify(str(exc))
            return
        self.clips = ()
        self.quoting = chain
        self.mode.setCurrentIndex(self.mode.findData("ask"))
        self.include_log.setChecked(False)
        self.include_dut.setChecked(False)
        self.question.clear()
        self.invalidate()
        self.tabs.setCurrentIndex(1)
        self.notify(tr("追问将引用 {0} 轮可见内容，不带当前选区。请写下问题再预览。", len(chain)))
        self.question.setFocus()

    def compose(self, content, enabled=True):
        attachments = self.resolve_files(self.clips) if enabled else ()
        quote = self.dialogue.quote(self.quoting) if enabled else Quote()
        body = quote.text + attach_text(content, attachments)
        if len(body) > MAX_REQUEST:
            raise ValueError(
                tr("正文、引用和附件共 {0:,} 字符，超过 60,000。请减少引用或缩小文件范围。", len(body))
            )
        return body, quote, attachments

    def preview_meta(self):
        if not self.draft or self.job:
            return
        size = len(self.request.toPlainText())
        self.tabs.setTabText(0, tr("预览 {0:,}", size))
        self.tabs.setTabToolTip(0, tr("当前正文字符数，不含编码规则。发送前可直接编辑。"))
        self.buttons_state()

    def raw_payload(self):
        if self.job or not self.draft or not self.check_scope():
            return
        import json

        from ..ai import ApiError, payload

        try:
            p = self.profiles.current()
            base = p.endpoint()
            content = self.request.toPlainText()
            self.check_prompt(content)
            data = payload(p, content)
        except (ApiError, ValueError) as exc:
            self.notify(exc)
            return
        d = QDialog(self.window())
        area = setup_dialog(d, tr("API 请求正文预览"), 860, 608)
        line = label("", CYAN)
        line.setTextFormat(Qt.PlainText)
        line.setWordWrap(True)
        line.setText(tr("{0}    ·    {1}    ·    {2:,} 字符", base, p.protocol, len(content)))
        area.addWidget(line)
        tabs = QTabWidget()
        for title, raw in (
            (tr("用户正文"), content),
            (tr("完整 JSON"), json.dumps(data, ensure_ascii=False, indent=2)),
        ):
            text = code_view()
            text.setLineWrapMode(QPlainTextEdit.WidgetWidth)
            text.setPlainText(raw)
            tabs.addTab(text, title)
        area.addWidget(tabs, 1)
        end = row(spacing=10)
        end.addWidget(label(tr("仅预览。本窗口不发送请求，认证头始终隐藏。"), MUTED, 12))
        end.addStretch()
        end.addWidget(button(tr("返回编辑"), d.reject, "primary"))
        area.addLayout(end)
        d.exec_()
        d.deleteLater()

    def remember_answer(self, text):
        if not self.pending:
            return
        prompt, model = self.pending
        self.pending = None
        if not self.draft or self.draft.quick:
            return
        self.last_turn = self.dialogue.remember(self.draft.mode, model, prompt, text, self.draft.quote)
        self.quoting = self.clips = ()
        self.buttons_state()

    def init_findings(self):
        self.finding_note = ""
        self.finding_box = QWidget(self)
        view = column(self.finding_box, (3, 6, 3, 4), 7)
        self.findings = Table([tr("级别"), tr("位置")], [60, 200])
        view.addWidget(self.findings, 1)
        self.detail = label("", TEXT, 12)
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail.setWordWrap(True)
        self.detail.setMaximumHeight(68)
        view.addWidget(self.detail)
        self.go = button(tr("跳到建议位置"), self.jump_finding, image="forward")
        view.addWidget(self.go)
        self.findings.itemSelectionChanged.connect(self.finding_selected)
        self.findings.cellDoubleClicked.connect(lambda *_: self.jump_finding())
        self.finding_box.hide()

    def clear_findings(self):
        self.finding_note = ""
        index = self.tabs.indexOf(self.finding_box)
        if index >= 0:
            self.tabs.removeTab(index)
        self.findings.setRowCount(0)
        self.findings.clearContents()
        self.detail.clear()

    def finding_selected(self):
        item = self.findings.data_at()
        self.detail.setText(item.title if item else "")
        self.go.setEnabled(bool(item))

    def show_findings(self, response, prompt, spans):
        from ..findings import findings

        project, _, _ = self.workspace_info()
        results = findings(response, project, spans, prompt)
        if not results:
            return
        self.finding_note = tr("“定位”中有 {0} 条模型建议。", len(results))
        self.tabs.insertTab(2, self.finding_box, tr("定位 {0}", len(results)))
        for entry in results:
            row = self.findings.add(
                [entry.severity, entry.path.name + f":{entry.line}"],
                entry,
                {tr("严重"): RED, tr("重要"): GOLD, tr("建议"): CYAN}[entry.severity],
            )
            self.findings.item(row, 1).setToolTip(project.rel(entry.path) + f":{entry.line}")
        self.findings.selectRow(0)

    def jump_finding(self):
        if self.job or not self.check_scope():
            return
        entry = self.findings.data_at()
        if not entry:
            return
        try:
            project, eds, _ = self.workspace_info()
            if not project:
                raise ValueError(tr("请先打开工程。"))
            dest = entry.resolve(Sources(project, eds))
            self.locate.emit(dest)
        except (ValueError, OSError) as exc:
            self.notify(str(exc))
