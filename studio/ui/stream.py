"""Inspect ready/valid samples and take the user back to the actual pre-edge values."""

from collections import Counter
from pathlib import Path

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QCheckBox, QDialog, QFileDialog, QGridLayout, QSizePolicy

from ..handshake import (
    FILTERS,
    MAX_DISPLAY,
    TITLES,
    Handshake,
    digital,
    display,
    suggest,
)
from ..i18n import tr
from .common import Job, Table, setup_dialog
from .theme import CYAN, DIM, GOLD, MINT, MUTED, RED, TEXT, Combo, button, label, row


class HandshakeDialog(QDialog):
    located = pyqtSignal(str)

    def __init__(self, parent, canvas, directory):
        super().__init__(parent)
        self.canvas = canvas
        self.trace = canvas.trace
        self.initial = (canvas.a, canvas.b)
        self.directory = directory
        self.job = None
        self.analysis = None
        self.results = None
        signals = [s for s in canvas.signals if digital(s)]
        active = canvas.signals[canvas.active] if 0 <= canvas.active < len(canvas.signals) else None
        defaults = suggest(signals, active)
        names = Counter(s.name for s in signals)
        layout = setup_dialog(self, tr("逐拍检查 Valid / Ready"), 976, 654)
        layout.setSpacing(10)
        self.inputs = {}
        self.config = []
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(5)
        layout.addLayout(grid)
        for pos, (key, title) in enumerate(
            (
                ("clock", tr("时钟")),
                ("edge", tr("采样边沿")),
                ("reset", tr("复位")),
                ("polarity", tr("复位电平")),
                ("valid", tr("Valid  ·  有效")),
                ("ready", tr("Ready  ·  就绪")),
                ("data", tr("Data  ·  数据")),
                ("extra", tr("旁带  ·  如 Last")),
            )
        ):
            box = Combo()
            self.config.append(box)
            self.inputs[key] = box
            if key == "edge":
                box.addItems([tr("上升沿"), tr("下降沿")])
            elif key == "polarity":
                box.addItems([tr("低有效"), tr("高有效")])
            else:
                box.addItem(tr("请选择") if key in ("clock", "valid", "ready") else tr("不使用"), None)
                for sig in signals:
                    if sig.width != 1 and key not in ("data", "extra"):
                        continue
                    text = sig.name if names[sig.name] == 1 else sig.path
                    box.addItem(text + (" " + sig.span if sig.span else ""), sig)
                    box.setItemData(box.count() - 1, sig.path, Qt.ToolTipRole)
                    if sig is defaults.get(key):
                        box.setCurrentIndex(box.count() - 1)
            y, x = divmod(pos, 4)
            grid.setColumnStretch(x, 1)
            grid.addWidget(label(title, MUTED, 12), y * 2, x)
            grid.addWidget(box, y * 2 + 1, x)
        bar = row(spacing=10)
        self.bound = QCheckBox(tr("限定在打开时的 A、B 区间"))
        self.bound.setEnabled(canvas.b is not None)
        self.config.append(self.bound)
        self.pin = QCheckBox(tr("定位时将接口信号置顶"))
        self.pin.setToolTip(tr("将时钟、复位、Valid、Ready、数据和旁带移到波形顶部。其他信号保留原顺序。"))
        self.scope = label("", DIM, 12)
        self.run_button = button(tr("逐拍检查"), self.run, "primary", "wave")
        bar.addWidget(self.bound)
        bar.addWidget(self.scope)
        bar.addStretch()
        bar.addWidget(self.pin)
        bar.addWidget(self.run_button)
        layout.addLayout(bar)
        self.summary = label("", TEXT, 14, QFont.Medium)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        bar = row(spacing=12)
        self.filter = Combo()
        for k, v in FILTERS.items():
            self.filter.addItem(v, k)
        self.filter.setMinimumWidth(148)
        self.finding = label("", CYAN, 13, QFont.Medium)
        self.finding.setWordWrap(True)
        bar.addWidget(self.filter)
        bar.addWidget(self.finding, 1)
        self.first = button(tr("定位首处违例"), self.go_first, "", "cursor")
        bar.addWidget(self.first)
        layout.addLayout(bar)
        self.table = Table(
            [tr("边沿时刻"), tr("状态"), "Valid", "Ready", tr("数据"), tr("旁带"), tr("保持检查")],
            [114, 96, 66, 69, 121, 90],
        )
        self.table.cellDoubleClicked.connect(self.go_row)
        layout.addWidget(self.table, 1)
        desc = label(
            tr(
                "从波形面板已显示的信号中选择。按边沿前一个波形时间步取值。上拍反压时，本拍 Valid 须为 1，数据和旁带应保持。双击采样行可用 A、B 查看本拍及上拍的采样值。"
            ),
            MUTED,
            12,
        )
        desc.setWordWrap(True)
        layout.addWidget(desc)
        bottom = row(spacing=8)
        self.info = label("", CYAN, 12)
        self.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bottom.addWidget(self.info, 1)
        self.export_button = button(tr("导出逐拍 CSV"), self.export, "", "save")
        bottom.addWidget(self.export_button)
        bottom.addWidget(button(tr("关闭"), self.reject))
        layout.addLayout(bottom)
        self.finished.connect(self.cancel)
        self.filter.currentIndexChanged.connect(self.fill)
        self.inputs["reset"].currentIndexChanged.connect(self.auto_reset)
        self.auto_reset()
        for box in self.inputs.values():
            box.currentIndexChanged.connect(self.changed)
        self.bound.toggled.connect(self.changed)
        self.changed()
        if all(self.inputs[n].currentData() for n in ("clock", "valid", "ready")):
            self.run()

    def auto_reset(self, *_):
        reset = self.inputs["reset"].currentData()
        self.inputs["polarity"].setEnabled(reset is not None)
        if reset:
            self.inputs["polarity"].setCurrentIndex(
                0 if reset.name.lower().endswith(("n", "_ni", "_n_i", "_b")) else 1
            )

    def cancel(self, *_):
        if self.job:
            self.job.cancel()
            self.job = None

    def changed(self, *_):
        self.cancel()
        self.results = self.analysis = None
        self.region = sorted(self.initial) if self.bound.isChecked() else (self.trace.begin, self.trace.end)
        self.scope.setText(self.trace.exact(self.region[0]) + " ～ " + self.trace.exact(self.region[1]))
        for name, box in self.inputs.items():
            if name not in ("edge", "polarity"):
                s = box.currentData()
                box.setToolTip(s.path if s else "")
        self.summary.setText(tr("请核对时钟、复位和同一通道的信号，再点“逐拍检查”。"))
        self.finding.setText("")
        self.info.setText(tr("列表缺少信号时，请先在波形面板中选择“信号”。"))
        self.table.setRowCount(0)
        for item in (self.export_button, self.filter, self.first):
            item.setEnabled(False)

    def run(self):
        self.changed()
        boxes = self.inputs
        try:
            plan = Handshake(
                self.trace,
                **{k: v.currentData() for k, v in boxes.items() if k not in ("edge", "polarity")},
                falling=boxes["edge"].currentIndex() == 1,
                active_low=boxes["polarity"].currentIndex() == 0,
                start=self.region[0],
                end=self.region[1],
            )
        except ValueError as exc:
            self.info.setText(str(exc))
            return
        self.analysis = plan
        self.summary.setText(tr("正在读取边沿前的采样值…"))
        self.info.setText(tr("更改信号或关闭窗口可停止。"))

        def done(result):
            if self.job is not job:
                return
            self.job = None
            self.results = result
            counts = result.counts
            text = "    ·    ".join(
                f"{TITLES[k]} {counts[k]:,}" for k in ("transfer", "stall", "idle", "reset", "unknown")
            )
            self.summary.setText(tr("时钟沿 {0:,}    ·    ", result.edges) + text)
            target = result.first_error or result.first_doubt
            caption = tr(
                "保持检查 {0:,} 拍    违例 {1:,}    疑点 {2:,}",
                result.held,
                result.violations,
                result.uncertain,
            )
            if target:
                caption += "    ·    " + self.trace.exact(target.tick) + "  " + target.note
            elif not result.edges:
                caption = tr("未找到已知电平之间的目标边沿，请核对时钟、边沿和范围。")
            elif not result.held:
                caption += tr("    ·    没有可比较的反压后续拍")
            color = RED if result.first_error else (GOLD if result.first_doubt or not result.held else MINT)
            self.finding.setText(caption)
            self.finding.setStyleSheet("color:" + color + "; background:transparent;")
            self.first.setText(tr("定位首处违例") if result.first_error or not target else tr("定位首处疑点"))
            self.first.setEnabled(bool(target))
            self.filter.setEnabled(True)
            self.export_button.setEnabled(bool(result.totals["all"]))
            self.filter.setCurrentIndex(0 if result.totals["all"] <= MAX_DISPLAY or not target else 1)
            self.fill()

        def fail(exc):
            if self.job is job:
                self.job = None
                self.summary.setText(str(exc))
                self.info.clear()

        job = self.job = Job(self, lambda emit, stop: plan.check(stop.is_set), done, fail).start()

    def fill(self, *_):
        if not self.results:
            return
        key = self.filter.currentData()
        samples = self.results.samples[key]
        count = self.results.totals[key]
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(0)
        for b in samples:
            color = RED if b.errors else GOLD if b.doubts else MINT if b.kind == "transfer" else MUTED
            note = b.note or (tr("保持") if b.checked_hold else "—")
            n = self.table.add(
                (
                    self.trace.exact(b.tick),
                    TITLES[b.kind],
                    display(b.valid),
                    display(b.ready),
                    display(b.data),
                    display(b.extra),
                    note,
                ),
                b,
                color,
            )
            self.table.item(n, 6).setForeground(self.table.item(n, 0).foreground())
        self.table.setUpdatesEnabled(True)
        self.info.setText(
            tr("当前筛选 {0:,} 行", count)
            + (tr("，展示前 {0:,} 行", len(samples)) if count > len(samples) else "")
            + tr("。CSV 包含选定时间内的所有采样。")
        )

    def go_first(self):
        if self.results:
            self.go(self.results.first_error or self.results.first_doubt)

    def go_row(self, n, column=0):
        self.go(self.table.data_at(n))

    def go(self, b):
        c = self.canvas
        if self.job or not b or c.trace is not self.trace or not self.analysis:
            return
        t = b.tick if b.kind == "gap" else b.tick - 1
        c.b = b.previous - 1 if b.previous is not None and b.previous > self.trace.begin else None
        a = self.analysis
        if self.pin.isChecked():
            group = [s for s in (a.clock, a.reset, a.valid, a.ready, a.data, a.extra) if s]
            picked = {id(s) for s in group}
            c.signals = group + [s for s in c.signals if id(s) not in picked]
        if c.b is not None:
            period = t - c.b
            if not 3 * period <= c.span <= 18 * period:
                c.span = min(8 * period, max(1, self.trace.duration))
            c.left = max(self.trace.begin, min(self.trace.end - c.span, (t + c.b - c.span) // 2))
        c.reveal(b.focus or (a.data or a.valid).path, t * self.trace.ticks_fs)
        if self.pin.isChecked():
            visible = max(1, c.viewport().height() - c.header)
            c.verticalScrollBar().setValue(max(0, c.offsets[c.active + 1] - visible))
        if t < self.trace.begin:
            self.located.emit(tr("采样边沿位于区间起点，沿前值在范围外。请提前一个时间步重新加载。"))
            self.accept()
            return
        stamp = self.trace.exact(b.tick)
        message = (
            tr("时钟不定  {0}", stamp)
            if b.kind == "gap"
            else tr("握手检查    边沿 {0}    ·    沿前 A = {1}", stamp, self.trace.exact(t))
        )
        if c.b is not None:
            message += tr("    ·    上拍 B = {0}", self.trace.exact(c.b))
        self.located.emit(message)
        self.accept()

    def export(self):
        if not self.analysis or self.job:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出逐拍采样"), str(self.directory / "handshake.csv"), "CSV (*.csv)"
        )
        if not path:
            return
        plan = self.analysis
        self.info.setText(tr("正在导出，关闭窗口可取消…"))
        for widget in (*self.config, self.run_button, self.export_button, self.first, self.filter):
            widget.setEnabled(False)

        def restore(n, exc=None):
            if self.job is not job:
                return
            self.job = None
            for widget in (*self.config, self.run_button, self.export_button, self.filter):
                widget.setEnabled(True)
            self.bound.setEnabled(self.initial[1] is not None)
            self.inputs["polarity"].setEnabled(plan.reset is not None)
            self.first.setEnabled(bool(self.results.first_error or self.results.first_doubt))
            msg = str(exc) if exc else tr("已导出 {0:,} 行至 {1}", n, path)
            self.info.setText(msg)
            self.info.setToolTip(msg)

        job = self.job = Job(
            self,
            lambda emit, stop: plan.write_csv(Path(path), stop.is_set),
            restore,
            lambda exc: restore(0, exc),
        ).start()
