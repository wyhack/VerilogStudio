"""HDL source editor, gutter, structural folding, snippets and in-document search."""

from __future__ import annotations

import re

from PyQt5.QtCore import QPoint, QStringListModel, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QKeySequence,
    QPainter,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PyQt5.QtWidgets import (
    QCheckBox,
    QCompleter,
    QFrame,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QShortcut,
    QTextEdit,
    QWidget,
)

from ..i18n import tr
from ..project import HEADERS, RTL, VHDL
from ..storage import Document
from .theme import (
    BG,
    DIM,
    GOLD,
    MINT,
    MUTED,
    RED,
    VIOLET,
    button,
    column,
    font,
    icon,
    label,
    row,
    tool,
)

KEYWORDS = set(
    """always always_ff always_comb always_latch initial begin end module endmodule
if else case casex casez endcase default for forever repeat while do generate endgenerate
task endtask function endfunction primitive endprimitive fork join join_any join_none
assign deassign force release return wait disable automatic import export package endpackage
interface endinterface modport typedef enum struct union class endclass extends virtual
assert property endproperty sequence endsequence unique priority inside break continue
posedge negedge or and not xor nor nand xnor buf timeunit timeprecision final specify endspecify
parameter localparam defparam input output inout ref genvar signed unsigned wire reg logic
integer int shortint longint bit byte real time string event tri supply0 supply1 var""".split()
)
TYPES = set(
    """wire reg logic integer int shortint longint bit byte real time string event signed unsigned genvar tri var input output inout parameter localparam""".split()
)
VHDL_KEYS = set(
    """abs access after alias all and architecture array assert attribute begin block body buffer bus case component configuration constant context default disconnect downto else elsif end entity exit file for function generate generic group guarded if impure in inertial inout is label library linkage literal loop map mod nand new next nor not null of on open or others out package port postponed procedure process protected pure range record register reject rem report return rol ror select severity shared signal sla sll sra srl subtype then to transport type unaffected units until use variable wait when while with xnor xor rising_edge falling_edge""".split()
)
VHDL_TYPES = set(
    "bit bit_vector boolean character integer natural positive real signed std_logic std_ulogic std_logic_vector std_ulogic_vector string time unsigned".split()
)
XDC_KEYS = set(
    "set_property get_ports create_clock get_clocks create_generated_clock set_input_delay set_output_delay set_false_path get_pins get_cells get_nets set set_clock_groups if foreach source puts expr".split()
)
SNIPPETS = {
    "always_ff": "always_ff @(posedge clk or negedge rst_n) begin\n    if (!rst_n) begin\n        |\n    end else begin\n        \n    end\nend",
    "always": "always @(posedge clk or negedge rst_n) begin\n    if (!rst_n) begin\n        |\n    end else begin\n        \n    end\nend",
    "always_comb": "always_comb begin\n    |\nend",
    "comb": "always @(*) begin\n    |\nend",
    "initial": "initial begin\n    |\nend",
    "case": "case (|)\n    default: begin\n    end\nendcase",
    "module": "module |(\n);\n\n\nendmodule",
    "generate": "generate\n    |\nendgenerate",
    "assign": "assign | = ;",
    "if": "if (|) begin\n    \nend",
    "`timescale": "`timescale 1ns / 1ps",
    "$display": '$display("|");',
    "$finish": "$finish;",
    "$fatal": '$fatal(1, "TEST_FAIL |");',
}
TOKENS = re.compile(
    r'(?P<comment>//.*|/\*.*?(?:\*/|$))|(?P<string>"(?:\\.|[^"\\])*(?:"|$))|'
    r"(?P<number>(?:\b\d[\d_]*)?'[sS]?[hHbBoOdD][\dA-Fa-f_xXzZ?]+|'[01xzXZ]|\b\d[\d_]*(?:\.\d+)?)|"
    r"(?P<macro>[`$][a-zA-Z_]\w*)|(?P<word>\b[a-zA-Z_][a-zA-Z_0-9$]*)|(?P<op><=|>=|!==|===|==|!=|[~!&|^=+*/?<>:#@-])"
)
VHDL_TOKENS = re.compile(
    r'(?P<comment>--.*|/\*.*?(?:\*/|$))|(?P<string>"(?:""|[^"])*(?:"|$))|'
    r"(?P<number>'[^']'|\b\d[\d_]*(?:\.\d+)?)|(?P<word>\b[a-zA-Z_]\w*)|(?P<op><=|>=|=>|:=|/=|[&=+*/<>:#-])"
)
FOLD = re.compile(
    r"\b(module|endmodule|begin|end|endcase|case|casez|casex|function|endfunction|task|endtask|generate|endgenerate|interface|endinterface|package|endpackage)\b"
)


def _format(color, bold=False, italic=False):
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(color))
    if bold:
        fmt.setFontWeight(QFont.DemiBold)
    fmt.setFontItalic(italic)
    return fmt


class Highlighter(QSyntaxHighlighter):
    def __init__(self, doc, suffix, deferred=False):
        # Monaco already tokenizes the visible text. Keep the classic renderer dormant until needed.
        super().__init__(None if deferred else doc)
        if deferred:
            self.setParent(doc)
        self.xdc = suffix in (".tcl", ".xdc", ".sdc")
        self.vhdl = suffix in VHDL
        self.styles = {
            "comment": _format("#758da2"),
            "string": _format("#b1d894"),
            "number": _format("#f1b979"),
            "keyword": _format("#c3a1ff", True),
            "type": _format("#6ec9eb"),
            "macro": _format("#f1a1a7"),
            "name": _format("#57dfb7", True),
            "port": _format("#85b5ff"),
            "op": _format("#99aec8"),
            "const": _format("#e5b979"),
        }
        self.names = set()

    def highlightBlock(self, text):
        if len(text) > 12000:
            return
        offset = 0
        self.setCurrentBlockState(0)
        if self.xdc and text.lstrip().startswith("#"):
            self.setFormat(0, len(text), self.styles["comment"])
            return
        if self.previousBlockState() == 1:
            k = text.find("*/")
            if k < 0:
                self.setFormat(0, len(text), self.styles["comment"])
                self.setCurrentBlockState(1)
                return
            offset = k + 2
            self.setFormat(0, offset, self.styles["comment"])
        past = ""
        shift = 0
        for match in (VHDL_TOKENS if self.vhdl else TOKENS).finditer(text, offset):
            tag, value = match.lastgroup, match.group()
            if tag == "comment" and value.startswith("/*") and not value.endswith("*/"):
                self.setCurrentBlockState(1)
            if tag == "word" and self.vhdl:
                if value.lower() in VHDL_TYPES:
                    tag = "type"
                elif value.lower() in VHDL_KEYS:
                    tag = "keyword"
                elif past.lower() in ("entity", "architecture", "package", "component", "function"):
                    tag = "name"
            elif tag == "word":
                if value in TYPES:
                    tag = "type"
                elif value in KEYWORDS or (self.xdc and value in XDC_KEYS):
                    tag = "keyword"
                elif past in ("module", "function", "task", "package", "interface") or value in self.names:
                    tag = "name"
                elif match.start() and text[match.start() - 1] == ".":
                    tag = "port"
                elif value.isupper():
                    tag = "const"
            if tag in self.styles:
                count = len(value.encode("utf-16-le")) // 2
                self.setFormat(match.start() + shift, count, self.styles[tag])
                shift += count - len(value)
            past = value


class Gutter(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, e):
        self.editor.paint_gutter(e)

    def mousePressEvent(self, e):
        block = self.editor.cursorForPosition(QPoint(1, e.y())).block()
        if e.x() >= self.width() - 22 and block.blockNumber() in self.editor.ranges:
            self.editor.toggle_fold(block.blockNumber())
        else:
            cur = QTextCursor(block)
            cur.select(QTextCursor.LineUnderCursor)
            self.editor.setTextCursor(cur)
            self.editor.setFocus()

    def mouseMoveEvent(self, e):
        n = self.editor.cursorForPosition(QPoint(1, e.y())).blockNumber() + 1
        issue = self.editor.problems.get(n)
        self.setToolTip(
            issue.message
            if issue
            else (tr("展开 / 折叠") if n - 1 in self.editor.ranges else tr("第 {0} 行", n))
        )


class MiniMap(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tr("单击或拖动定位代码"))

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG))
        doc = self.editor.document()
        n = max(1, doc.blockCount())
        start = self.editor.firstVisibleBlock().blockNumber()
        step = 2.8
        capacity = max(1, int(self.height() / step))
        offset = max(0, min(start - capacity // 3, n - capacity))
        self.offset = offset
        block = doc.findBlockByNumber(offset)
        for i in range(min(n, capacity)):
            if not block.isValid():
                break
            text = block.text()[:160]
            y = int(i * step)
            if text:
                ind = len(text) - len(text.lstrip())
                tint = "#364759" if text.strip().startswith("//") else "#42536b"
                p.fillRect(3 + int(ind * 0.63), y, min(76, int(len(text.strip()) * 0.65)), 1, QColor(tint))
                for fmt in block.layout().formats()[:12]:
                    color = fmt.format.foreground().color()
                    color.setAlpha(160)
                    p.fillRect(3 + int(fmt.start * 0.63), y, max(1, int(fmt.length * 0.63)), 1, color)
            block = block.next()
        count = self.editor.viewport().height() / max(1, self.editor.fontMetrics().lineSpacing())
        p.fillRect(
            0,
            int((start - offset) * step),
            self.width(),
            max(3, int(count * step)),
            QColor(121, 164, 207, 26),
        )

    def mousePressEvent(self, e):
        self.editor.goto(int(e.y() / 2.8) + getattr(self, "offset", 0) + 1)

    mouseMoveEvent = mousePressEvent


# Qt normally changes non-breaking spaces to spaces on plain-text export. Its raw
# paragraphs use U+2029 for LF, so protect literal U+2029 as a tagged U+2028.
# Both occupy exactly one UTF-16 unit. The tag lives in the shared undo history.
_LITERAL_PARAGRAPH = QTextFormat.UserProperty + 1


def insert_source(cursor, text):
    if "\u2029" not in text:
        if "\u2028" in text and cursor.charFormat().property(_LITERAL_PARAGRAPH):
            cursor.insertText(text, QTextCharFormat())
        else:
            cursor.insertText(text)
        return
    standard = QTextCharFormat()
    tagged = QTextCharFormat()
    tagged.setProperty(_LITERAL_PARAGRAPH, True)
    cursor.beginEditBlock()
    try:
        for group in re.finditer(r"[^\u2029]+|\u2029+", text):
            part = group[0]
            if part[0] == "\u2029":
                cursor.insertText("\u2028" * len(part), tagged)
            else:
                cursor.insertText(part, standard)
    finally:
        cursor.endEditBlock()


def source_text(document, selection=None):
    raw = document.toRawText() if selection is None else selection.selectedText()
    text = raw.replace("\u2029", "\n")
    if "\u2028" not in text:
        return text
    cursor = QTextCursor(document)
    offset = 0 if selection is None else selection.selectionStart()
    start = 0
    output = []
    for mark in re.finditer("\u2028", text):
        part = text[start : mark.start()]
        offset += len(part.encode("utf-16-le")) // 2 + 1
        cursor.setPosition(offset)
        output.append(part)
        output.append("\u2029" if cursor.charFormat().property(_LITERAL_PARAGRAPH) else "\u2028")
        start = mark.end()
    output.append(text[start:])
    return "".join(output)


class Editor(QPlainTextEdit):
    goDefinition = pyqtSignal(str)
    findReferences = pyqtSignal()
    formatInstance = pyqtSignal()
    traceSymbol = pyqtSignal()
    askAi = pyqtSignal(str)
    stopQuick = pyqtSignal()
    fontChanged = pyqtSignal(int)
    findRequested = pyqtSignal(bool)
    moved = pyqtSignal()
    modified = pyqtSignal(bool)

    def __init__(self, source: Document, size=16, minimap=True, *, shared=None, web_mode=False):
        super().__init__()
        from uuid import uuid4

        self.web = None
        self.web_mode = web_mode
        self.view_id = uuid4().hex
        self.setObjectName("editor")
        from types import SimpleNamespace

        # The two views share text, undo history, encoding, disk state and block visibility.
        self._buffer = (
            shared._buffer
            if shared is not None
            else SimpleNamespace(source=source, conflict=False, folded=set(), owner=None)
        )
        if shared is not None:
            self.setDocument(shared.document())
        self.hdl = self.source.path.suffix.lower() in RTL | HEADERS
        self.indexable = self.hdl or self.source.path.suffix.lower() in VHDL
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setCenterOnScroll(False)
        self.setFrameShape(QFrame.NoFrame)
        self.gutter = Gutter(self)
        self.map = MiniMap(self)
        self.show_map = minimap
        self.problems = {}
        self.ranges = {}
        self.folded = self._buffer.folded
        self.search = []
        self._layout_busy = False
        self.accept_suggestion = None
        self.suggestion = QFrame(self.viewport())
        self.suggestion.setObjectName("proposal")
        self.suggestion.setStyleSheet(
            "QFrame#proposal{background:#1e2338;border:1px solid #8276bf;border-radius:5px}"
        )
        self.suggestion.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.suggestion.hide()
        box = column(self.suggestion, (10, 7, 10, 8), 5)
        box.addWidget(label(tr("AI 补全     Tab 接受   ·   Esc 取消"), VIOLET, 12, QFont.Medium))
        self.proposal = label("", "#e0d6ff", 14, mono=True)
        box.addWidget(self.proposal)
        self.set_font_size(size)
        if shared is None:
            self.setPlainText(source.text)
            self.highlighter = Highlighter(self.document(), source.path.suffix.lower(), self.web_mode)
        else:
            self.highlighter = shared.highlighter
            if not self.web_mode and self.highlighter.document() is None:
                self.highlighter.setDocument(self.document())
        self.completion_model = QStringListModel()
        self.completer = QCompleter(self.completion_model, self)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setMaxVisibleItems(9)
        self.completer.activated[str].connect(self.insert_completion)
        self.completer.popup().setFont(font(14, mono=True))
        self.completer.popup().setStyleSheet(
            "QListView{background:#1c2939;border:1px solid #3c5066;padding:3px}"
        )
        if shared is None:
            self.set_symbols([], [])
            self.document().setModified(False)
        self.document().modificationChanged.connect(self.modified)
        self.cursorPositionChanged.connect(self._cursor_moved)
        self.updateRequest.connect(self._update_side)
        self.blockCountChanged.connect(self._resize)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.build_folds)
        self.document().contentsChange.connect(self._changed)
        self.build_folds()
        self._cursor_moved()
        self._resize()

    def toPlainText(self):
        return source_text(self.document())

    def setPlainText(self, text):
        if "\u2029" not in text:
            super().setPlainText(text)
            return
        doc = self.document()
        undo = doc.isUndoRedoEnabled()
        doc.setUndoRedoEnabled(False)
        try:
            cursor = QTextCursor(doc)
            cursor.select(QTextCursor.Document)
            insert_source(cursor, text)
            self.moveCursor(QTextCursor.Start)
        finally:
            doc.setUndoRedoEnabled(undo)
        doc.setModified(False)

    def createMimeDataFromSelection(self):
        from PyQt5.QtCore import QMimeData

        data = QMimeData()
        data.setText(source_text(self.document(), self.textCursor()))
        return data

    def insertFromMimeData(self, data):
        if data.hasText() and "\u2029" in data.text():
            if not self.isReadOnly():
                c = self.textCursor()
                insert_source(c, data.text())
                self.setTextCursor(c)
            return
        super().insertFromMimeData(data)

    @property
    def source(self):
        return self._buffer.source

    @source.setter
    def source(self, value):
        self._buffer.source = value

    @property
    def has_conflict(self):
        return self._buffer.conflict

    @has_conflict.setter
    def has_conflict(self, value):
        self._buffer.conflict = bool(value)

    def use_renderer(self, web):
        """Restore all editing affordances when falling back, without replacing the document."""
        if self.web_mode == web:
            return
        self.web_mode = web
        self.debounce.stop()
        if web:
            if self.folded:
                self.folded.clear()
                self._apply_folds()
            self.setExtraSelections([])
            self.ranges.clear()
            if self.highlighter.document() is not None:
                self.highlighter.setDocument(None)
        else:
            if self.highlighter.document() is None:
                self.highlighter.setDocument(self.document())
            self.build_folds()
            self.highlight()
        self._resize()

    def share_document(self, owner):
        # A default QTextDocument is normally deleted with the first QPlainTextEdit.
        doc = self.document()
        if self._buffer.owner is None:
            doc.setParent(owner)
            self._buffer.owner = doc

    def detach_document(self):
        # Unregister the closing view from the shared document before Qt deletes its
        # viewport and scroll bars. No edits or modified flags must reach the peer.
        from PyQt5.QtGui import QTextDocument
        from PyQt5.QtWidgets import QPlainTextDocumentLayout

        self.blockSignals(True)
        self.debounce.stop()
        doc = self.document()
        doc.contentsChange.disconnect(self._changed)
        doc.modificationChanged.disconnect(self.modified)
        empty = QTextDocument(self)
        empty.setDocumentLayout(QPlainTextDocumentLayout(empty))
        self.setDocument(empty)

    def release_document(self):
        if self._buffer.owner is not None:
            self._buffer.owner.deleteLater()
            self._buffer.owner = None

    @property
    def path(self):
        return self.source.path

    def set_font_size(self, size):
        self.size_px = min(30, max(11, size))
        self.setFont(font(self.size_px, mono=True))
        self.setTabStopDistance(4 * QFontMetricsF(self.font()).horizontalAdvance(" "))
        self._resize()

    def set_symbols(self, modules, symbols):
        names = set(modules)
        changed = names != self.highlighter.names
        if changed:
            self.highlighter.names = names
            if self.highlighter.document() is not None:
                self.highlighter.rehighlight()
        local = set(symbols)
        # A split shares its highlighter but each pane owns a different
        # QStringListModel. Both must observe a module-only rename.
        if (self.highlighter.names is not getattr(self, "_completion_modules", None)
                or local != getattr(self, "_completion_symbols", None)):
            self._completion_modules = self.highlighter.names
            self._completion_symbols = local
            words = (
                (KEYWORDS | set(SNIPPETS) | names | local)
                if self.hdl
                else ((VHDL_KEYS | VHDL_TYPES | local) if self.highlighter.vhdl else XDC_KEYS)
            )
            self.completion_model.setStringList(sorted(words, key=str.lower))
        if self.web is not None:
            self.web.schedule_meta()

    def set_issues(self, issues):
        self.problems = {i.line: i for i in reversed(issues) if i.path == self.path}
        if self.web is not None:
            self.web.schedule_meta()
        self.gutter.update()
        self.highlight()

    def _changed(self, pos, remove, add):
        if self._layout_busy or not (remove or add):
            return
        self.dismiss_suggestion()
        if self.folded:
            self.folded.clear()
            self._apply_folds()
        if not self.web_mode:
            self.debounce.start(280)

    def _resize(self, *args):
        if not hasattr(self, "gutter") or self.web is not None:
            return
        width = self.fontMetrics().horizontalAdvance("9") * max(2, len(str(self.blockCount()))) + 42
        mw = 86 if not self.web_mode and self.show_map and self.width() > 780 else 0
        margins = self.viewportMargins()
        if (margins.left(), margins.right()) != (width, mw):
            self.setViewportMargins(width, 0, mw, 0)
        r = self.contentsRect()
        self.gutter.setGeometry(r.left(), r.top(), width, r.height())
        self.map.setVisible(bool(mw))
        self.map.setGeometry(self.viewport().geometry().right() + 1, r.top() + 4, mw, max(0, r.height() - 8))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._resize()

    def _update_side(self, rect, dy):
        if self.web is not None:
            return
        self.gutter.update()
        self.map.update()

    def paint_gutter(self, event):
        p = QPainter(self.gutter)
        p.fillRect(event.rect(), QColor(BG))
        p.setFont(font(max(11, self.size_px - 2), mono=True))
        block = self.firstVisibleBlock()
        w = self.gutter.width()
        active = self.textCursor().blockNumber()
        while block.isValid():
            y = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
            if y > event.rect().bottom():
                break
            idx = block.blockNumber()
            h = int(self.blockBoundingRect(block).height())
            if block.isVisible() and y + h >= event.rect().top():
                if idx == active:
                    p.fillRect(0, y, w, h, QColor("#1a2533"))
                    p.fillRect(0, y, 2, h, QColor(MINT))
                p.setPen(QColor("#c7d9ea" if idx == active else "#60758c"))
                p.drawText(0, y, w - 21, h, Qt.AlignRight | Qt.AlignVCenter, str(idx + 1))
                if idx + 1 in self.problems:
                    tint = RED if self.problems[idx + 1].kind == tr("错误") else GOLD
                    p.setBrush(QColor(tint))
                    p.setPen(Qt.NoPen)
                    p.drawEllipse(QPoint(9, y + h // 2), 3, 3)
                if idx in self.ranges:
                    icon("forward" if idx in self.folded else "down", DIM, 12).paint(
                        p, w - 17, y + h // 2 - 6, 12, 12
                    )
            block = block.next()

    def build_folds(self):
        self.ranges.clear()
        stack = []
        if not self.web_mode and self.hdl and self.blockCount() < 40000:
            for i, line in enumerate(self.toPlainText().split("\n")):
                plain = re.sub(r'//.*|"(?:\\.|[^"\\])*"', "", line)
                for t in FOLD.findall(plain):
                    if t.startswith("end"):
                        opening = t[3:] or "begin"
                        if stack and stack[-1][0] == opening:
                            _, start = stack.pop()
                            if i > start:
                                self.ranges[start] = i
                    else:
                        stack.append(("case" if t.startswith("case") else t, i))
        self.gutter.update()

    def toggle_fold(self, n):
        self.folded.symmetric_difference_update({n})
        if n in self.folded and n < self.textCursor().blockNumber() <= self.ranges[n]:
            self.goto(n + 1)
        self._apply_folds()

    def _apply_folds(self):
        self._layout_busy = True
        end = -1
        block = self.document().firstBlock()
        while block.isValid():
            i = block.blockNumber()
            visible = i > end
            if block.isVisible() != visible:
                block.setVisible(visible)
                block.setLineCount(1 if visible else 0)
            if i in self.folded:
                end = max(end, self.ranges.get(i, i))
            block = block.next()
        self.document().markContentsDirty(0, self.document().characterCount())
        self.document().documentLayout().requestUpdate()
        self.viewport().update()
        self._layout_busy = False

    def _cursor_moved(self):
        self.dismiss_suggestion()
        self.highlight()
        self.gutter.update()
        self.moved.emit()

    def highlight(self):
        if self.web_mode:
            return
        selections = []
        cur = self.textCursor()

        def make(c, color, full=False):
            item = QTextEdit.ExtraSelection()
            item.cursor = c
            item.format.setBackground(QColor(color))
            if full:
                item.format.setProperty(QTextFormat.FullWidthSelection, True)
            selections.append(item)

        line = QTextCursor(cur)
        line.clearSelection()
        make(line, "#1a2533", True)
        for n, issue in self.problems.items():
            block = self.document().findBlockByNumber(n - 1)
            if not block.isValid():
                continue
            c = QTextCursor(block)
            c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            item = QTextEdit.ExtraSelection()
            item.cursor = c
            item.format.setUnderlineStyle(QTextCharFormat.WaveUnderline)
            item.format.setUnderlineColor(QColor(RED if issue.kind == tr("错误") else GOLD))
            selections.append(item)
        word = cur.selectedText()
        if word and len(word) < 96 and word.isidentifier():
            b = self.firstVisibleBlock()
            for _ in range(100):
                if not b.isValid():
                    break
                for hit in re.finditer(r"\b" + re.escape(word) + r"\b", b.text()):
                    c = QTextCursor(b)
                    c.setPosition(b.position() + hit.start())
                    c.setPosition(b.position() + hit.end(), QTextCursor.KeepAnchor)
                    make(c, "#294a5c")
                b = b.next()
        for hit in self.search[:750]:
            make(hit, "#554328")
        self.setExtraSelections(selections)

    def goto(self, n, col=1):
        n = min(self.blockCount(), max(int(n), 1))
        if any(s < n - 1 <= self.ranges.get(s, s) for s in self.folded):
            self.folded.clear()
            self._apply_folds()
        block = self.document().findBlockByNumber(n - 1)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + max(0, min(col - 1, block.length() - 1)))
        self.setTextCursor(cursor)
        self.centerCursor()
        self.setFocus()
        if self.web is not None:
            self.web.selection(self)

    def word_here(self, cursor=None):
        c = QTextCursor(cursor or self.textCursor())
        c.select(QTextCursor.WordUnderCursor)
        return c.selectedText()

    def context(self):
        c = self.textCursor()
        all_text = self.toPlainText()
        raw = all_text.encode("utf-16-le")
        a, b = 2 * c.selectionStart(), 2 * c.selectionEnd()
        return tuple(s.decode("utf-16-le") for s in (raw[:a], raw[a:b], raw[b:]))

    def replace_range(self, start, end, text):
        c = self.textCursor()
        c.beginEditBlock()
        c.setPosition(start)
        c.setPosition(end, QTextCursor.KeepAnchor)
        insert_source(c, text)
        c.endEditBlock()
        self.setTextCursor(c)

    def mousePressEvent(self, e):
        if e.modifiers() & Qt.ControlModifier and e.button() == Qt.LeftButton:
            self.setTextCursor(self.cursorForPosition(e.pos()))
            self.goDefinition.emit(self.word_here())
            return
        super().mousePressEvent(e)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            self.fontChanged.emit(self.size_px + (1 if e.angleDelta().y() > 0 else -1))
            e.accept()
        else:
            super().wheelEvent(e)

    def prefix(self):
        cur = self.textCursor()
        c = QTextCursor(cur)
        c.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
        m = re.search(r"[\w$`]+$", c.selectedText())
        return m[0] if m else ""

    def complete(self, explicit=False):
        word = self.prefix()
        if not explicit and (len(word) < 2 or word[0].isdigit()):
            self.completer.popup().hide()
            return
        popup = self.completer.popup()
        self.completer.setCompletionPrefix(word)
        if not self.completer.completionCount():
            popup.hide()
            return
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))
        rect = self.cursorRect()
        rect.setWidth(max(245, min(550, popup.sizeHintForColumn(0) + 36)))
        self.completer.complete(rect)

    def insert_completion(self, value):
        c = self.textCursor()
        word = self.prefix()
        indent = re.match(r"[ \t]*", c.block().text())[0]
        snippet = SNIPPETS.get(value, value).replace("\n", "\n" + indent) if self.hdl else value
        mark = snippet.find("|")
        c.beginEditBlock()
        if word:
            c.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, len(word))
        start = c.selectionStart()
        c.insertText(snippet.replace("|", ""))
        if mark >= 0:
            c.setPosition(start + mark)
        c.endEditBlock()
        self.setTextCursor(c)
        self.completer.popup().hide()
        self.setFocus()

    def change_lines(self, action):
        c = self.textCursor()
        begin = self.document().findBlock(c.selectionStart())
        last = self.document().findBlock(max(c.selectionStart(), c.selectionEnd() - 1))
        a, b = begin.position(), last.position() + last.length() - 1
        c.setPosition(a)
        c.setPosition(b, QTextCursor.KeepAnchor)
        lines = source_text(self.document(), c).split("\n")
        if action == "comment":
            tag = "#" if self.highlighter.xdc else ("--" if self.highlighter.vhdl else "//")
            uncomment = all(s.lstrip().startswith(tag) for s in lines if s.strip()) and any(
                s.strip() for s in lines
            )

            def convert(line):
                if uncomment:
                    return re.sub(r"^([ \t]*)" + tag + r" ?", r"\1", line)
                return re.sub(r"^([ \t]*)", r"\1" + tag + " ", line) if line.strip() else line
        elif action == "out":
            convert = lambda line: re.sub(r"^(?: {1,4}|\t)", "", line)
        else:
            convert = lambda line: "    " + line
        c.beginEditBlock()
        insert_source(c, "\n".join(convert(line) for line in lines))
        c.endEditBlock()
        if len(lines) > 1:
            c.setPosition(a, QTextCursor.KeepAnchor)
        self.setTextCursor(c)

    def keyPressEvent(self, e):
        key, ctrl, shift = (
            e.key(),
            bool(e.modifiers() & Qt.ControlModifier),
            bool(e.modifiers() & Qt.ShiftModifier),
        )
        cur = self.textCursor()
        if self.accept_suggestion:
            accept = self.accept_suggestion
            self.dismiss_suggestion()
            if key == Qt.Key_Tab and not shift and not ctrl:
                accept()
                return
            if key == Qt.Key_Escape:
                return
        if self.completer.popup().isVisible():
            if key in (Qt.Key_Tab, Qt.Key_Enter, Qt.Key_Return):
                item = self.completer.popup().currentIndex()
                self.insert_completion(item.data() if item.isValid() else self.completer.currentCompletion())
                return
            if key == Qt.Key_Escape:
                self.completer.popup().hide()
                return
        if ctrl and key == Qt.Key_Space:
            self.complete(True)
            return
        if key == Qt.Key_Escape:
            self.stopQuick.emit()
        if ctrl and key == Qt.Key_Slash:
            self.change_lines("comment")
            return
        if key == Qt.Key_F12:
            if shift:
                self.findReferences.emit()
            else:
                self.goDefinition.emit(self.word_here())
            return
        if ctrl and key in (Qt.Key_F, Qt.Key_H):
            self.findRequested.emit(key == Qt.Key_H)
            return
        if key in (Qt.Key_Tab, Qt.Key_Backtab):
            if key == Qt.Key_Backtab or shift or cur.hasSelection():
                self.change_lines("out" if shift or key == Qt.Key_Backtab else "in")
            else:
                self.insertPlainText(" " * (4 - cur.positionInBlock() % 4))
            return
        if key in (Qt.Key_Enter, Qt.Key_Return):
            cur.removeSelectedText()
            before = cur.block().text()[: cur.positionInBlock()]
            indent = re.match(r"[ \t]*", before)[0]
            if re.search(
                r"\b(?:begin|case|fork|generate)\b(?:\s*:\s*\w+)?\s*$|[(\[{]\s*$", before.split("//", 1)[0]
            ):
                indent += "    "
            self.insertPlainText("\n" + indent)
            return
        if not ctrl and not (e.modifiers() & Qt.AltModifier) and not cur.hasSelection():
            pair = {"(": ")", "[": "]", "{": "}", '"': '"'}
            nxt = self.document().characterAt(cur.position())
            prv = self.document().characterAt(cur.position() - 1) if cur.position() else ""
            if key == Qt.Key_Backspace and prv in pair and pair[prv] == nxt:
                self.replace_range(cur.position() - 1, cur.position() + 1, "")
                return
            if e.text() in pair.values() and e.text() == nxt:
                self.moveCursor(QTextCursor.NextCharacter)
                return
            if e.text() in pair and (not nxt or nxt.isspace() or nxt in ");]}," or nxt == "\x00"):
                cur.insertText(e.text() + pair[e.text()])
                cur.movePosition(QTextCursor.PreviousCharacter)
                self.setTextCursor(cur)
                return
        super().keyPressEvent(e)
        if (
            not ctrl
            and (self.hdl or self.highlighter.vhdl)
            and (re.fullmatch(r"[A-Za-z_$`0-9]", e.text()) or key == Qt.Key_Backspace)
        ):
            self.complete()
        elif key not in (Qt.Key_Up, Qt.Key_Down):
            self.completer.popup().hide()

    def dismiss_suggestion(self):
        if self.accept_suggestion is not None and self.web is not None:
            self.web.send("offer", text="")
        self.accept_suggestion = None
        self.suggestion.hide()

    def offer_suggestion(self, text, accept):
        self.dismiss_suggestion()
        if len(text) > 800 or len(text.splitlines()) > 7:
            return False
        self.completer.popup().hide()
        if self.web is not None and self.web.live():
            self.accept_suggestion = accept
            return self.web.send("offer", text=text)
        self.proposal.setText(text)
        self.suggestion.adjustSize()
        area = self.viewport().rect()
        cur = self.cursorRect()
        width, height = self.suggestion.width(), self.suggestion.height()
        if width > area.width() - 12 or height > max(cur.top(), area.height() - cur.bottom()) - 8:
            return False
        left = min(max(cur.left(), 5), area.width() - width - 6)
        top = cur.bottom() + 4 if cur.bottom() + height + 6 < area.height() else cur.top() - height - 5
        self.suggestion.move(left, top)
        self.suggestion.show()
        self.suggestion.raise_()
        self.accept_suggestion = accept
        return True

    def contextMenuEvent(self, e):
        if not self.textCursor().hasSelection() and e.reason() == e.Mouse:
            self.setTextCursor(self.cursorForPosition(e.pos()))
        menu = QMenu(self)
        for title, method, name in [
            (tr("跳转定义    F12"), lambda: self.goDefinition.emit(self.word_here()), "forward"),
            (tr("查找引用    Shift+F12"), self.findReferences.emit, "search"),
            (tr("定位波形信号    Ctrl+Alt+W"), self.traceSymbol.emit, "wave"),
            (tr("整理当前例化    Alt+Shift+F"), self.formatInstance.emit, "box"),
            (tr("AI 补全    Alt+\\"), lambda: self.askAi.emit("complete"), "spark"),
            (tr("AI 排查 Bug"), lambda: self.askAi.emit("debug"), "bug"),
            (tr("AI 修复选区"), lambda: self.askAi.emit("fix"), "code"),
            (tr("AI 解释代码"), lambda: self.askAi.emit("explain"), "help"),
            ("", None, None),
            (tr("剪切    Ctrl+X"), self.cut, None),
            (tr("复制    Ctrl+C"), self.copy, "copy"),
            (tr("粘贴    Ctrl+V"), self.paste, None),
            (tr("全选    Ctrl+A"), self.selectAll, None),
            (tr("切换行注释    Ctrl+/"), lambda: self.change_lines("comment"), None),
        ]:
            if not title:
                menu.addSeparator()
            else:
                act = menu.addAction(title)
                if name:
                    act.setIcon(icon(name, VIOLET if title.startswith("AI") else MUTED))
                act.triggered.connect(lambda _, fn=method: fn())
        menu.exec_(e.globalPos())


class FindBar(QFrame):
    def __init__(self, current):
        super().__init__()
        self.current = current
        self.setObjectName("bar")
        outer = column(self, (10, 6, 10, 6), 5)
        line = row(spacing=5)
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("查找当前文件"))
        self.query.setClearButtonEnabled(True)
        self.case = QCheckBox(tr("区分大小写"))
        self.case.setToolTip(tr("区分大小写"))
        self.regexp = QCheckBox(tr("正则"))
        self.regexp.setToolTip(tr("正则表达式"))
        self.query.setMinimumWidth(28)
        self.repl_buttons = []
        self.count = label("", DIM)
        line.addWidget(self.query, 1)
        for w in (
            self.count,
            self.case,
            self.regexp,
            tool("up", tr("上一处"), lambda: self.step(-1)),
            tool("down", tr("下一处"), lambda: self.step(1)),
            tool("close", tr("关闭查找  Esc"), self.dismiss),
        ):
            line.addWidget(w)
        outer.addLayout(line)
        self.rep_box = QWidget()
        line2 = row(self.rep_box, spacing=6)
        self.repl = QLineEdit()
        self.repl.setPlaceholderText(tr("替换为"))
        line2.addWidget(self.repl, 1)
        self.repl.setMinimumWidth(25)
        self.repl_buttons = [button(tr("替换"), self.replace_one), button(tr("全部替换"), self.replace_all)]
        for b in self.repl_buttons:
            line2.addWidget(b)
        outer.addWidget(self.rep_box)
        self.query.textChanged.connect(self.refresh)
        self.case.toggled.connect(self.refresh)
        self.regexp.toggled.connect(self.refresh)
        self.query.returnPressed.connect(lambda: self.step(1))
        self.repl.returnPressed.connect(self.replace_one)
        QShortcut(QKeySequence("Esc"), self, activated=self.dismiss, context=Qt.WidgetWithChildrenShortcut)
        self.hide()

    def compact(self, width):
        band = (
            width >= 495,
            width >= 450,
            width >= 375,
            width >= 340,
            width >= 300,
            width >= 280,
            self.case.isChecked(),
            self.regexp.isChecked(),
        )
        if band == getattr(self, "_width_band", None):
            return
        self._width_band = band
        self.case.setText(tr("区分大小写") if width >= 495 else "Aa")
        self.regexp.setText(tr("正则") if width >= 450 else ".*")
        self.count.setVisible(width >= 375)
        for b in (self.case, self.regexp):
            b.setVisible(width >= 300 or b.isChecked())
        self.repl_buttons[0].setText(tr("替换") if width >= 280 else tr("换"))
        self.repl_buttons[1].setText(tr("全部替换") if width >= 340 else tr("全部"))

    def present(self, replace=False):
        editor = self.current()
        if not editor:
            return
        q = editor.textCursor().selectedText()
        if q and "\u2029" not in q:
            self.query.setText(q)
        self.rep_box.setVisible(replace)
        self.show()
        self.query.setFocus()
        self.query.selectAll()
        self.refresh()

    def dismiss(self):
        self.hide()
        ed = self.current()
        if ed:
            ed.search = []
            ed.highlight()
            ed.setFocus()

    def expression(self):
        raw = self.query.text()
        return re.compile(
            raw if self.regexp.isChecked() else re.escape(raw), 0 if self.case.isChecked() else re.I
        )

    def refresh(self, *args):
        ed = self.current()
        if not ed:
            return
        ed.search = []
        self.count.setText("")
        if self.query.text() and not self.isHidden():
            try:
                regex = self.expression()
                text = ed.toPlainText()
                extra, previous = 0, 0
                for hit in regex.finditer(text):
                    if not hit[0]:
                        continue
                    c = QTextCursor(ed.document())
                    extra += sum(ord(k) > 65535 for k in text[previous : hit.start()])
                    c.setPosition(hit.start() + extra)
                    extra += sum(ord(k) > 65535 for k in hit[0])
                    c.setPosition(hit.end() + extra, QTextCursor.KeepAnchor)
                    previous = hit.end()
                    ed.search.append(c)
                    if len(ed.search) >= 10000:
                        break
                self.count.setText(tr("{0} 处", len(ed.search)) if len(ed.search) < 10000 else "10000+")
            except re.error:
                self.count.setText(tr("表达式无效"))
        ed.highlight()

    def step(self, direction):
        self.refresh()
        ed = self.current()
        if not ed or not ed.search:
            return
        c = ed.textCursor()
        if direction > 0:
            hit = next((m for m in ed.search if m.selectionStart() >= c.selectionEnd()), ed.search[0])
        else:
            hit = next(
                (m for m in reversed(ed.search) if m.selectionEnd() <= c.selectionStart()), ed.search[-1]
            )
        if not hit.block().isVisible():
            ed.goto(hit.blockNumber() + 1)
        ed.setTextCursor(hit)
        ed.centerCursor()

    def replace_one(self):
        ed = self.current()
        if ed and self.query.text():
            c = ed.textCursor()
            try:
                if c.hasSelection() and self.expression().fullmatch(source_text(ed.document(), c)):
                    value = self.repl.text()
                    if self.regexp.isChecked():
                        value = self.expression().sub(value, source_text(ed.document(), c), count=1)
                    insert_source(c, value)
                self.step(1)
            except (re.error, IndexError):
                self.count.setText(tr("表达式无效"))

    def replace_all(self):
        ed = self.current()
        if ed and self.query.text():
            try:
                sub = self.repl.text() if self.regexp.isChecked() else (lambda _: self.repl.text())
                data, n = self.expression().subn(sub, ed.toPlainText())
                if n:
                    ed.replace_range(0, ed.document().characterCount() - 1, data)
                    self.refresh()
                    self.count.setText(tr("已替换 {0} 处", n))
            except (re.error, IndexError):
                self.count.setText(tr("表达式无效"))
