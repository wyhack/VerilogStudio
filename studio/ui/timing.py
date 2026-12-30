"""Explore implemented-design evidence without invoking the vendor toolchain."""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QSplitter,
    QTabWidget,
    QWidget,
)

from ..i18n import tr
from ..insights import timing_export
from ..timing import (
    CHECKS,
    SUMMARY_KEYS,
    TITLES,
    adjacent,
    differences,
    discover,
    display,
    read_bundle,
    rtl_term,
)
from .common import Job, setup_dialog
from .dialogs import field
from .grid import Entry, Grid
from .history import code_view
from .theme import (
    CYAN,
    GOLD,
    MINT,
    MUTED,
    RED,
    TEXT,
    Combo,
    button,
    column,
    frame,
    label,
    row,
)


def group_warning(g):
    return any((g.get(k) or 0) < 0 for k in ("WNS", "WHS", "WPWS")) or any(
        g.get(k) for k in ("setup_failed", "hold_failed", "pulse_failed")
    )


class TimingDialog(QDialog):
    def __init__(self, main, initial=None):
        super().__init__(main)
        self.main = main
        self.project = main.project
        self.root = self.project.root if self.project else Path.home()
        self.path = None
        self.previous = None
        self.report = None
        self.job = None
        self.extra = []
        self.term = ""
        area = setup_dialog(self, tr("实现报告  ·  时序与资源"), 1170, 800)
        bar = row(spacing=8)
        bar.addWidget(label(tr("时序分析"), TEXT, 17, QFont.DemiBold))
        self.files = Combo()
        self.files.setMinimumWidth(180)
        self.files.addItem(tr("选择 report_timing_summary 或 report_timing…"), None)
        if self.project:
            try:
                for f in discover(self.root):
                    self.add(f)
            except OSError:
                pass
        self.files.activated.connect(self.selected_file)
        bar.addWidget(self.files, 1)
        self.open_btn = button(tr("打开…"), self.choose, image="open")
        self.another = button(tr("附加报告…"), self.attach)
        self.base_btn = button(tr("对比基准…"), self.compare, image="compare")
        self.another.setToolTip(tr("可添加利用率、方法学、DRC 或 CDC 表格。"))
        self.clear_btn = button(tr("清除基准"), self.clear_base)
        self.save_btn = button(tr("导出…"), self.export, "primary", "save")
        for w in (self.open_btn, self.another, self.base_btn, self.clear_btn, self.save_btn):
            bar.addWidget(w)
        area.addLayout(bar)
        self.head = label(
            tr("支持已有 Vivado 英文文本报告。默认一起读取同目录同顶层的资源和规则报告。"), CYAN
        )
        self.head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.head.setWordWrap(True)
        area.addWidget(self.head)
        stats = row(spacing=12)
        self.cards = []
        for i, title in enumerate(TITLES):
            card = frame("stat")
            card.setStyleSheet("QFrame#stat{background:#182330;border:1px solid #2c3e52;border-radius:6px}")
            lines = column(card, (14, 9, 14, 10), 3)
            top = row(spacing=6)
            top.addWidget(label(title, MUTED, 13, QFont.DemiBold))
            top.addStretch()
            a = label("", MUTED, 12)
            top.addWidget(a)
            lines.addLayout(top)
            b = label(SUMMARY_KEYS[4 * i] + "   —", TEXT, 19, QFont.DemiBold, True)
            c = label(tr("等待载入报告"), MUTED, 12)
            lines.addWidget(b)
            lines.addWidget(c)
            stats.addWidget(card, 1)
            self.cards.append((a, b, c))
        area.addLayout(stats)
        self.tabs = QTabWidget()
        area.addWidget(self.tabs, 1)
        page = QWidget()
        layout = column(page, (0, 10, 0, 0), 8)
        line = row(spacing=9)
        self.query = field(hint=tr("查找时钟、路径组、寄存器或高扇出网络"))
        self.query.setClearButtonEnabled(True)
        self.query.textChanged.connect(self.refine)
        self.category = Combo()
        self.category.addItem(tr("全部类型"))
        self.category.currentIndexChanged.connect(self.refine)
        self.only = QCheckBox(tr("仅违例"))
        self.only.toggled.connect(self.refine)
        self.reset_filter = button(tr("清除时钟组"), self.refine)
        self.reset_filter.hide()
        self.count = label("", MUTED)
        line.addWidget(self.query, 1)
        for w in (self.reset_filter, self.category, self.only, self.count):
            line.addWidget(w)
        layout.addLayout(line)
        self.paths = Grid(
            [tr("裕量 ns"), tr("类型"), tr("逻辑级"), tr("布线 %"), tr("扇出"), tr("发起端"), tr("捕获端")],
            [94, 110, 78, 84, 76, 301, 230],
        )
        self.paths.pick.connect(self.select_path)
        self.details = code_view()
        self.details.setMinimumHeight(90)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.addWidget(self.paths)
        split.addWidget(self.details)
        split.setSizes([250, 150])
        layout.addWidget(split, 1)
        links = row(spacing=8)
        links.addWidget(label(tr("路径数受报告参数限制。按综合网表名称推测源码搜索词。"), MUTED, 12), 1)
        self.from_btn = button(tr("搜索发起端"), lambda: self.search(True), image="search")
        self.to_btn = button(tr("搜索捕获端"), lambda: self.search(False), image="search")
        links.addWidget(self.from_btn)
        links.addWidget(self.to_btn)
        layout.addLayout(links)
        self.tabs.addTab(page, tr("关键路径"))
        self.group = Grid(
            [
                "WNS",
                "WHS",
                "WPWS",
                tr("建立失败"),
                tr("保持失败"),
                tr("发起时钟"),
                tr("捕获时钟"),
                tr("路径组"),
            ],
            [80, 80, 80, 95, 95, 224, 224],
        )
        self.group.doubleClicked.connect(self.drill)
        self.group.setToolTip(tr("双击时钟关系查看报告已列出的路径。"))
        self.check = Grid([tr("约束检查项"), tr("数量"), tr("复核方向")], [290, 110])
        self.clocks = Grid([tr("周期 ns"), tr("频率 MHz"), tr("波形 ns"), tr("时钟名称")], [110, 135, 210])
        self.resources = Grid(
            [tr("利用率 %"), tr("资源"), tr("使用"), tr("容量"), tr("行"), tr("来源文件")],
            [110, 270, 108, 110, 70],
        )
        self.rules = Grid(
            [tr("级别"), tr("规则"), tr("数量"), tr("说明"), tr("行"), tr("来源文件")],
            [153, 130, 75, 375, 64],
        )
        self.comparison = Grid(
            [tr("指标"), tr("本次"), tr("基准"), tr("变化量"), tr("说明")], [200, 110, 110, 110]
        )
        self.listing = code_view()
        for tab, name in (
            (self.group, tr("时钟关系")),
            (self.check, tr("约束覆盖")),
            (self.clocks, tr("时钟表")),
            (self.resources, tr("资源")),
            (self.rules, tr("规则")),
            (self.comparison, tr("版本对比")),
            (self.listing, tr("报告来源")),
        ):
            self.tabs.addTab(tab, name)
        self.note = label(
            tr("可打开工程目录下的实现报告，也可以手动选择外部报告。读取不会改动工程。"), MUTED, 12
        )
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        end = row(spacing=10)
        end.addWidget(self.note, 1)
        self.close_btn = button(tr("关闭"), self.reject)
        end.addWidget(self.close_btn)
        area.addLayout(end)
        self.ready()
        self.select_path(None)
        if initial:
            self.load(initial)
        elif self.files.count() > 1:
            self.files.setCurrentIndex(1)
            self.selected_file()

    def add(self, file):
        if self.files.findData(file) == -1:
            self.files.addItem(f"{file.parent.name}  /  {file.name}", file)

    def ready(self):
        on = self.job is None
        self.files.setEnabled(on)
        self.open_btn.setEnabled(on)
        for w in (self.save_btn, self.another, self.base_btn):
            w.setEnabled(on and self.report is not None)
        self.clear_btn.setVisible(bool(self.previous))
        self.clear_btn.setEnabled(on)
        self.close_btn.setText(tr("关闭") if on else tr("取消读取"))
        self.tabs.setEnabled(on and self.report is not None)

    def selected_file(self, *_):
        f = self.files.currentData()
        if f:
            self.load(f)

    def dialog(self, title):
        return QFileDialog.getOpenFileName(
            self,
            title,
            str(self.path.parent if self.path else self.root),
            tr("文本报告 (*.rpt *.txt);;所有文件 (*)"),
        )[0]

    def choose(self):
        if path := self.dialog(tr("打开时序报告")):
            self.load(Path(path))

    def compare(self):
        if path := self.dialog(tr("选择基准报告")):
            self.load(Path(path), compare=True)

    def clear_base(self):
        self.previous = None
        self.summary()
        self.ready()

    def attach(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            tr("附加报告（本次选择替换自动发现的附表）"),
            str(self.path.parent),
            tr("文本报告 (*.rpt *.txt)"),
        )
        if files:
            self.load(self.path, extras=[Path(x) for x in files])

    def load(self, f, compare=False, extras=None):
        if self.job:
            return
        f = Path(f)
        self.note.setText(tr("正在读取  ") + f.name)

        def work(emit, stop):
            attachments = ([] if compare else adjacent(f)) if extras is None else extras
            return read_bundle(f, attachments, stop.is_set), attachments

        def received(result):
            self.job = None
            if job.stopping.is_set():
                self.note.setText(tr("已取消。"))
            elif compare:
                self.previous = result[0]
                self.summary()
                self.tabs.setCurrentWidget(self.comparison)
            else:
                self.report, self.extra = result
                self.path = f
                self.add(f)
                self.files.setCurrentIndex(self.files.findData(f))
                self.files.setToolTip(str(f))
                self.populate()
            self.ready()

        def failure(exc):
            self.job = None
            self.files.setCurrentIndex(max(0, self.files.findData(self.path)))
            self.note.setText(
                (tr("保留上次结果。 ") if self.report else "") + (str(exc) or tr("已取消读取。"))
            )
            self.ready()

        job = self.job = Job(self, work, received, failure).start()
        self.ready()

    def populate(self):
        r = self.report
        self.query.clear()
        self.category.clear()
        self.category.addItems([tr("全部类型"), *sorted({p.kind for p in r.paths if p.kind})])
        self.only.setChecked(any(p.failed for p in r.paths))
        self.paths.fill(
            Entry(
                (display(p.slack), p.kind, p.levels, display(p.ratio, 1), p.fanout, p.start, p.end),
                p,
                RED if p.failed else GOLD if p.slack is None else MINT,
                " ".join([p.launch, p.capture, p.group, p.net]),
            )
            for p in r.paths
        )
        self.refine()
        self.group.fill(
            Entry(
                (
                    *[display(g.get(k)) for k in ("WNS", "WHS", "WPWS")],
                    *[g.get(k) for k in ("setup_failed", "hold_failed", "launch", "capture", "group")],
                ),
                g,
                RED if group_warning(g) else "",
            )
            for g in sorted(r.groups, key=lambda g: not group_warning(g))
        )
        self.check.fill(
            Entry((k, n, CHECKS.get(k, tr("请查阅原始报告。"))), k, GOLD if n else MINT)
            for k, n in sorted(r.checks.items(), key=lambda kv: -kv[1])
        )
        self.clocks.fill(Entry((c["period"], c["frequency"], c["waveform"], c["clock"]), c) for c in r.clocks)
        self.resources.fill(
            Entry(
                (c["percent"], c["name"], c["used"], c["capacity"], c["line"], c["file"]),
                c,
                GOLD if c["used"] >= 0.85 * c["capacity"] else "",
            )
            for c in r.resources
        )
        self.rules.fill(
            Entry(
                (x["severity"], x["code"], x["count"], x["detail"], x["line"], x["file"]),
                x,
                RED
                if x["severity"].startswith(("Critical", "Error"))
                else GOLD
                if "Warning" in x["severity"]
                else "",
            )
            for x in r.rules
        )
        for tab, text, n in (
            (self.group, tr("时钟关系"), len(r.groups)),
            (self.clocks, tr("时钟表"), len(r.clocks)),
            (self.check, tr("约束检查"), sum(v > 0 for v in r.checks.values())),
            (self.rules, tr("规则"), len(r.rules)),
            (self.resources, tr("资源"), len(r.resources)),
        ):
            index = self.tabs.indexOf(tab)
            self.tabs.setTabText(index, f"{text}  {n}" if n else text)
            self.tabs.setTabEnabled(index, bool(tab.count()))
        self.summary()
        self.tabs.setCurrentIndex(
            0 if r.paths else self.tabs.indexOf(self.check) if r.checks else self.tabs.count() - 1
        )

    def summary(self):
        r = self.report
        s = r.summary
        src = r.sources[0]
        self.head.setText(
            "    ·    ".join(x for x in (r.verdict, src.design, src.device, src.stage, src.date) if x)
        )
        self.head.setStyleSheet("color:" + (RED if r.violated else CYAN))
        diff, risks = differences(r, self.previous)
        for n, (a, b, c) in enumerate(self.cards):
            group_keys = SUMMARY_KEYS[4 * n : 4 * n + 4]
            k1, k2, k3, k4 = group_keys
            a.setText(tr("失败  {0} / {1}", display(s.get(k3), 0), display(s.get(k4), 0)))
            b.setText(f"{k1}   {display(s.get(k1))} ns")
            b.setStyleSheet(
                "color:"
                + (RED if (s.get(k1) or 0) < 0 or s.get(k3) else MINT if s.get(k1) is not None else MUTED)
            )
            delta = diff[4 * n]["change"] if diff else None
            change = f"    Δ {display(delta, signed=True)} ns" if delta is not None else ""
            c.setText(f"{k2}   {display(s.get(k2))} ns{change}")
        self.tabs.setTabEnabled(self.tabs.indexOf(self.comparison), bool(diff))
        if self.previous is None and self.tabs.currentWidget() is self.comparison:
            self.tabs.setCurrentWidget(self.listing)
        self.comparison.fill(
            Entry(
                (
                    d["metric"],
                    d["current"],
                    d["previous"],
                    d["change"],
                    TITLES[i // 4]
                    + "  ·  "
                    + [tr("最差裕量 ns"), tr("总负裕量 ns"), tr("失败端点数"), tr("总端点数")][i % 4],
                ),
                d,
                RED if (d["change"] or 0) * (-1 if i % 4 == 2 else 1) < 0 and i % 4 != 3 else "",
            )
            for i, d in enumerate(diff)
        )
        evidence = []
        for desc, doc in [(tr("本次"), r), (tr("基准"), self.previous)]:
            if not doc:
                continue
            for s0 in doc.sources:
                evidence += [
                    f"【{desc}】 {s0.name}",
                    f"{s0.design}     {s0.device} {s0.speed}     {s0.stage}     {s0.date}",
                    s0.tool,
                    s0.command,
                    f"SHA-256   {s0.sha256}",
                    "",
                ]
            evidence.extend(doc.warnings)
        evidence += risks
        self.listing.setPlainText("\n".join(evidence))
        base = tr("基准  {0}   ", self.previous.sources[0].name) if self.previous else ""
        issues = r.warnings + risks
        self.note.setText(
            base
            + (
                " · ".join(issues[:3])
                if issues
                else tr(
                    "双击时钟关系查看相关路径。报告可能来自不同阶段，请核实约束、构建版本与当前源码的对应关系。"
                )
            )
        )
        self.note.setToolTip("\n".join(issues))

    def refine(self, *_):
        if not self.report or not hasattr(self, "paths"):
            return
        self.reset_filter.hide()
        key = self.category.currentText() if self.category.currentIndex() > 0 else ""
        bad = self.only.isChecked()
        self.paths.filter(
            self.query.text(), lambda row: (not bad or row.item.failed) and (not key or row.item.kind == key)
        )
        self.count.setText(tr("{0} / {1} 条样本", self.paths.count(), len(self.report.paths)))

    def drill(self, *_):
        g = self.group.selected()
        if not g:
            return
        self.query.clear()
        self.only.setChecked(False)
        self.category.setCurrentIndex(0)
        self.paths.filter(
            "",
            lambda row: (
                row.item.launch == g["launch"]
                and row.item.capture == g["capture"]
                and (
                    (not g["group"] and row.item.group in ("", row.item.capture))
                    or row.item.group == g["group"]
                )
            ),
        )
        self.count.setText(tr("指定时钟组  ·  {0} 条", self.paths.count()))
        self.tabs.setCurrentIndex(0)
        self.reset_filter.show()
        if not self.paths.count():
            self.details.setPlainText(tr("报告中未列出该组的路径明细。请检查报告范围与最大路径数。"))

    def select_path(self, p):
        for w, pin in ((self.from_btn, p.start if p else ""), (self.to_btn, p.end if p else "")):
            w.setEnabled(bool(self.project and rtl_term(pin)))
            w.setToolTip(tr("工程内查找  ") + rtl_term(pin))
        if not p:
            self.details.clear()
            return
        self.details.setPlainText(
            "\n".join(
                [
                    tr(
                        "报告第 {0} 行    {1}    {2}   {3}    路径组  {4}",
                        p.line,
                        p.state,
                        p.kind,
                        p.corner,
                        p.group,
                    ),
                    tr("发起    {0}    ·    {1}", p.start, p.launch),
                    tr("捕获    {0}    ·    {1}", p.end, p.capture),
                    tr(
                        "要求    {0} ns     数据  {1} ns   逻辑  {2} ns   布线  {3} ns",
                        display(p.requirement),
                        display(p.delay),
                        display(p.logic),
                        display(p.route),
                    ),
                    tr(
                        "偏差    {0} ns     不确定度  {1} ns    高扇出网  {2}",
                        display(p.skew),
                        display(p.uncertainty),
                        p.net or "—",
                    ),
                    p.tip,
                ]
            )
        )

    def search(self, launch):
        p = self.paths.selected()
        if p and self.project:
            self.term = rtl_term(p.start if launch else p.end)
            if self.term:
                self.accept()

    def export(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr("选择导出目录（生成 timing.html、timing.json、timing.csv）"), str(self.root)
        )
        if not folder:
            return
        report, base = self.report, self.previous
        self.note.setText(tr("正在生成报告…"))

        def finish(note):
            self.job = None
            self.ready()
            self.note.setText(str(note))

        self.job = Job(
            self,
            lambda emit, c: timing_export(folder, report, base),
            lambda p: finish(tr("已导出  {0}", p)),
            finish,
        ).start()
        self.ready()
        self.close_btn.setText(tr("正在导出…"))

    def reject(self):
        if self.job:
            self.job.cancel()
            return
        super().reject()
