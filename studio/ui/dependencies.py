"""Inspect module dependencies and choose explicit local fixes without modifying a Vivado project."""

from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QCheckBox, QDialog, QFileDialog, QMessageBox, QPlainTextEdit

from ..dependencies import LABELS, inventory
from ..i18n import tr
from ..runner import Tools
from ..storage import atomic_write
from .common import Job, Table, setup_dialog
from .dialogs import field
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, Combo, button, font, label
from .theme import row as horizontal


class DependencyDialog(QDialog):
    def __init__(self, parent, project, top, memory):
        super().__init__(parent)
        self.project = project
        self.report = None
        self.intent = None
        self.target = None
        ui = setup_dialog(self, tr("检查仿真依赖"), 1010, 650)
        self.heading = label(tr("{0}   ·   正在按模块例化关系检查工程…", top), TEXT, 14)
        self.heading.setWordWrap(True)
        ui.addWidget(self.heading)
        bar = horizontal(spacing=8)
        self.filter = field(hint=tr("按模块名、实例名或文件名筛选"))
        bar.addWidget(self.filter, 1)
        self.pending = QCheckBox(tr("隐藏已加入项"))
        self.export = button(tr("导出 CSV"), self.save_csv, "", "save")
        self.export.setEnabled(False)
        bar.addWidget(self.pending)
        bar.addWidget(self.export)
        ui.addLayout(bar)
        self.table = Table(
            [tr("状态"), tr("模块"), tr("引用数"), tr("首处实例"), tr("定义或模型路径")], [122, 174, 70, 174]
        )
        self.table.setTextElideMode(Qt.ElideMiddle)
        ui.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(72)
        self.details.setMaximumHeight(105)
        self.details.setFont(font(13))
        self.details.setPlainText(tr("本次只读分析，不执行工程脚本。"))
        ui.addWidget(self.details)
        controls = horizontal(spacing=7)
        self.sites = Combo()
        self.sites.setToolTip(tr("选择引用此模块的实例"))
        controls.addWidget(self.sites, 1)
        self.link = button(tr("定位例化"), lambda: self.finish("site"), "", "code")
        self.preview = button(tr("查看来源"), lambda: self.finish("open"), "", "open")
        self.ai = button(tr("AI 排查预览"), lambda: self.finish("ask"), "", "spark")
        self.attach = button(tr("加入编译"), lambda: self.finish("add"), "primary")
        self.attach.setToolTip(tr("仅修改本工具的工程设置，不会改写 XPR 或编译清单。请先确认候选文件。"))
        for b in (self.link, self.preview, self.ai, self.attach):
            controls.addWidget(b)
        ui.addLayout(controls)
        note = label(
            tr(
                "按源码中的例化位置统计，尚未展开 generate。模型候选、原语及黑盒仍需用仿真器核实。加入编译只更新本工具的本地配置。"
            ),
            MUTED,
            12,
        )
        note.setWordWrap(True)
        ui.addWidget(note)
        self.filter.textChanged.connect(self.populate)
        self.pending.toggled.connect(self.populate)
        self.table.currentCellChanged.connect(self.select)
        self.table.cellDoubleClicked.connect(
            lambda i, _: self.finish("site" if self.sites.count() else "open")
        )
        self.select()
        tools = Tools.discover()
        self.job = Job(
            self,
            lambda emit, stop: inventory(project, top, tools, memory, stop.is_set),
            self.ready,
            self.failed,
        ).start()

    def ready(self, report):
        self.job = None
        self.report = report
        extra = tr("    ·    解析提示 {0}", len(report.warnings)) if report.warnings else ""
        self.heading.setText(report.top + "    /    " + report.summary() + extra)
        self.heading.setToolTip("\n".join(report.warnings[:20]))
        self.export.setEnabled(True)
        self.populate()

    def failed(self, error):
        self.job = None
        self.heading.setText(tr("检查未完成"))
        self.details.setPlainText(str(error))

    def populate(self, *args):
        if not self.report:
            return
        query = self.filter.text().strip().casefold()
        self.table.setRowCount(0)
        self.table.setUpdatesEnabled(False)
        for row in self.report.rows:
            if self.pending.isChecked() and row.state in ("rtl", "bound_vhdl"):
                continue
            terms = [row.name, LABELS[row.state], str(row.location or ""), *[s.instance for s in row.sites]]
            if query and not any(query in term.casefold() for term in terms):
                continue
            first = row.sites[0].instance if row.sites else tr("顶层")
            location = self.project.rel(row.location) if row.location else "—"
            tone = {
                "rtl": MINT,
                "bound_vhdl": MINT,
                "wrapper": CYAN,
                "primitive": CYAN,
                "missing": RED,
                "ambiguous": RED,
                "blackbox": RED,
            }.get(row.state, GOLD)
            self.table.add([LABELS[row.state], row.name, len(row.sites), first, location], row, tone)
        self.table.setUpdatesEnabled(True)
        if self.table.rowCount():
            self.table.setCurrentCell(0, 0)
        self.select()

    def select(self, *args):
        item = self.table.data_at()
        self.sites.clear()
        if item:
            for site in item.sites:
                self.sites.addItem(
                    tr(
                        "{0}.{1}    ·    {2}   第 {3} 行",
                        site.parent,
                        site.instance,
                        site.source.name,
                        site.line,
                    ),
                    site,
                )
            lines = [item.name + "    ·    " + item.note]
            if item.model or item.definition:
                lines.append(str(item.model or item.definition))
            lines.extend(tr("关联文件  ") + str(p) for p in item.sources)
            self.details.setPlainText("\n".join(lines))
        elif self.report:
            self.details.setPlainText(tr("没有符合当前筛选的模块。"))
        self.sites.setEnabled(bool(self.sites.count()))
        self.link.setEnabled(bool(self.sites.count()))
        self.ai.setEnabled(bool(self.sites.count()))
        self.preview.setEnabled(bool(item and (item.model or item.definition) and item.location.is_file()))
        self.attach.setEnabled(bool(item and item.attachable))
        self.attach.setText(
            tr("加入并使用 XSim") if item and item.state in ("vhdl", "netlist") else tr("加入编译")
        )

    def finish(self, intent):
        item = self.table.data_at()
        if not item:
            return
        if intent in ("ask", "site") and self.sites.currentData():
            self.target = (item, self.sites.currentData())
        elif intent == "add" and self.attach.isEnabled():
            self.target = item
        elif intent == "open" and self.preview.isEnabled():
            self.target = item.location
        else:
            return
        self.intent = intent
        self.accept()

    def save_csv(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出全部依赖和实例"), "dependencies.csv", "CSV (*.csv)"
        )
        if not path or not self.report:
            return
        try:
            if Path(path).suffix.lower() != ".csv":
                raise ValueError(tr("请选择独立的 .csv 文件。"))
            atomic_write(Path(path), self.report.csv(self.project))
            self.details.setPlainText(tr("已导出所有依赖和引用实例到 ") + str(path))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("导出失败"), str(exc))

    def reject(self):
        if self.job:
            self.job.cancel()
        super().reject()
