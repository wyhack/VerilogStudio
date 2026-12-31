"""Bridge the local Monaco editor to the existing project model and undoable Qt documents."""

from __future__ import annotations

import time
from dataclasses import dataclass
from itertools import islice

from PyQt5 import sip
from PyQt5.QtCore import QEventLoop, QObject, QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QKeySequence, QTextCursor
from PyQt5.QtWidgets import QApplication

from ..i18n import language as ui_language, tr
from ..intellisense import at_cursor, describe_port
from ..project import HEADERS, RTL, VHDL
from .editor import (
    KEYWORDS,
    SNIPPETS,
    TYPES,
    VHDL_KEYS,
    VHDL_TYPES,
    XDC_KEYS,
    insert_source,
)
from .webview import Surface, available

STYLES = dict(
    words=sorted(KEYWORDS),
    types=sorted(TYPES),
    vWords=sorted(VHDL_KEYS),
    vTypes=sorted(VHDL_TYPES),
    xdc=sorted(XDC_KEYS),
)
LOCAL_KEYS = {
    "Ctrl+A",
    "Ctrl+C",
    "Ctrl+X",
    "Ctrl+V",
    "Ctrl+F",
    "Ctrl+H",
    "Ctrl+/",
    "Ctrl+G",
    "F3",
    "Shift+F3",
}
ACTIONS = {
    "find": "actions.find",
    "replace": "editor.action.startFindReplaceAction",
    "next": "editor.action.nextMatchFindAction",
    "previous": "editor.action.previousMatchFindAction",
    "comments": "editor.action.commentLine",
    "suggest": "editor.action.triggerSuggest",
    "fold": "editor.foldAll",
    "unfold": "editor.unfoldAll",
    "commands": "editor.action.quickCommand",
    "all": "editor.action.selectAll",
    "multi": "editor.action.changeAll",
    "copyDown": "editor.action.copyLinesDownAction",
    "addCursor": "editor.action.insertCursorBelow",
}


def language(ed):
    ext = ed.path.suffix.lower()
    if ext in (".sv", ".svh"):
        return "systemverilog"
    if ext in RTL | HEADERS:
        return "verilog"
    if ext in VHDL:
        return "vhdl"
    if ext in (".tcl", ".xdc", ".sdc"):
        return "xdc"
    return "plain"


def _module_hints(index):
    # Only the current project owns this bounded catalog. Never cache a Qt
    # document, its text, or a previous project's completions globally.
    cached = getattr(index, "module_hints", None)
    key = (ui_language(), len(index.modules))
    if cached is not None and cached[0] == key:
        return cached[1]
    hints = []
    for name, item in islice(index.modules.items(), 15501):
        label = tr("{0}    ·    {1} 个端口", item.path.name, len(item.ports))
        hover = "module " + name + " (" + ", ".join(p.name for p in item.ports[:24]) + ");"
        hints.append((name, ("module", "", label), hover))
    if hasattr(index, "module_hints"):
        index.module_hints = key, hints
    return hints


def word_data(editor, index, issues):
    hdl = editor.hdl
    detail = {}
    entries = {}
    if index:
        info = index.files.get(editor.path)
        if info:
            for module in info.modules:
                for name, line in module.symbols.items():
                    if len(entries) >= 12000:
                        break
                    block = editor.document().findBlockByNumber(line - 1)
                    if block.isValid():
                        decl = block.text().strip()[:230]
                        detail[name] = decl
                        entries[name] = ("variable", "", decl)
                for port in module.ports:
                    decl = describe_port(port)
                    detail[port.name] = decl
                    entries[port.name] = ("port", "", decl)
        if editor.indexable:
            for name, value, hover in _module_hints(index):
                if len(entries) > 15500:
                    break
                entries.setdefault(name, value)
                detail.setdefault(name, hover)
    types = VHDL_TYPES if editor.highlighter.vhdl else TYPES
    keys = VHDL_KEYS if editor.highlighter.vhdl else KEYWORDS
    for name in editor.completion_model.stringList():
        if len(entries) > 16000:
            break
        if hdl and name in SNIPPETS:
            raw = SNIPPETS[name].replace("\\", "\\\\").replace("$", "\\$").replace("|", "$0")
            entries[name] = ("snippet", raw, tr("代码片段"))
        elif name in entries:
            continue
        elif name in types:
            entries.setdefault(name, ("type", "", tr("数据类型")))
        elif name in keys or name in XDC_KEYS:
            entries.setdefault(name, ("keyword", "", tr("关键词")))
        else:
            entries.setdefault(name, ("variable", "", tr("工程符号")))
    markers = [
        [
            1 if i.kind == tr("错误") else 2 if i.kind == tr("警告") else 3,
            i.line,
            i.column,
            i.message[:1600],
            i.source,
        ]
        for i in issues
        if i.path == editor.path and i.line > 0
    ]
    return dict(
        completions=[[name, *values] for name, values in entries.items()],
        hover=detail,
        markers=markers[:4000],
    )


def caret(ed):
    c = ed.textCursor()
    return dict(anchor=c.anchor(), position=c.position())


def valid_offset(value, size):
    return type(value) is int and 0 <= value <= size


def validate_edits(changes, size, expected):
    """Monaco emits simultaneous edit ranges in the original UTF-16 coordinate space."""
    if (
        not isinstance(changes, list)
        or not 1 <= len(changes) <= 100000
        or (expected is not None and type(expected) is not int)
    ):
        raise ValueError(tr("无效的编辑批次。"))
    result = []
    total = size
    for item in changes:
        if not isinstance(item, list) or len(item) != 3:
            raise ValueError(tr("缺少替换范围。"))
        a, length, text = item
        if not valid_offset(a, size) or not valid_offset(length, size - a) or not isinstance(text, str):
            raise ValueError(tr("替换范围超出当前文件。"))
        if "\r" in text:
            text = text.replace("\r\n", "\n").replace("\r", "\n")
        total += len(text.encode("utf-16-le")) // 2 - length
        result.append((a, a + length, text))
    result.sort(key=lambda x: (x[0], x[1]), reverse=True)
    if any(b[1] > a[0] for a, b in zip(result, result[1:])) or (expected is not None and expected != total):
        raise ValueError(tr("编辑位置已发生变化。"))
    return result, total


def typing_step(batch):
    # Only consecutive characters of one word can share an undo record. Pasting, replacing
    # a selection and changing multiple cursors always start a new record.
    if len(batch) == 1:
        a, b, part = batch[0]
        if a == b and len(part) == 1 and (part.isalnum() or part in "_$"):
            return a, a + len(part.encode("utf-16-le")) // 2
    return None


def apply_edits(ed, batches, expected, channel=None):
    doc = ed.document()
    size = doc.characterCount() - 1
    if not isinstance(batches, list) or not 0 < len(batches) <= 100000 or type(expected) is not int:
        raise ValueError(tr("无效的输入批次。"))
    batch = []
    for changes in batches:
        steps, size = validate_edits(changes, size, None)
        batch.extend(steps)
        if len(batch) > 100000:
            raise ValueError(tr("一次输入包含过多编辑位置。"))
    if size != expected:
        raise ValueError(tr("编辑位置已变化。预期 {0}，实际 {1}。", expected, size))
    cursor = QTextCursor(doc)
    now = time.monotonic()
    step = typing_step(batch) if channel is not None else None
    previous = channel.typing if channel is not None else None
    if (
        step
        and previous
        and step[0] == previous[0]
        and previous[1] == doc.revision()
        and doc.isModified()
        and now - previous[2] < 1.25
    ):
        cursor.joinPreviousEditBlock()
    else:
        cursor.beginEditBlock()
    try:
        for a, b, text in batch:
            cursor.setPosition(a)
            cursor.setPosition(b, QTextCursor.KeepAnchor)
            insert_source(cursor, text)
    finally:
        cursor.endEditBlock()
    if doc.characterCount() - 1 != expected:
        raise ValueError(tr("输入法字符位置异常。"))
    if channel is not None:
        channel.typing = (step[1], doc.revision(), now) if step else None
    return len(batch)


@dataclass
class Channel:
    editor: object
    epoch: int
    seq: int = 0
    waiting: bool = True
    size: int = 0
    focus: bool = False
    typing: tuple | None = None
    caret_version: int = 0
    metadata: dict | None = None


class WebEditor(QObject):
    """One browser controller per visible editor group. The host owns document lifetimes."""

    def __init__(self, group):
        super().__init__(group)
        self.g = group
        self.main = group.win
        self.page = None
        self.channel = None
        self.epoch = 0
        self.local_quiet_at = 0.0
        self.ready = False
        self.failed = ""
        self.updating = False
        self.incoming = False
        self.dirty = False
        self.pending_focus = False
        self.pending_meta = False
        self.cursor_pending = False
        self.last_snapshot = None
        self.checkpoint = None
        self.serial = 0
        self.verified = False
        self.errors = []
        # Keep one deadline for the current document. Reopening a tab must
        # not leave a backlog of single-shot callbacks for older epochs.
        self.load_timer = QTimer(self)
        self.load_timer.setSingleShot(True)
        self.load_timer.setTimerType(Qt.PreciseTimer)
        self.load_timer.setInterval(15000)
        self.load_timer.timeout.connect(self.check_load)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self.refresh)

    def current(self):
        c = self.channel
        return c.editor if c and not sip.isdeleted(c.editor) and self.g.indexOf(c.editor) >= 0 else None

    def enabled(self):
        return self.main.prefer_monaco and not self.failed and self.main.web_available

    def live(self):
        return bool(
            self.page
            and self.ready
            and self.channel
            and not self.channel.waiting
            and self.current() is self.g.currentWidget()
            and self.current() is not None
        )

    def request(self):
        if self.enabled() and not self.refresh_timer.isActive():
            self.refresh_timer.start(0)

    def start(self, *, preload=False):
        if (
            self.page
            or not self.enabled()
            or (not preload and (not self.g.isVisible() or not self.g.count()))
        ):
            return
        self.page = Surface(self.g)
        ed = self.g.currentWidget()
        if ed is not None:
            self.page.setGeometry(QRect(ed.mapTo(self.g, QPoint(0, 0)), ed.size()))
        self.page.message.connect(self.receive)
        self.page.failed.connect(self.fail)
        self.page.start()

    def stop(self):
        self.refresh_timer.stop()
        if self.checkpoint is not None:
            self.checkpoint.quit()
        self.ready = False
        self.reset_view()
        if self.page is not None:
            target, self.page = self.page, None
            target.shutdown()
            target.deleteLater()
        self.dirty = False
        self.pending_focus = False

    def reset_view(self):
        self.load_timer.stop()
        c = self.channel
        self.channel = None
        if c and not sip.isdeleted(c.editor) and getattr(c.editor, "web", None) is self:
            c.editor.web = None
            c.editor.setUpdatesEnabled(True)
            c.editor._resize()
        if self.page:
            self.page.hide()

    def fail(self, reason):
        if self.failed:
            return
        self.failed = reason[:300]
        self.stop()
        for item in self.g.views():
            item.use_renderer(False)
        self.main.web_status()
        self.main.say(tr("已保留本地内容并切回经典编辑器。") + self.failed)

    def send(self, kind, **data):
        c = self.channel
        if c and self.page and self.current():
            return self.page.send(dict(kind=kind, id=c.editor.view_id, epoch=c.epoch, seq=c.seq, **data))
        return False

    def config(self):
        ed = self.g.currentWidget()
        return dict(
            font=self.main.font_size,
            map=self.main.minimap,
            readOnly=bool(self.main.loading or not ed or ed.isReadOnly()),
        )

    def action(self, name):
        if self.live() and name in ACTIONS:
            self.focus()
            return self.send("action", name=ACTIONS[name])
        return False

    def dispatch(self, ed, key):
        if self.current() is not ed or self.g.currentWidget() is not ed or self.main.loading:
            return
        self.main.activate_group(self.g)
        if key == "escape":
            ed.stopQuick.emit()
        elif key in ("zoomIn", "zoomOut"):
            self.main.set_font_size(self.main.font_size + (1 if key == "zoomIn" else -1))
        elif key == "trace":
            self.main.trace_symbol()
        elif key in ("acceptOffer", "cancelOffer"):
            accept = ed.accept_suggestion
            ed.dismiss_suggestion()
            if accept and key == "acceptOffer":
                accept()
        elif key in ("Ctrl+Tab", "Ctrl+Shift+Tab"):
            self.main.cycle(-1 if "Shift" in key else 1)
        elif key == "Ctrl+Shift+Z":
            ed.redo()
        elif key in self.shortcuts:
            item = self.shortcuts[key]
            if item.isEnabled():
                item.trigger()

    def place(self):
        if self.page is None:
            return
        ed = self.g.currentWidget()
        if not self.live() or not ed or not self.g.isVisible():
            self.page.hide()
            return
        pt = ed.mapTo(self.g, QPoint(0, 0))
        rect = QRect(pt, ed.size())
        if self.page.geometry() != rect:
            self.page.setGeometry(rect)
        if not self.page.isVisible():
            self.page.show()
            self.page.raise_()

    def focus(self):
        if self.live():
            self.place()
            self.page.focus_editor()
            self.send("focus")
        elif self.enabled():
            self.pending_focus = True
            self.request()

    def schedule_meta(self):
        self.pending_meta = True
        self.request()

    def selection(self, ed):
        if self.incoming or self.current() is not ed or not self.ready:
            return
        self.channel.typing = None
        self.channel.caret_version += 1
        self.cursor_pending = True
        self.request()

    def content(self, ed):
        if self.incoming:
            return
        if ed.web_mode and ed.web is None and ed is self.g.currentWidget():
            self.local_quiet_at = time.monotonic() + 0.1
        if self.current() is ed:
            self.dirty = True
            self.request()

    def local_input(self, ed):
        # Keep the native document interactive until the matching open reply.
        # Preedit belongs to Qt's input method and is not committed text yet.
        if not ed.web_mode or ed.web is not None:
            return False
        block = ed.textCursor().block()
        layout = block.layout() if block.isValid() else None
        return bool(
            time.monotonic() < self.local_quiet_at
            or (layout and layout.preeditAreaText())
            or ed.completer.popup().isVisible()
            or ed.suggestion.isVisible()
            or (ed.hasFocus() and QApplication.mouseButtons() & Qt.LeftButton)
        )

    def flush(self):
        """Finish all preceding web edits before saving or replacing this document."""
        page = self.page
        # A shortcut received from the editor is already ordered after its edit messages.
        if not page or page.busy or not self.ready:
            return True
        if self.checkpoint is not None:
            return False
        page.drain()
        if not self.page or not self.ready:
            return False
        c = self.channel
        if not c or not self.current() or c.waiting or self.dirty:
            return True
        self.serial += 1
        self.verified = False
        loop = self.checkpoint = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        try:
            if not self.send("barrier", token=self.serial):
                return False
            timer.start(3500)
            loop.exec_(QEventLoop.ExcludeUserInputEvents)
            return self.verified and self.channel is c
        finally:
            timer.stop()
            self.checkpoint = None
            if (
                self.pending_meta
                or self.cursor_pending
                or self.dirty
                or self.current() is not self.g.currentWidget()
            ):
                self.request()

    def refresh(self):
        if self.checkpoint is not None:
            return
        if not self.enabled() or not self.g.isVisible() or not self.g.currentWidget():
            if self.page:
                self.page.hide()
            return
        if self.page is None:
            self.start()
        if not self.ready or not self.page or self.updating:
            return
        self.updating = True
        try:
            self.page.drain()
            if not self.page or not self.ready:
                return
            ed = self.g.currentWidget()
            if not ed or sip.isdeleted(ed):
                return
            same = ed is self.current()
            if not same or self.dirty:
                if not same:
                    if self.current() and not self.flush():
                        self.main.say(tr("编辑区尚未同步，已暂停切换文件。"))
                        if self.current():
                            self.g.setCurrentWidget(self.current())
                        return
                    if not self.page or ed is not self.g.currentWidget():
                        self.request()
                        return
                    self.reset_view()
                if self.local_input(ed):
                    self.refresh_timer.start(40)
                    return
                self.epoch += 1
                self.dirty = False
                self.pending_meta = False
                self.cursor_pending = False
                self.channel = Channel(
                    ed,
                    self.epoch,
                    size=ed.document().characterCount() - 1,
                    focus=self.pending_focus or ed.hasFocus(),
                )
                self.pending_focus = False
                self.shortcuts = {
                    a.shortcut().toString(QKeySequence.PortableText): a
                    for a in self.main.commands
                    if not a.shortcut().isEmpty()
                }
                names = (set(self.shortcuts) - LOCAL_KEYS) | {"Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+Shift+Z"}
                if not self.page.isVisible():
                    # Size the hidden renderer without covering the editor or stealing focus.
                    self.page.setGeometry(QRect(ed.mapTo(self.g, QPoint()), ed.size()))
                    self.page.bounds(hidden=True)
                metadata = word_data(ed, self.main.index, self.main.issues)
                self.channel.metadata = metadata
                self.load_timer.start()
                self.send(
                    "open",
                    text=ed.toPlainText(),
                    language=language(ed),
                    shortcuts=sorted(names),
                    config=self.config(),
                    bounds=dict(width=ed.width(), height=ed.height()),
                    focus=self.channel.focus and self.page.isVisible(),
                    **caret(ed),
                    **metadata,
                )
            elif self.live():
                if self.pending_meta:
                    self.pending_meta = False
                    metadata = word_data(ed, self.main.index, self.main.issues)
                    if metadata != self.channel.metadata:
                        self.channel.metadata = metadata
                        self.send("meta", **metadata)
                if self.cursor_pending:
                    self.cursor_pending = False
                    self.send("selection", reveal=True, caretVersion=self.channel.caret_version, **caret(ed))
                self.place()
                if self.pending_focus:
                    self.pending_focus = False
                    self.focus()
        finally:
            self.updating = False

    def check_load(self):
        if self.channel and self.channel.waiting:
            self.fail(tr("编辑区打开文件超时。"))

    def receive(self, msg):
        try:
            self.on_message(msg)
        except (
            TypeError,
            ValueError,
            KeyError,
            OverflowError,
            IndexError,
            AttributeError,
            RuntimeError,
        ) as exc:
            self.fail(tr("编辑器消息处理失败。") + str(exc))

    def on_message(self, msg):
        kind = msg.get("kind")
        if kind == "connected":
            self.page.send(dict(kind="init", styles=STYLES))
            return
        if kind == "ready":
            self.ready = True
            self.request()
            return
        if kind == "error":
            info = str(msg.get("message", tr("加载出错")))[:400]
            self.errors.append(info)
            if not self.ready or (self.channel and self.channel.waiting):
                self.fail(info)
            else:
                self.main.say("Monaco  ·  " + info)
            return
        c = self.channel
        ed = self.current()
        if ed is None or msg.get("id") != ed.view_id or msg.get("epoch") != c.epoch:
            return
        if kind == "opened":
            if msg.get("size") != c.size:
                self.fail(tr("收到的源码长度不一致。"))
                return
            self.load_timer.stop()
            if self.dirty or self.local_input(ed) or ed is not self.g.currentWidget():
                # Local input between open and opened wins, including equal-length edits.
                # Leave the old epoch waiting so delayed browser messages are ignored.
                self.dirty = True
                self.request()
                return
            c.waiting = False
            ed.web = self
            ed.setUpdatesEnabled(False)
            self.place()
            self.main.web_status()
            if c.focus and self.g is self.main.editors and (ed.hasFocus() or self.pending_focus):
                self.pending_focus = False
                self.focus()
            if self.cursor_pending or self.pending_meta or self.dirty:
                self.request()
            return
        if kind == "snapshot":
            self.last_snapshot = msg
            return
        if c.waiting:
            return
        seq = msg.get("seq")
        if kind == "lookup":
            job = msg.get("job")
            if type(job) is int:
                result = None
                if c.seq == seq and not self.dirty and not self.main.loading:
                    result = at_cursor(ed, self.main.index, msg.get("offset"))
                self.send("bindings", job=job, result=result)
            return
        if kind == "barrier":
            if self.checkpoint is not None and self.serial == msg.get("token"):
                self.verified = c.seq == seq and msg.get("size") == c.size
                self.checkpoint.quit()
            return
        if kind in ("blur", "command", "cursor"):
            c.typing = None
        if kind == "cursor" and msg.get("caretVersion", 0) != c.caret_version:
            return
        if kind == "edit":
            if c.seq + 1 != seq or self.dirty or ed.isReadOnly() or self.main.loading:
                self.dirty = True
                self.request()
                self.main.say(tr("编辑器内容已更新，请核对刚才的输入。"))
                return
            self.incoming = True
            try:
                apply_edits(ed, msg["batches"], msg["size"], c)
                c.seq = seq
                c.size = msg["size"]
            finally:
                self.incoming = False
            kind = "cursor"
        if kind not in ("cursor", "focus", "blur", "command") or c.seq != seq or self.dirty:
            return
        self.incoming = True
        try:
            a, b = msg.get("anchor"), msg.get("position")
            size = ed.document().characterCount() - 1
            # Focus signals may precede a queued host navigation and carry the previous selection.
            if kind not in ("focus", "blur") and valid_offset(a, size) and valid_offset(b, size):
                cur = ed.textCursor()
                if (cur.anchor(), cur.position()) != (a, b):
                    cur.setPosition(a)
                    cur.setPosition(b, QTextCursor.KeepAnchor)
                    ed.setTextCursor(cur)
            if kind == "focus" and self.g.currentWidget() is ed:
                self.main.activate_group(self.g)
            if (
                kind != "blur"
                and self.g is self.main.editors
                and self.g.currentWidget() is ed
                and msg.get("cursors", 1) > 1
            ):
                self.main.position.setText(tr("{0} 个光标", msg["cursors"]))
        finally:
            self.incoming = False
        if kind == "command":
            self.dispatch(ed, msg.get("name", ""))


def capture_window(window):
    """Composite Windows child surfaces into a Qt capture at the monitor's logical DPI."""
    from PyQt5.QtGui import QPainter

    pixmap = window.grab()
    with_views = []
    for group in window.groups:
        web = group.web
        if web.live() and web.page.isVisible():
            view = web.page
            pixels = view.grab_editor()
            if pixels.isNull():
                raise RuntimeError(tr("编辑器预览抓取失败。"))
            with_views.append((QRect(view.mapTo(window, QPoint()), view.size()), pixels))
    painter = QPainter(pixmap)
    try:
        for rect, pixels in with_views:
            painter.drawImage(rect, pixels)
    finally:
        painter.end()
    return pixmap


class EditorEngine:
    def init_web(self):
        self.web_available = available()
        self.prefer_monaco = self.state.get("editor_engine", "monaco") != "classic"
        for group in self.groups:
            group.web = WebEditor(group)

    def web_status(self):
        if not hasattr(self, "engine_label"):
            return
        web = self.editors.web
        ed = self.current()
        pending = bool(web.enabled() and ed and not web.live())
        writable = pending and not self.loading and not ed.isReadOnly()
        label = "Monaco" if web.live() else tr("经典编辑")
        if pending:
            label = tr("可编辑") if writable else tr("载入编辑器…")
        self.engine_label.setText(label)
        for item in getattr(self, "editor_commands", []):
            item.setEnabled(web.live())
        self.engine_label.setToolTip(
            web.failed
            or (
                tr("可直接输入。Monaco 就绪后会保留当前内容和光标。")
                if writable
                else tr("切换到经典编辑器")
                if web.live()
                else tr("切换到 Monaco")
                if self.web_available
                else tr("当前环境没有可用的 WebView2 编辑组件，已使用经典编辑器。")
            )
        )
        if hasattr(self, "use_web_action"):
            self.use_web_action.setChecked(bool(self.prefer_monaco and self.web_available and not web.failed))

    def switch_engine(self):
        if not self.web_available:
            self.say(tr("当前没有可用的 WebView2 编辑环境。已保留经典编辑器。"))
            self.web_status()
            return
        if not self.flush_editor():
            self.web_status()
            return
        self.prefer_monaco = not self.prefer_monaco or bool(self.editors.web.failed)
        self.state["editor_engine"] = "monaco" if self.prefer_monaco else "classic"
        for group in self.groups:
            group.web.stop()
            group.web.failed = ""
            for item in group.views():
                item.use_renderer(group.web.enabled())
            group.find.hide()
            if group.currentWidget():
                group.currentWidget().search = []
                group.currentWidget().highlight()
            group.web.request()
        self.web_status()
        if self.current():
            self.current().setFocus()

    def flush_editor(self):
        for group in self.groups:
            if not group.web.flush():
                self.say(tr("编辑区尚未完成同步，已取消本次操作。请检查编辑内容后重试。"))
                return False
        return True

    def update_web_config(self):
        for g in self.groups:
            if g.web.live():
                g.web.send("config", config=g.web.config())

    def active_command(self, key, fallback):
        if not self.editors.web.action(key):
            return fallback()

    def web_focus(self, ed):
        group = self.group_of(ed)
        if group is not None and group.currentWidget() is ed:
            group.web.focus()

    def stop_web(self):
        for g in self.groups:
            g.web.stop()
