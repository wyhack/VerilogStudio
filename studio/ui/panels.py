"""Dockable results: waves, transcript, diagnostics, prior runs and XDC."""

import re
import time
from collections import deque
from threading import Lock
from pathlib import Path

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QWidget,
)

from ..i18n import tr
from ..runner import STATUS, history
from ..storage import atomic_write, log_tail
from ..vcd import format_fs
from .common import Table, action
from .diagnostics import ProblemDisplay, can_open
from .theme import (
    CYAN,
    DIM,
    GOLD,
    MINT,
    MUTED,
    RED,
    TEXT,
    VIOLET,
    column,
    font,
    frame,
    icon,
    label,
    row,
    tool,
)
from .wave import WaveView

TONES = {"passed": MINT, "checked": MINT, "failed": RED, "stopped": DIM, "timeout": GOLD, "complete": CYAN}


CONSOLE_LINES = 6500
ERROR_LINE = re.compile(r"\b(?:ERROR|FATAL|FAIL|TEST_FAIL)\b|错误|失败", re.I)
WARNING_LINE = re.compile(r"\bwarning\b|警告|超时", re.I)
SUCCESS_LINE = re.compile(r"^(?:TEST_PASS|PASS|■)|自检通过")


class LogRelay:
    """Only one queued GUI notification per outstanding burst of runner output."""

    def __init__(self, emit, preview_active=None):
        self.emit = emit
        self.preview_active = preview_active
        self.submitted = 0
        self.lock = Lock()
        self.lines = deque(maxlen=CONSOLE_LINES)

    def write(self, line):
        with self.lock:
            notify = not self.lines
            self.lines.append(line)
            self.submitted += 1
            checkpoint = self.submitted % 128 == 0
        if notify:
            self.emit(("lines", self))
        # A tight transcript loop can keep reacquiring the interpreter while
        # Windows delivers a resize. Yield outside the lock on this worker only.
        if checkpoint and self.preview_active is not None and self.preview_active.is_set():
            time.sleep(0.0005)

    def take(self):
        with self.lock:
            ready = self.lines
            self.lines = deque(maxlen=CONSOLE_LINES)
            return ready


def line_color(line):
    if ERROR_LINE.search(line):
        return RED
    if WARNING_LINE.search(line):
        return GOLD
    if SUCCESS_LINE.search(line):
        return MINT
    if line.startswith("▶"):
        return CYAN
    return DIM if line.startswith("  $") else TEXT


class Console(QPlainTextEdit):
    navigate = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("console")
        self.setReadOnly(True)
        self.setFont(font(14, mono=True))
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setMaximumBlockCount(CONSOLE_LINES)
        self.document().setDocumentMargin(11)
        self.project = None
        self.buffer = deque(maxlen=CONSOLE_LINES)
        self.formats = {}
        for color in (RED, GOLD, MINT, CYAN, DIM, TEXT):
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(color))
            self.formats[color] = fmt
        self.timer = QTimer(self)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.flush)

    def log(self, line):
        self.extend((line,))

    def extend(self, lines):
        self.buffer.extend(lines)
        if self.buffer and not self.timer.isActive():
            self.timer.start()

    def clear(self):
        self.timer.stop()
        self.buffer.clear()
        super().clear()

    def contents(self):
        # Explicit copy/save must also include output waiting for the next tick.
        text = self.toPlainText()
        if self.buffer:
            text += ("\n" if text else "") + "\n".join(map(str, self.buffer))
            text = "\n".join(text.split("\n")[-CONSOLE_LINES:])
        return text

    def flush(self):
        if not self.buffer:
            self.timer.stop()
            return
        # The resize preview already displays the last complete console frame.
        # Continue collecting output, but do not reflow hidden text under it.
        drag = getattr(self.window(), "live_resize", None)
        if drag is not None and drag.controls is not None:
            return
        bar = self.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 3
        c = QTextCursor(self.document())
        c.movePosition(QTextCursor.End)
        c.beginEditBlock()
        deadline = time.perf_counter() + 0.004
        batch = []
        tone = None
        size = 0
        try:
            # Batch neighboring lines of the same style. Limit both text volume
            # and iterations so a transcript cannot monopolize the GUI thread.
            for _ in range(min(256, len(self.buffer))):
                line = str(self.buffer.popleft())
                color = line_color(line)
                if batch and color != tone:
                    self._append(c, batch, tone)
                    batch.clear()
                tone = color
                batch.append(line)
                size += len(line)
                if size >= 32768 or time.perf_counter() >= deadline:
                    break
            if batch:
                self._append(c, batch, tone)
        finally:
            c.endEditBlock()
        if not self.buffer:
            self.timer.stop()
        if follow:
            bar.setValue(bar.maximum())

    def _append(self, cursor, lines, color):
        if not self.document().isEmpty():
            cursor.insertBlock()
        cursor.insertText("\n".join(lines), self.formats[color])

    def mouseDoubleClickEvent(self, e):
        text = self.cursorForPosition(e.pos()).block().text().strip()
        match = re.search(
            r"(?:^(?:FATAL|ERROR|WARNING):\s+|^|\[)([^\[\]]+?\.(?:sv|v|vh|svh|vhd|vhdl|xdc)):(\d+)(?:\]|:|$)",
            text,
            re.I,
        )
        if self.project and match:
            p = self.project.path(match[1].strip().strip('"'))
            if p.is_file():
                self.navigate.emit((p, int(match[2]), 1))
                return
        super().mouseDoubleClickEvent(e)


class Results(QFrame, ProblemDisplay):
    goto = pyqtSignal(object)
    status = pyqtSignal(str)
    expand = pyqtSignal()
    hidePanel = pyqtSignal()
    showPanel = pyqtSignal()
    folder = pyqtSignal(object)
    rerun = pyqtSignal(str)
    analyze = pyqtSignal()
    reviewIssue = pyqtSignal(object)
    snapshotRequested = pyqtSignal(object)

    @property
    def last(self):
        return self._last

    @last.setter
    def last(self, r):
        self._last = r
        if hasattr(self, "fail_button"):
            visible = bool(r and r.status == "failed" and r.failure_fs is not None and r.wave)
            if visible:
                self.fail_button.setText(tr("首错  ") + format_fs(r.failure_fs))
            self.fail_button.setVisible(visible)

    def locate_failure(self):
        r = self.last
        if not r or r.status != "failed" or r.failure_fs is None or not r.wave:
            self.status.emit(
                tr("本次记录缺少失败时间或波形。测试平台可输出 TEST_FAIL t=120 ns 等带单位的时间。")
            )
            return
        self.show_page(0)
        trace = self.wave.canvas.trace
        if trace and trace.file == r.wave and not self.wave.job:
            self.wave.focus_failure(r.failure_fs)
        else:
            self.wave.load(r.wave, r.top, failure_fs=r.failure_fs)

    def __init__(self):
        super().__init__()
        self.setObjectName("results")
        self.setMinimumHeight(118)
        self.project = None
        self.last = None
        self.historical = []
        self.error_count = 0
        lay = column(self)
        bar = frame("bar", 37)
        top = row(bar, (5, 0, 5, 0), 4)
        self.tabs = QTabBar()
        self.tabs.setObjectName("panels")
        self.tabs.setIconSize(QSize(15, 15))
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.ElideNone)
        for title, image in (
            (tr("波形"), "wave"),
            (tr("输出"), "terminal"),
            (tr("问题"), "warning"),
            (tr("运行记录"), "history"),
            (tr("约束"), "pins"),
            (tr("交叉验证"), "compare"),
        ):
            self.tabs.addTab(icon(image, DIM, 16), title)
        top.addWidget(self.tabs)
        top.addStretch()
        self.indicator = label(tr("就绪"), DIM, 12, QFont.Medium)
        self.indicator.setMinimumWidth(20)
        self.indicator.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        top.addWidget(self.indicator)
        top.addWidget(tool("folder", tr("打开本次运行目录"), self.locate, size=16, side=24))
        self.max_btn = tool("up", tr("最大化 / 还原面板"), self.expand.emit, size=16, side=24)
        top.addWidget(self.max_btn)
        top.addWidget(tool("close", tr("收起面板  Ctrl+J"), self.hidePanel.emit, size=16, side=24))
        lay.addWidget(bar)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.wave = WaveView()
        self.wave.status.connect(self.status)
        self.stack.addWidget(self.wave)
        self._console()
        self.init_issues()
        self._history()
        self.xdc = Table(
            [tr("端口"), tr("方向"), tr("管脚"), "IOSTANDARD", tr("静态核对")], [190, 115, 120, 165]
        )
        self.xdc.cellDoubleClicked.connect(lambda n, col: self.goto.emit(self.xdc.data_at(n)))
        self.stack.addWidget(self.xdc)
        self._crosscheck()
        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)

    def _crosscheck(self):
        self.cross_report = None
        view = QWidget()
        layout = column(view)
        bar = frame("bar", 35)
        line = row(bar, (10, 2, 8, 2), 5)
        self.cross_summary = label("", TEXT, 13, QFont.Medium)
        self.cross_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        line.addWidget(self.cross_summary, 1)
        for name in ("Icarus", "XSim"):
            line.addWidget(
                tool(
                    "wave",
                    tr("查看 {0} 波形或日志", name),
                    lambda b=name: self.cross_wave(b),
                    CYAN if name == "Icarus" else VIOLET,
                    16,
                    27,
                    name,
                    "ghost",
                )
            )
        layout.addWidget(bar)
        self.cross_note = label("", DIM, 12)
        self.cross_note.setContentsMargins(10, 3, 6, 6)
        self.cross_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.cross_note)
        self.differences = Table(
            [tr("信号"), tr("采样点"), tr("差异点"), tr("首次差异"), tr("说明")], [270, 84, 84, 105]
        )
        self.differences.cellDoubleClicked.connect(lambda n, _: self.cross_wave("Icarus", n))
        layout.addWidget(self.differences, 1)
        self.stack.addWidget(view)
        self.tabs.setTabVisible(5, False)

    def show_crosscheck(self, report):
        self.cross_report = report
        tone = {"matched": MINT, "failed": RED, "different": RED}.get(report.state, GOLD)
        self.tabs.setTabVisible(5, True)
        self.show_page(5)
        self.cross_summary.setText(report.title)
        self.cross_summary.setToolTip(report.title)
        self.cross_summary.setStyleSheet(f"color:{tone};background:transparent;border:0")
        self.differences.setRowCount(0)
        desc = report.icarus.top + "   ·   "
        if report.rows:
            desc += tr(
                "Icarus {0}   /   XSim {1}    ·    双击定位首次差异。", report.duration_a, report.duration_b
            )
        self.cross_note.setText(desc + report.note)
        self.cross_note.setToolTip(self.cross_note.text())
        for d in report.rows:
            when = "—" if d.first_fs is None else format_fs(d.first_fs)
            self.differences.add(
                [d.name, d.checked, d.differences, when, d.detail or tr("一致")],
                d,
                RED if d.differences else (GOLD if d.detail else MINT),
            )
        if report.rows:
            self.differences.selectRow(0)
        self.set_result(report.title.split("    ·")[0], tone)

    def cross_wave(self, backend, index=None):
        if not self.cross_report:
            return
        r = self.cross_report.icarus if backend == "Icarus" else self.cross_report.xsim
        d = self.differences.data_at(index)
        self.show_record(r, focus=(d.name, d.first_fs) if d else None)

    def _console(self):
        widget = QWidget()
        lay = column(widget)
        bar = frame("bar", 34)
        line = row(bar, (10, 2, 8, 2), 5)
        self.console = Console()
        self.console.navigate.connect(self.goto)
        line.addWidget(label(tr("仿真与工程输出"), MUTED, 12))
        line.addStretch()
        self.fail_button = tool(
            "cursor",
            tr("将波形游标定位到首次失败的时间  Ctrl+Alt+E"),
            self.locate_failure,
            RED,
            16,
            27,
            tr("首错"),
            "ghost",
        )
        self.fail_button.hide()
        line.addWidget(self.fail_button)
        line.addWidget(
            tool(
                "spark",
                tr("把本次仿真日志送入 AI 预览"),
                self.analyze.emit,
                VIOLET,
                16,
                27,
                tr("分析日志"),
                "assistant",
            )
        )
        line.addWidget(
            tool(
                "copy",
                tr("复制输出"),
                lambda: QApplication.clipboard().setText(self.console.contents()),
                size=16,
                side=26,
            )
        )
        line.addWidget(tool("save", tr("保存当前输出"), self.save_log, size=16, side=26))
        line.addWidget(
            tool("trash", tr("清空界面输出（保留磁盘日志）"), self.console.clear, size=16, side=26)
        )
        lay.addWidget(bar)
        lay.addWidget(self.console, 1)
        self.stack.addWidget(widget)

    def problem_menu(self, point):
        n = self.problems.rowAt(point.y())
        problem = self.problems.data_at(n)
        if not problem:
            return
        self.problems.selectRow(n)
        menu = QMenu(self)
        action(menu, tr("定位问题"), lambda: self.navigate_problem(n, 0), glyph="code")
        action(
            menu, tr("用 AI 排查此问题…"), lambda: self.reviewIssue.emit(problem), glyph="spark"
        ).setEnabled(not problem.path or can_open(self.project, problem))
        action(
            menu,
            tr("复制诊断"),
            lambda: QApplication.clipboard().setText(
                f"{problem.source}  {problem.path or ''} {problem.line or ''}  {problem.message}"
            ),
            glyph="copy",
        )
        menu.exec_(self.problems.viewport().mapToGlobal(point))

    def _history(self):
        self.history = Table(
            [tr("结论"), tr("开始时间"), tr("仿真顶层"), tr("引擎"), tr("耗时"), tr("记录")],
            [155, 154, 180, 90, 86],
        )
        self.history.setContextMenuPolicy(Qt.CustomContextMenu)
        self.history.customContextMenuRequested.connect(self.history_menu)
        self.history.cellDoubleClicked.connect(lambda n, col: self.show_record(self.history.data_at(n)))
        self.stack.addWidget(self.history)

    def set_project(self, p):
        self.project = self.console.project = p
        self.clear_issue_filters()
        self.last = None
        self.cross_report = None
        self.tabs.setTabVisible(5, False)
        self.differences.setRowCount(0)
        self.wave.clear()
        self.wave.directory = p.root
        self.wave.save_directory = p.root
        self.wave.project_key = str(p.location)
        self.console.clear()
        self.xdc.setRowCount(0)
        self.set_result(tr("就绪"))
        self.refresh_history()

    def show_page(self, n):
        self.showPanel.emit()
        self.tabs.setCurrentIndex(n)

    def set_result(self, text, color=DIM):
        self.indicator.setText(text)
        self.indicator.setStyleSheet(f"color:{color};background:transparent;border:none")
        self.indicator.setToolTip(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "indicator"):
            band = self.width() >= 745, self.width() > 640, self.tabs.count()
            if band == getattr(self, "_width_band", None):
                return
            self._width_band = band
            self.indicator.setVisible(band[0])
            for n, image in enumerate(("wave", "terminal", "warning", "history", "pins", "compare")):
                self.tabs.setTabIcon(n, icon(image, DIM, 16) if band[1] else type(self.tabs.tabIcon(0))())

    def locate(self):
        if self.last:
            self.folder.emit(self.last.folder)
        elif self.project:
            self.folder.emit(self.project.root)

    def save_log(self):
        file, _ = QFileDialog.getSaveFileName(
            self, tr("保存当前输出"), "verilog-studio.log", tr("日志 (*.log *.txt)")
        )
        if file:
            try:
                atomic_write(Path(file), self.console.contents().encode("utf-8"))
            except OSError as exc:
                QMessageBox.warning(self, tr("保存失败"), str(exc))

    def navigate_problem(self, n, col):
        problem = self.problems.data_at(n)
        if can_open(self.project, problem):
            self.goto.emit((problem.path, problem.line, problem.column))
        else:
            self.show_page(1)

    def refresh_history(self):
        self.historical = history(self.project)
        self.history.setRowCount(0)
        for r in self.historical:
            tag = r.folder.name
            pretty = f"{tag[4:6]}-{tag[6:8]}  {tag[9:11]}:{tag[11:13]}:{tag[13:15]}"
            details = ("VCD  ·  " if r.wave else "") + (r.marker or r.mode)
            self.history.add(
                (STATUS[r.status], pretty, r.top, r.backend, f"{r.elapsed:.2f} s", details),
                r,
                TONES.get(r.status, DIM),
                "ok" if r.status in ("passed", "checked") else "history",
            )

    def history_menu(self, point):
        n = self.history.rowAt(point.y())
        r = self.history.data_at(n)
        if not r:
            return
        menu = QMenu(self)
        action(menu, tr("打开日志"), lambda: self.show_record(r, True), glyph="terminal")
        action(menu, tr("打开 VCD"), lambda: self.show_record(r), glyph="wave").setEnabled(bool(r.wave))
        if r.wave and r.failure_fs is not None:
            action(
                menu,
                tr("定位首次失败  ") + format_fs(r.failure_fs),
                lambda: self.show_record(r, failure=True),
                glyph="cursor",
            )
        action(
            menu, tr("与当前波形比对"), lambda: self.wave.compare_file(r.wave), glyph="compare"
        ).setEnabled(bool(r.wave and self.wave.canvas.trace))
        action(menu, tr("与当前源码对比…"), lambda: self.snapshotRequested.emit(r), glyph="code").setEnabled(
            (r.folder / "snapshot.json").is_file()
        )
        action(menu, tr("查看本次诊断…"), lambda: self.inspect_issues(r), glyph="warning").setEnabled(
            (r.folder / "diagnostics.json").is_file()
        )
        action(menu, tr("打开运行目录"), lambda: self.folder.emit(r.folder), glyph="folder")
        action(menu, tr("用当前源码和配置重跑该顶层"), lambda: self.rerun.emit(r.top), glyph="play")
        menu.exec_(self.history.viewport().mapToGlobal(point))

    def show_record(self, r, log_only=False, focus=None, failure=False):
        if not r:
            return
        self.last = r
        self.set_result(tr("历史 · ") + STATUS[r.status], TONES.get(r.status, DIM))
        try:
            self.console.clear()
            self.console.setPlainText(log_tail(r.log, 1_000_000))
            self.console.moveCursor(QTextCursor.End)
        except (OSError, ValueError) as exc:
            self.status.emit(str(exc))
        if r.wave and not log_only:
            self.show_page(0)
            self.wave.load(
                r.wave,
                tr("历史 · ") + r.backend + "  " + r.top,
                focus=focus,
                failure_fs=r.failure_fs if failure else None,
            )
        else:
            self.show_page(1)
