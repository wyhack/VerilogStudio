"""Review active dependencies and old XSim exports side by side."""

from __future__ import annotations

import json
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
)

from ..audit import LEGEND, inspect
from ..audit_page import render
from ..dependencies import LABELS
from ..i18n import tr
from ..runner import Tools
from ..storage import atomic_write
from .common import Job, Table, setup_dialog
from .dialogs import field
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, button, font, label, row


class AuditDialog(QDialog):
    def __init__(self, parent, project, top, memory):
        super().__init__(parent)
        self.project = project
        self.top = top
        self.memory = memory
        self.intent = None
        self.report = None
        self.job = None
        self.tools = Tools.discover()
        ui = setup_dialog(self, tr("工程体检"), 1080, 690)
        self.heading = label("", TEXT, 15)
        self.heading.setWordWrap(True)
        ui.addWidget(self.heading)
        bar = row(spacing=7)
        self.filter = field(hint=tr("筛选名称、状态、实例或路径"))
        self.pending = QCheckBox(tr("仅看待核对项"))
        self.auto = button(tr("按顶层查找"), lambda: self.start())
        self.choose = button(tr("选择 .prj…"), self.open_manifest, "", "open")
        self.export = button(tr("导出报告…"), self.save, "primary", "save")
        bar.addWidget(self.filter, 1)
        for widget in (self.pending, self.auto, self.choose, self.export):
            bar.addWidget(widget)
        ui.addLayout(bar)
        self.tabs = QTabWidget()
        self.modules = Table(
            [tr("状态"), tr("模块"), tr("引用数"), tr("首处实例"), tr("定义、候选或 IP")], [125, 185, 75, 180]
        )
        self.paths = Table(
            [tr("清单状态"), tr("文件名"), tr("语言"), tr("逻辑库"), tr("行号"), tr("原始路径")],
            [108, 260, 78, 138, 60],
        )
        self.extra = Table([tr("编译集"), tr("文件名"), tr("路径")], [130, 250])
        for view, name in (
            (self.modules, tr("当前模块")),
            (self.paths, tr("XSim 导出记录")),
            (self.extra, tr("仅当前编译集")),
        ):
            view.setTextElideMode(Qt.ElideMiddle)
            view.currentCellChanged.connect(self.select)
            self.tabs.addTab(view, name)
        self.configuration = QPlainTextEdit()
        self.configuration.setReadOnly(True)
        self.configuration.setFont(font(14, mono=True))
        self.tabs.addTab(self.configuration, tr("配置与库"))
        self.tabs.currentChanged.connect(self.changed)
        ui.addWidget(self.tabs, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(font(13))
        self.detail.setFixedHeight(114)
        ui.addWidget(self.detail)
        controls = row(spacing=8)
        self.info = label(tr("仅读取项目与清单，未执行 Vivado 脚本。"), MUTED, 12)
        self.info.setWordWrap(True)
        controls.addWidget(self.info, 1)
        self.deps = button(tr("检查仿真依赖…"), lambda: self.finish("dependencies"), "", "tree")
        self.libs = button(tr("预填库设置…"), lambda: self.finish("libraries"))
        self.libs.setToolTip(tr("仅把识别的额外库名带入设置，核对并保存后才生效。"))
        self.jump = button(tr("定位源码"), lambda: self.finish("jump"), "", "code")
        for b in (self.deps, self.libs, self.jump, button(tr("关闭"), self.reject)):
            controls.addWidget(b)
        ui.addLayout(controls)
        self.filter.textChanged.connect(self.populate)
        self.pending.toggled.connect(self.populate)
        self.modules.cellDoubleClicked.connect(lambda *_: self.finish("jump"))
        self.extra.cellDoubleClicked.connect(lambda *_: self.finish("jump"))
        self.start()

    def open_manifest(self):
        file, _ = QFileDialog.getOpenFileName(
            self, tr("选择对应顶层导出的 XSim 文件"), str(self.project.root), tr("XSim 文件 (*.prj)")
        )
        if file:
            self.start(Path(file))

    def start(self, chosen=None):
        if self.job:
            return
        project, top, tools, memory = self.project, self.top, self.tools, self.memory
        self.heading.setText(tr("正在核对 ") + top + tr(" 的依赖与 XSim 导出记录…"))
        self.detail.setPlainText(tr("不加载或执行任何脚本，不发送工程内容。"))
        self.report = None
        self.busy(True)
        for view in (self.modules, self.paths, self.extra):
            view.setRowCount(0)
        self.configuration.clear()
        self.job = Job(
            self,
            lambda emit, stop: inspect(project, top, tools, memory, chosen, stop.is_set),
            lambda report: self.ready(report, bool(chosen)),
            self.failed,
        ).start()

    def busy(self, b):
        for w in (self.auto, self.choose, self.tabs, self.pending, self.filter):
            w.setEnabled(not b)
        self.export.setEnabled(bool(not b and self.report))
        self.deps.setEnabled(bool(not b and self.report))
        self.libs.setEnabled(bool(not b and self.report and self.report.libraries))
        self.jump.setEnabled(False)

    def failed(self, exc):
        self.job = None
        self.busy(False)
        self.heading.setText(tr("体检未完成"))
        self.detail.setPlainText(str(exc))

    def ready(self, report, manual):
        self.job = None
        self.report = report
        self.busy(False)
        self.heading.setText(report.summary())
        self.tabs.setTabText(0, tr("当前模块  {0}", len(report.deps.rows)))
        self.tabs.setTabText(1, tr("XSim 导出记录  {0}", len(report.rows)))
        self.tabs.setTabText(2, tr("仅当前编译集  {0}", len(report.current_only)))
        p = self.project
        warnings = report.unready + report.notes + p.warnings + report.deps.warnings
        lines = [
            tr("当前工程    ") + str(p.location),
            tr("仿真顶层    ") + self.top + "     ·     " + p.options.backend,
            tr("已配置的额外逻辑库    ") + ("、".join(p.options.xsim_libraries) or tr("无")),
            "",
            tr("配置与静态检查提示"),
            *(warnings or [tr("未发现额外提示。")]),
            "",
        ]
        if report.modified:
            lines += [tr("已包含编辑器未保存的内容"), *report.modified, ""]
        if report.manifests:
            lines += [tr("核对过的 Vivado 导出文件"), *[str(path) for path in report.manifests], ""]
        if report.libraries:
            lines += [tr("同目录展开脚本的额外逻辑库名（匹配当前顶层，需核对实际映射）"), *report.libraries]
        self.configuration.setPlainText("\n".join(lines))
        self.info.setText(tr("清单路径与当前模块分别核对。同名仅作为线索，未替换文件。"))
        self.filter.clear()
        self.pending.setChecked(False)
        self.populate()
        self.tabs.setCurrentIndex(1 if manual or report.missing else 0)
        self.changed()

    def changed(self, *_):
        self.filter.setEnabled(self.report is not None and self.tabs.currentIndex() != 3)
        self.pending.setEnabled(self.report is not None and self.tabs.currentIndex() < 2)
        self.select()

    def populate(self, *_):
        if not self.report:
            return
        query = self.filter.text().strip().casefold()
        p = self.project
        pending = self.pending.isChecked()
        a = self.report
        for table in (self.modules, self.paths, self.extra):
            table.setUpdatesEnabled(False)
            table.setRowCount(0)

        def show(values):
            return not query or query in " ".join(map(str, values)).casefold()

        for dep in a.deps.rows:
            if pending and dep.state in ("rtl", "bound_vhdl"):
                continue
            info = [
                LABELS[dep.state],
                dep.name,
                len(dep.sites),
                dep.sites[0].instance if dep.sites else tr("顶层"),
                p.rel(dep.location) if dep.location else "—",
            ]
            if show([*info, *(s.instance for s in dep.sites)]):
                tone = (
                    MINT
                    if dep.state in ("rtl", "bound_vhdl")
                    else RED
                    if dep.state in ("ip", "missing", "ambiguous", "blackbox")
                    else GOLD
                )
                self.modules.add(info, dep, tone)
        for entry in a.rows:
            if pending and entry.state in ("active", "vendor"):
                continue
            fields = entry.view(p)
            if show(fields):
                tone = (
                    MINT if entry.state == "active" else RED if entry.state in ("missing", "unsafe") else GOLD
                )
                filename = entry.reference.replace("\\", "/").rsplit("/", 1)[-1]
                self.paths.add([fields[0], filename, *fields[1:3], entry.line, entry.reference], entry, tone)
        for file in a.current_only:
            info = [tr("仅当前"), file.name, p.rel(file)]
            if show(info):
                self.extra.add(info, file, CYAN)
        for table in (self.modules, self.paths, self.extra):
            table.setUpdatesEnabled(True)
            if table.rowCount():
                table.setCurrentCell(0, 0)
        self.select()

    def select(self, *_):
        if not self.report:
            return
        self.destination = None
        tab = self.tabs.currentIndex()
        table = self.tabs.currentWidget()
        item = table.data_at() if tab != 3 else None
        text = [tr("没有符合当前筛选的记录。")]
        if tab == 0 and item:
            text = [
                item.name + "   ·   " + item.note,
                *[
                    tr(
                        "{0}.{1}    {2}    第 {3} 行",
                        s.parent,
                        s.instance,
                        self.project.rel(s.source),
                        s.line,
                    )
                    for s in item.sites
                ],
            ]
            if item.sites:
                self.destination = (item.sites[0].source, item.sites[0].line, 1)
            elif item.definition:
                self.destination = (item.definition, 1, 1)
        elif tab == 1 and item:
            text = [
                tr("{0}    第 {1} 行    ·    {2}", item.manifest.name, item.line, LEGEND[item.state]),
                str(item.path or item.reference),
            ]
            text.extend(tr("同名线索  ") + str(f) for f in item.candidates)
            if item.state == "missing":
                text.append(
                    tr("失效的导出条目可能来自历史目录。请在 Vivado 复核输出和顶层，必要时重新导出清单。")
                )
            if item.path in self.project.files and item.path.is_file():
                self.destination = (item.path, 1, 1)
        elif tab == 2 and item:
            text = [
                tr("该文件已列入当前编译集，但导出清单没有同路径条目。可能包含独立的测试平台。"),
                str(item),
            ]
            self.destination = (item, 1, 1)
        elif tab in (1, 2) and not self.report.manifests:
            text = [
                tr(
                    "当前顶层没有找到同名 XSim 清单。可选择 Vivado 生成的 *_vlog.prj 或 *_vhdl.prj，工具会查找同目录的配对文件。"
                )
            ]
        elif tab == 3:
            text = [
                tr(
                    "读取同目录展开脚本时只提取和当前顶层匹配的 -L 逻辑库名，不执行脚本。预填设置后请核对库版本和映射，确认保存才会修改本工具的工程配置。"
                )
            ]
        self.detail.setPlainText("\n".join(text))
        self.jump.setEnabled(bool(self.destination))

    def finish(self, intent):
        if not self.report or (intent == "jump" and not self.destination):
            return
        self.intent = intent
        self.accept()

    def reject(self):
        if self.job:
            self.job.cancel()
        super().reject()

    def save(self):
        if not self.report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("导出完整工程体检报告"),
            "audit.html",
            tr("离线网页 (*.html);;结构数据 (*.json);;清单路径 (*.csv)"),
        )
        if not path:
            return
        file = Path(path)
        try:
            if file.exists() or file.is_symlink():
                raise ValueError(tr("请选择新的文件名，避免覆盖同名报告或工程文件。"))
            if file.suffix.lower() == ".html":
                raw = render(self.report)
            elif file.suffix.lower() == ".json":
                raw = json.dumps(self.report.data(), ensure_ascii=False, indent=2).encode()
            elif file.suffix.lower() == ".csv":
                raw = self.report.csv()
            else:
                raise ValueError(tr("请使用 .html、.json 或 .csv 后缀。"))
            atomic_write(file, raw)
            self.info.setText(tr("已导出到 ") + str(file))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("导出失败"), str(exc))
