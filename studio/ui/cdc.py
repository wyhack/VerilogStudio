"""RTL clock domain table, source navigation and explicit AI review handoff."""

from __future__ import annotations

from copy import deepcopy

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QDialog, QFileDialog, QSplitter, QTabWidget, QWidget

from ..cdc import CAVEAT, export, inspect
from ..hdl import Issue
from ..i18n import tr
from ..project import natural
from ..storage import digest, read_source
from .common import Job, setup_dialog
from .dialogs import field
from .grid import Entry, Grid
from .history import code_view
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, Combo, button, column, label, row


class ClockReview(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.project = deepcopy(main.project)
        self.memory = main.saved_text()
        self.index = main.index
        self.report = self.job = self.issue = None
        self.handoff = False
        area = setup_dialog(self, tr("RTL 跨时钟域检查"), 1100, 740)
        line = row(spacing=10)
        line.addWidget(label(tr("设计顶层"), TEXT, 15, QFont.DemiBold))
        self.top = Combo()
        self.top.addItems(sorted(self.index.modules, key=natural))
        self.top.setCurrentText(self.index.default_top(design=True))
        line.addWidget(self.top, 1)
        self.start = button(tr("分析当前内容"), self.run, "primary", "play")
        self.save = button(tr("导出报告…"), self.write, image="save")
        line.addWidget(self.start)
        line.addWidget(self.save)
        area.addLayout(line)
        self.head = label("", CYAN, 14, QFont.DemiBold)
        self.head.setWordWrap(True)
        area.addWidget(self.head)
        self.tabs = QTabWidget()
        page = QWidget()
        stack = column(page, (0, 9, 0, 0), 8)
        filters = row(spacing=9)
        self.search = field(hint=tr("搜索寄存器、实例、时钟或文件"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refine)
        self.level = Combo()
        self.level.addItems(
            [tr("跨域与驱动"), tr("仅优先"), tr("同步链候选"), tr("外部输入"), tr("全部路径")]
        )
        self.level.currentIndexChanged.connect(self.refine)
        self.counter = label("", MUTED)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.level)
        filters.addWidget(self.counter)
        stack.addLayout(filters)
        self.grid = Grid(
            [
                tr("级别"),
                tr("类型"),
                tr("源位宽"),
                tr("发起时钟"),
                tr("捕获时钟"),
                tr("发起对象"),
                tr("接收对象"),
            ],
            [90, 118, 80, 153, 153, 205, 194],
        )
        self.grid.pick.connect(self.picked)
        self.grid.doubleClicked.connect(lambda *_: self.go())
        self.info = code_view()
        self.info.setMinimumHeight(112)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.grid)
        split.addWidget(self.info)
        split.setSizes([214, 172])
        split.setChildrenCollapsible(False)
        stack.addWidget(split, 1)
        links = row(spacing=8)
        self.send = button(tr("预览 AI 排查"), lambda: self.go(ai=True), image="spark")
        self.send.setToolTip(tr("在助手中预览相关信号和接收端源码。手动发送前不会访问接口。"))
        self.origin = button(tr("跳到发起端"), lambda: self.go(launch=True), image="back")
        self.target = button(tr("跳到接收端"), self.go, image="forward")
        links.addWidget(self.send)
        links.addStretch()
        links.addWidget(self.origin)
        links.addWidget(self.target)
        stack.addLayout(links)
        self.tabs.addTab(page, tr("路径复核"))
        self.domains = Grid(
            [tr("采样时钟与边沿"), tr("寄存器写入数"), tr("涉及跨入 / 跨出")], [380, 180, 245]
        )
        self.domains.doubleClicked.connect(self.drill)
        self.tabs.addTab(self.domains, tr("时钟域"))
        self.notes = code_view()
        self.tabs.addTab(self.notes, tr("分析范围"))
        area.addWidget(self.tabs, 1)
        tip = label(CAVEAT, MUTED, 12)
        tip.setWordWrap(True)
        area.addWidget(tip)
        end = row(spacing=8)
        self.note = label("", GOLD, 13)
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        end.addWidget(self.note, 1)
        self.close_btn = button(tr("关闭"), self.reject)
        end.addWidget(self.close_btn)
        area.addLayout(end)
        self.ready()
        self.run()

    def ready(self):
        busy = self.job is not None
        self.start.setEnabled(not busy)
        self.save.setEnabled(not busy and bool(self.report))
        self.top.setEnabled(not busy)
        self.tabs.setEnabled(not busy and bool(self.report))
        self.close_btn.setText(tr("停止") if busy else tr("关闭"))

    def run(self):
        if self.job:
            return
        self.head.setText(tr("展开设计并追踪跨实例的连接…"))
        self.note.setText(tr("含编辑器未保存的设计内容。不会运行仿真或写入文件。"))
        top = self.top.currentText()
        project, memory, index = self.project, self.memory, self.index

        def work(emit, c):
            return inspect(project, top, memory, index, c.is_set)

        def receive(report):
            self.job = None
            self.report = report
            self.ready()
            self.populate()

        self.job = Job(self, work, receive, self.fail).start()
        self.ready()

    def fail(self, error):
        self.job = None
        self.head.setText(self.report.description if self.report else tr("没有可显示的结果"))
        self.note.setText((str(error) or tr("已停止。")) + (tr(" 保留上一轮结果。") if self.report else ""))
        self.ready()

    def populate(self):
        r = self.report
        self.head.setText(r.description)
        self.search.clear()
        self.level.setCurrentIndex(0)
        pref = r.top + "."
        self.grid.fill(
            Entry(
                (
                    v.level,
                    v.kind,
                    v.width,
                    v.source_clock.removeprefix(pref),
                    v.target_clock.removeprefix(pref),
                    v.src.removeprefix(pref),
                    v.dst.removeprefix(pref),
                ),
                v,
                {tr("优先"): RED, tr("复核"): GOLD, tr("来源待定"): MUTED}[v.level],
                " ".join([v.source.file, v.target.file, *v.via]),
            )
            for v in r.results
        )
        from collections import Counter

        active = [v for v in r.results if v.kind not in (tr("外部输入"), tr("多处驱动"), tr("相反边沿"))]
        enters = Counter(v.target_clock for v in active)
        leaves = Counter(v.source_clock for v in active)
        self.domains.fill(
            Entry((name, n, f"{enters[name]} / {leaves[name]}"), name, MINT)
            for name, n in sorted(r.domains.items())
        )
        self.notes.setPlainText(
            "\n".join(
                [
                    r.description,
                    tr("展开 {0} 个实例，读取 {1} 份源码。", r.instances, len(r.files)),
                    "",
                    *[tr("未完整覆盖    {0}   ×   {1}", k, count) for k, count in r.gaps.items()],
                    *([tr("达到检查上限，建议选择更小的子模块。")] if r.limited else []),
                    *r.errors,
                    *(
                        ["", tr("编译集其他文件的错误（未映射到追踪实例）"), *r.other_errors]
                        if r.other_errors
                        else []
                    ),
                    "",
                    tr("输入及规范化文本 SHA-256"),
                    "",
                    *[f"{k}    {v}" for k, v in r.files.items()],
                ]
            )
        )
        self.note.setText(
            tr(
                "展开错误 {0} 项，编译集其他错误 {1} 项，覆盖缺口 {2} 项。请先查看“分析范围”。",
                len(r.errors),
                len(r.other_errors),
                sum(r.gaps.values()),
            )
            if r.errors or r.other_errors or r.gaps or r.limited
            else tr("双击路径定位接收端，双击时钟域按该时钟过滤。")
        )
        self.refine()
        self.tabs.setCurrentIndex(0 if self.grid.count() else 2 if r.errors or r.gaps else 1)

    def refine(self, *_):
        if not self.report:
            return
        n = self.level.currentIndex()
        tests = (
            lambda f: f.kind != tr("外部输入"),
            lambda f: f.level == tr("优先"),
            lambda f: f.kind == tr("同步链候选"),
            lambda f: f.kind == tr("外部输入"),
            lambda f: True,
        )
        self.grid.filter(self.search.text(), lambda row: tests[n](row.item))
        self.counter.setText(tr("{0} / {1} 条", self.grid.count(), len(self.report.results)))

    def drill(self, *_):
        name = self.domains.selected()
        if name:
            self.level.setCurrentIndex(4)
            self.search.setText(name.removeprefix(self.report.top + "."))
            self.tabs.setCurrentIndex(0)

    def picked(self, v):
        self.origin.setEnabled(bool(v and v.source.file))
        self.target.setEnabled(bool(v and v.target.file))
        self.send.setEnabled(self.target.isEnabled())
        if not v:
            self.info.setPlainText(tr("当前筛选没有路径。可选择“外部输入”或查阅“分析范围”。"))
            return
        lines = [
            f"{v.kind}    {v.source_clock}   →   {v.target_clock}",
            tr("发起    ") + v.src + "     " + v.source.title(),
            tr("接收    ") + v.dst + "     " + v.target.title(),
        ]
        if v.via:
            lines.append(tr("经过    ") + " → ".join(v.via))
        if v.note:
            lines.append(v.note)
        self.info.setPlainText("\n".join(lines + ["", v.tip]))

    def go(self, launch=False, ai=False):
        v = self.grid.selected()
        if not v:
            return
        site = v.source if launch else v.target
        if not site.file:
            return
        try:
            path = self.project.path(site.file)
            content = self.memory[path] if path in self.memory else read_source(path)
            if digest(content.encode()) != self.report.files.get(site.file):
                raise ValueError(tr("源码与分析快照不同，先重新载入工程并检查。"))
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
            return
        self.handoff = ai
        self.issue = Issue(
            tr("警告") if v.level == tr("优先") else tr("提示"),
            path,
            site.line,
            self.info.toPlainText() + tr("\n请核对实际时钟关系和传输协议。"),
            source=tr("RTL 跨域检查"),
        )
        self.accept()

    def write(self):
        folder = QFileDialog.getExistingDirectory(
            self, tr("导出 cdc.html、cdc.json、cdc.csv"), str(self.project.root)
        )
        if folder:
            report = self.report

            def finish(p):
                self.job = None
                self.note.setText(tr("已导出  ") + str(p))
                self.ready()

            self.job = Job(self, lambda emit, c: export(folder, report), finish, self.fail).start()
            self.ready()

    def reject(self):
        if self.job:
            self.job.cancel()
            self.note.setText(tr("正在停止，等待当前解析步骤退出…"))
            return
        super().reject()
