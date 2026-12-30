"""Preview and persist a selected XSim input set; restore previous settings on request."""

import json
from copy import deepcopy
from pathlib import Path

from PyQt5.QtCore import QSignalBlocker, Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QMessageBox,
    QTabWidget,
    QWidget,
)

from ..binding import MODEL_KINDS, commit, propose, revert
from ..i18n import tr
from ..runner import Tools
from .common import Job, Table, setup_dialog
from .dialogs import field
from .history import code_view
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, button, column, label, row


class BindingDialog(QDialog):
    def __init__(self, main, project, top):
        super().__init__(main)
        self.project = deepcopy(project)
        self.top = top
        self.plan = None
        self.job = None
        self.result = None
        self.intent = ""
        self.rows = {}
        area = setup_dialog(self, tr("XSim 仿真模型与 IP 绑定"), 1110, 710)
        self.head = label(tr("从 {0} 追踪仿真依赖…", top), TEXT, 15, QFont.DemiBold)
        self.head.setWordWrap(True)
        area.addWidget(self.head)
        self.progress = label(tr("正在核对现有模型…"), CYAN, 13)
        self.progress.setWordWrap(True)
        area.addWidget(self.progress)
        self.tabs = QTabWidget()
        page = QWidget()
        layout = column(page, (0, 9, 0, 0), 9)
        self.tabs.addTab(page, tr("候选输入"))
        line = row(spacing=9)
        self.filter = field(hint=tr("查找文件、模块、库名或类别"))
        self.filter.textChanged.connect(self.filter_rows)
        line.addWidget(self.filter, 1)
        self.only = QCheckBox(tr("仅看勾选"))
        self.only.toggled.connect(self.filter_rows)
        line.addWidget(self.only)
        line.addWidget(button(tr("恢复建议"), lambda: self.reset(True)))
        line.addWidget(button(tr("全部取消"), lambda: self.reset(False)))
        layout.addLayout(line)
        self.table = Table([tr("类别"), tr("名称"), tr("路径或逻辑库")], [142, 244])
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.itemChanged.connect(self.changed)
        self.table.currentCellChanged.connect(self.choose)
        layout.addWidget(self.table, 1)
        self.reason = label(tr("勾选后仅修改本工具的工程配置。"), MUTED, 12)
        self.reason.setWordWrap(True)
        self.reason.setMinimumHeight(45)
        self.reason.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.reason)
        self.risks = code_view()
        self.notes = code_view()
        self.delta = code_view()
        self.tabs.addTab(self.risks, tr("待核对"))
        self.tabs.addTab(self.delta, tr("拟加入配置"))
        self.tabs.addTab(self.notes, tr("扫描记录"))
        area.addWidget(self.tabs, 1)
        tip = label(
            tr(
                "按磁盘内容扫描。候选路径与版本请人工核对。应用时切换到 XSim，不改写 XPR，不运行 Tcl，不生成 IP。误选后可用“运行 → 撤回上次 IP 绑定”。"
            ),
            MUTED,
            12,
        )
        tip.setWordWrap(True)
        area.addWidget(tip)
        line = row(spacing=8)
        self.export = button(tr("导出方案…"), self.export_json, image="save")
        self.inspect = button(tr("打开来源"), self.open_source, image="open")
        line.addWidget(self.export)
        line.addWidget(self.inspect)
        line.addStretch()
        line.addWidget(button(tr("取消"), self.reject))
        self.apply = button(tr("应用到工程"), self.save)
        self.compile = button(tr("应用并检查 F7"), lambda: self.save(True), "primary", "check")
        line.addWidget(self.apply)
        line.addWidget(self.compile)
        area.addLayout(line)
        self.busy(True)
        tools = Tools.discover()
        cfg = self.project
        self.job = Job(
            self,
            lambda emit, stop: propose(cfg, top, tools, stop.is_set, emit),
            self.ready,
            self.fail,
            self.progress.setText,
        ).start()

    def busy(self, value):
        self.tabs.setEnabled(not value)
        for w in (self.apply, self.compile, self.export, self.inspect):
            w.setEnabled(not value)

    def ready(self, value):
        if not self.job:
            return
        self.job = None
        self.plan = value
        self.head.setText(value.summary())
        self.busy(False)
        self.tabs.setTabText(1, tr("待核对   {0}", len(value.review)))
        self.risks.setPlainText(
            "\n\n".join(value.review) or tr("当前扫描没有发现待核对项。请继续用 F7 检查库绑定。")
        )
        self.notes.setPlainText("\n\n".join(value.notes))
        with QSignalBlocker(self.table):
            for i, c in enumerate(value.choices):
                color = MINT if c.category in MODEL_KINDS else CYAN if c.chosen else GOLD
                n = self.table.add([c.category, c.name, c.source], i, color)
                cell = self.table.item(n, 0)
                cell.setFlags(cell.flags() | Qt.ItemIsUserCheckable)
                cell.setCheckState(Qt.Checked if c.chosen else Qt.Unchecked)
                self.rows[i] = cell
        if self.rows:
            self.table.setCurrentCell(0, 0)
        elif value.review:
            self.tabs.setCurrentIndex(1)
        self.choose()
        self.changed()

    def selected(self):
        return [i for i, c in self.rows.items() if c.checkState() == Qt.Checked]

    def reset(self, default):
        if not self.plan:
            return
        with QSignalBlocker(self.table):
            for i, c in self.rows.items():
                c.setCheckState(Qt.Checked if default and self.plan.choices[i].chosen else Qt.Unchecked)
        self.changed()

    def filter_rows(self, *_):
        if not self.plan:
            return
        q = self.filter.text().strip().casefold()
        for i, c in enumerate(self.plan.choices):
            visible = not self.only.isChecked() or self.rows[i].checkState() == Qt.Checked
            visible = visible and (not q or q in " ".join((c.name, c.category, c.source)).casefold())
            self.table.setRowHidden(i, not visible)

    def changed(self, *_):
        if not self.plan or self.job:
            return
        selected = self.selected()
        self.progress.setText(
            tr(
                "已选 {0} / {1} 项    ·    扫描 {2} 轮，按默认建议覆盖 {3} 个依赖名。手动调整后请重新检查。",
                len(selected),
                len(self.rows),
                self.plan.depth,
                self.plan.modules,
            )
        )
        changes = [tr("仿真器    XSim"), tr("仿真顶层    ") + self.top, ""]
        for i in selected:
            c = self.plan.choices[i]
            changes.append(
                f"+ {c.category}    {c.source}" + (f"  →  {c.name}" if c.category == tr("数据") else "")
            )
        self.delta.setPlainText("\n".join(changes))
        for w in (self.compile, self.apply):
            w.setEnabled(bool(selected) or self.project.options.backend != "XSim")
        self.filter_rows()

    def choose(self, *_):
        i = self.table.data_at()
        if i is None or not self.plan:
            self.inspect.setEnabled(False)
            return
        c = self.plan.choices[i]
        self.reason.setText(c.reason + "\n" + c.source)
        self.inspect.setEnabled(c.category in MODEL_KINDS or c.category == tr("数据"))

    def open_source(self):
        item = self.plan.choices[self.table.data_at()]
        self.intent = "open"
        self.result = self.project.path(item.source)
        self.accept()

    def fail(self, exc):
        if self.job is None:
            return
        self.job = None
        self.progress.setStyleSheet(f"color:{RED}")
        self.progress.setText(tr("未应用配置。") + str(exc))
        if self.plan:
            self.busy(False)
            self.choose()

    def export_json(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出 XSim 绑定方案"), str(self.project.root / "xsim-plan.json"), "JSON (*.json)"
        )
        if not path:
            return
        try:
            data = self.plan.export()
            data["selected"] = self.selected()
            dest = Path(path)
            if dest.suffix.lower() != ".json":
                raise ValueError(tr("请选择新的 .json 文件。"))
            with dest.open("x", encoding="utf-8") as out:
                json.dump(data, out, ensure_ascii=False, indent=2)
            self.progress.setText(tr("已导出配置方案。"))
        except (ValueError, OSError) as exc:
            self.progress.setText(str(exc))

    def save(self, checking=False):
        if not self.plan or self.job:
            return
        self.busy(True)
        self.progress.setText(tr("正在核对申请加入的文件与预览是否一致…"))
        plan, project, selected = self.plan, self.project, self.selected()

        def final(updated):
            if not self.job:
                return
            try:
                commit(project, updated)
            except (ValueError, OSError) as exc:
                self.fail(exc)
                return
            self.intent = "compile" if checking else "saved"
            self.result = updated
            self.job = None
            self.accept()

        self.job = Job(
            self, lambda _, stop: plan.apply(project, selected, cancel=stop.is_set), final, self.fail
        ).start()

    def reject(self):
        if self.job:
            self.job.cancel()
            self.job = None
        super().reject()


class BindingActions:
    def binding_plan(self):
        if not self.project or self.loading or self.running:
            return
        self.check_external()
        if any(e.document().isModified() for e in self.all_editors()):
            self.say(tr("请先保存或撤销未保存内容，再按磁盘版本检查 IP 绑定。"))
            return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.binding_plan)
            return
        dialog = BindingDialog(self, self.project, self.side.top.currentText().strip())
        if dialog.exec_():
            if dialog.intent == "open":
                self.open_file(dialog.result)
            else:
                self.open_project(
                    self.project.location,
                    refresh=True,
                    after=(lambda: self.launch(True)) if dialog.intent == "compile" else None,
                )
        dialog.deleteLater()

    def undo_binding(self):
        if not self.project or self.loading or self.running:
            return
        if (
            QMessageBox.question(
                self,
                tr("撤回上次 IP 绑定"),
                tr("将恢复应用方案前的工程选项。源码和原 XPR 将保持不变。"),
                QMessageBox.Yes | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            != QMessageBox.Yes
        ):
            return
        try:
            revert(self.project)
            self.reload_project()
        except (OSError, ValueError) as exc:
            self.warn(str(exc))
