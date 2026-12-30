"""Local-only transition search and interval measurements for a captured trace."""

from bisect import bisect_left, bisect_right

from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QCheckBox, QDialog, QLineEdit, QSizePolicy

from ..i18n import tr
from ..measure import QUERIES, measure
from ..vcd import formatted
from .common import Job, Table, setup_dialog
from .theme import CYAN, DIM, GOLD, MINT, MUTED, TEXT, Combo, button, label, row, tool


class WaveMeasurements(QDialog):
    def __init__(self, parent, canvas):
        super().__init__(parent)
        self.c = canvas
        self.trace = canvas.trace
        self.initial = (canvas.a, canvas.b)
        self.displayed = list(canvas.signals)
        self.job = None
        self.data = None
        self.signal = None
        self.region = (self.trace.begin, self.trace.end)
        layout = setup_dialog(self, tr("波形查找与测量"), 895, 592)
        line = row(spacing=8)
        self.which = Combo()
        self.which.setMinimumWidth(144)
        for s in self.displayed:
            self.which.addItem(s.path)
        self.which.setCurrentIndex(canvas.active)
        line.addWidget(self.which, 2)
        self.condition = Combo()
        for code, title in QUERIES.items():
            self.condition.addItem(title, code)
        self.condition.setMinimumWidth(152)
        line.addWidget(self.condition, 1)
        self.text = QLineEdit()
        self.text.setMinimumWidth(136)
        self.text.setPlaceholderText(tr("7、0x7 或 3'b111"))
        self.text.returnPressed.connect(self.run)
        line.addWidget(self.text, 1)
        self.submit = button(tr("查找"), self.run, "primary", "search")
        self.submit.setAutoDefault(False)
        line.addWidget(self.submit)
        layout.addLayout(line)
        line = row(spacing=10)
        self.bounded = QCheckBox(tr("限定在打开时的 A、B 区间"))
        self.bounded.setEnabled(canvas.b is not None)
        self.bounded.setChecked(canvas.b is not None)
        line.addWidget(self.bounded)
        self.scope = label("", DIM, 12)
        line.addWidget(self.scope)
        line.addStretch()
        self.position = label("", GOLD, 13, QFont.Medium, True)
        line.addWidget(self.position)
        layout.addLayout(line)
        self.stats = label("", TEXT, 14, QFont.Medium)
        self.stats.setWordWrap(True)
        self.timing = label("", MINT, 14, QFont.Medium)
        self.timing.setWordWrap(True)
        layout.addWidget(self.stats)
        layout.addWidget(self.timing)
        self.table = Table([tr("时刻"), tr("变化前"), tr("当前值"), tr("距上一命中")], [157, 210, 210])
        self.table.cellDoubleClicked.connect(self.goto)
        layout.addWidget(self.table, 1)
        hint = label(
            tr(
                "仅统计确定的 0 → 1 和 1 → 0 边沿。周期由相邻上升沿测得，非周期信号上的频率仅代表平均间隔的倒数。"
            ),
            MUTED,
            12,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        bottom = row(spacing=8)
        self.info = label("", CYAN, 12)
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.prev = tool(
            "previous", tr("定位 A 到上一个匹配时刻"), lambda: self.step(-1), text=tr("上一处"), role="ghost"
        )
        self.next = tool(
            "next", tr("定位 A 到下一个匹配时刻"), lambda: self.step(1), text=tr("下一处"), role="ghost"
        )
        bottom.addWidget(self.info, 1)
        bottom.addWidget(self.prev)
        bottom.addWidget(self.next)
        end = button(tr("关闭"), self.accept)
        end.setAutoDefault(False)
        bottom.addWidget(end)
        layout.addLayout(bottom)
        self.which.currentIndexChanged.connect(self.changed)
        self.condition.currentIndexChanged.connect(self.changed)
        self.text.textChanged.connect(self.clear_data)
        self.bounded.toggled.connect(self.changed)
        self.finished.connect(self.cancel)
        self.changed()

    def cancel(self, *_):
        if self.job:
            self.job.cancel()
            self.job = None

    def clear_data(self, *_):
        self.cancel()
        self.data = None
        self.table.setRowCount(0)
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        self.stats.setText(tr("输入目标值并按回车，可查找起点值及范围内发生跳变后的值。"))
        self.info.setText("")
        self.timing.setText("")

    def changed(self, *_):
        single = self.displayed[self.which.currentIndex()].width == 1
        for code in ("up", "down"):
            self.condition.model().item(self.condition.findData(code)).setEnabled(single)
        if not single and self.condition.currentData() in ("up", "down"):
            self.condition.setCurrentIndex(0)
            return
        self.region = sorted(self.initial) if self.bounded.isChecked() else (self.trace.begin, self.trace.end)
        self.scope.setText(f"{self.trace.exact(self.region[0])} ～ {self.trace.exact(self.region[1])}")
        self.position.setText("A  " + self.trace.exact(self.c.a))
        self.clear_data()
        needs_value = self.condition.currentData() == "equal"
        self.text.setEnabled(needs_value)
        if needs_value:
            self.text.setFocus()
            self.text.selectAll()
        if not needs_value or self.text.text().strip():
            self.run()

    def run(self):
        self.clear_data()
        self.stats.setText(tr("正在分析…"))
        signal = self.signal = self.displayed[self.which.currentIndex()]
        query, target = self.condition.currentData(), self.text.text()
        first, last = self.region

        def work(emit, stop):
            return measure(signal, first, last, query, target, stop.is_set)

        def done(data):
            if self.job is not job:
                return
            self.job = None
            self.data = data
            stats, period = data.labels(self.trace)
            self.stats.setText(stats)
            self.timing.setText(
                period
                or (
                    tr("区间内不足两个上升沿，未计算周期。")
                    if signal.width == 1
                    else tr("总线宽度 {0} 位", signal.width)
                )
            )
            self.info.setText(
                tr("命中 {0:,} 处", data.matched)
                + (tr("，展示前 1,000 处") if data.matched > 1000 else "")
                + tr("。双击表格行在波形中定位。")
            )
            self.prev.setEnabled(bool(data.points))
            self.next.setEnabled(bool(data.points))
            radix = self.c.radices.get(signal.path, self.c.radix)

            def show(bits):
                if not bits:
                    return "—"
                s = formatted(bits, signal.width, radix)
                return s if len(s) < 250 else s[:120] + "…" + s[-120:]

            prev = None
            self.table.setUpdatesEnabled(False)
            for t, old, new in data.samples:
                delta = self.trace.exact(t - prev) if prev is not None else "—"
                self.table.add(
                    (self.trace.exact(t), show(old), show(new), delta),
                    t,
                    GOLD if "x" in new or "z" in new else MINT,
                )
                prev = t
            self.table.setUpdatesEnabled(True)

        def fail(exc):
            if self.job is job:
                self.job = None
                self.stats.setText(str(exc))

        job = self.job = Job(self, work, done, fail).start()

    def move_to(self, t):
        if t is None or self.c.trace is not self.trace:
            return
        self.c.reveal(self.signal.path, t * self.trace.ticks_fs)
        self.position.setText("A  " + self.trace.exact(t))

    def step(self, direction):
        if not self.data or not self.data.points:
            return
        points = self.data.points
        i = bisect_right(points, self.c.a) if direction > 0 else bisect_left(points, self.c.a) - 1
        i %= len(points)
        self.move_to(points[i])
        if i < self.table.rowCount():
            self.table.selectRow(i)
            self.table.scrollToItem(self.table.item(i, 0))
        else:
            self.table.clearSelection()
        self.info.setText(tr("第 {0:,} / {1:,} 处    ·    已定位 A 游标", i + 1, len(points)))

    def goto(self, n, column):
        if self.data:
            self.move_to(self.table.data_at(n))
            self.accept()
