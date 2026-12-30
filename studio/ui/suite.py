"""Desktop regression planner and reproducible per-seed results."""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtGui import QDesktopServices, QFont, QKeySequence
from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QMessageBox,
    QShortcut,
    QSpinBox,
    QTabWidget,
    QWidget,
)

from ..i18n import tr
from ..project import natural
from ..runner import Result, Tools
from ..storage import disk_version, json_data
from ..suite import (
    AGAIN,
    RESULT_SCHEMA,
    SUCCESS,
    TITLES,
    Scenario,
    Suite,
    default_suite,
    read_report,
    retry_names,
    run_suite,
)
from .common import Job, Table, buttons, setup_dialog
from .dialogs import field
from .history import code_view
from .substitutions import RunInputs, describe_inputs
from .theme import CYAN, GOLD, MINT, MUTED, RED, TEXT, Combo, button, column, label, row


def describe(c):
    return "\n".join(
        [
            f"{c.name}   ·   {c.top}   /   {c.engine}",
            tr("超时 {0} 秒    ·    ", c.timeout)
            + (
                tr("只编译和展开")
                if c.check
                else tr("仿真并记录波形")
                if c.wave
                else tr("仿真，不自动记录波形")
            ),
            tr("宏        ") + ("  ".join(c.defines) or tr("沿用工程")),
            tr("运行参数  ") + ("  ".join(c.plusargs) or tr("沿用工程")),
            tr("模型数据  ") + describe_inputs(c.inputs),
            *c.inputs.substitutions,
            *c.inputs.resources,
            tr("随机种子  ") + ("  ".join(map(str, c.seeds)) or tr("不追加")),
        ]
    )


class CaseDialog(QDialog):
    def __init__(self, parent, case, tops, taken):
        super().__init__(parent)
        self.taken = taken
        self.value = None
        body = setup_dialog(self, tr("编辑回归用例"), 704, 620)
        form = QFormLayout()
        form.setVerticalSpacing(11)
        form.setHorizontalSpacing(17)
        self.name = field(case.name, tr("例如 采样缓存长测"))
        form.addRow(tr("用例名称"), self.name)
        self.top = Combo()
        self.top.setEditable(True)
        self.top.addItems(tops)
        self.top.setCurrentText(case.top)
        form.addRow(tr("测试顶层"), self.top)
        engine = row(spacing=10)
        self.backend = Combo()
        for name, value in (
            ("Icarus", "Icarus"),
            ("Vivado XSim", "XSim"),
            (tr("Icarus 与 XSim 交叉验证"), "both"),
        ):
            self.backend.addItem(name, value)
        self.backend.setCurrentIndex(self.backend.findData(case.engine))
        engine.addWidget(self.backend, 1)
        engine.addWidget(label(tr("超时"), MUTED))
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 86400)
        self.timeout.setValue(case.timeout)
        self.timeout.setSuffix(tr(" 秒"))
        engine.addWidget(self.timeout)
        form.addRow(tr("引擎"), engine)
        controls = row(spacing=18)
        self.enabled = QCheckBox(tr("启用用例"))
        self.enabled.setChecked(case.enabled)
        self.only = QCheckBox(tr("只编译和展开"))
        self.only.setChecked(case.check)
        self.wave = QCheckBox(tr("自动波形"))
        self.wave.setChecked(case.wave)
        for x in (self.enabled, self.only, self.wave):
            controls.addWidget(x)
        controls.addStretch()
        form.addRow("", controls)
        self.defines = code_view(editable=True)
        self.params = code_view(editable=True)
        self.defines.setPlaceholderText(tr("每行一个宏，例如 LONG_RUN 或 WIDTH=8"))
        self.params.setPlaceholderText(tr("每行一个，例如 +BURST=16"))
        self.defines.setPlainText("\n".join(case.defines))
        self.params.setPlainText("\n".join(case.plusargs))
        self.defines.setMinimumHeight(72)
        self.params.setMinimumHeight(72)
        form.addRow(tr("编译宏"), self.defines)
        form.addRow(tr("运行参数"), self.params)
        self.seeds = field(", ".join(map(str, case.seeds)), tr("例如 7, 23, 101"))
        form.addRow(tr("随机种子"), self.seeds)
        self.inputs = case.inputs
        self.inputs_button = button(describe_inputs(case.inputs) + "…", self.choose_inputs, image="box")
        self.inputs_button.setEnabled(bool(parent and getattr(parent, "project", None)))
        form.addRow(tr("模型与数据"), self.inputs_button)
        body.addLayout(form)
        self.note = label(
            tr(
                "每个种子单独运行，追加 +SEED=数值。测试平台需主动读取该参数。同名宏、参数覆盖工程默认值，其余沿用工程配置。"
            ),
            MUTED,
            12,
        )
        self.note.setWordWrap(True)
        body.addWidget(self.note)
        body.addLayout(buttons(self, tr("确定")))
        self.only.toggled.connect(self.sync)
        self.backend.currentIndexChanged.connect(self.sync)
        self.sync()
        self.name.selectAll()

    def choose_inputs(self):
        config = deepcopy(self.parent().project)
        from ..suite import _overrides

        config.options.defines = _overrides(
            config.options.defines, [s.strip() for s in self.defines.toPlainText().splitlines() if s.strip()]
        )
        dialog = RunInputs(
            self, config, self.backend.currentData(), self.top.currentText().strip(), self.inputs
        )
        if dialog.exec_():
            self.inputs = dialog.value
            self.inputs_button.setText(describe_inputs(self.inputs) + "…")
        dialog.deleteLater()

    def sync(self, *_):
        run = not self.only.isChecked()
        forced = run and self.backend.currentData() == "both"
        self.seeds.setEnabled(run)
        self.params.setEnabled(run)
        self.wave.setEnabled(run and not forced)
        if forced:
            self.wave.setChecked(True)

    def accept(self):
        def lines(view):
            return [s.strip() for s in view.toPlainText().splitlines() if s.strip()]

        try:
            seeds = (
                []
                if self.only.isChecked()
                else [int(x) for x in re.split(r"[,\s，]+", self.seeds.text()) if x]
            )
            option = Scenario(
                self.name.text().strip(),
                self.top.currentText().strip(),
                self.backend.currentData(),
                lines(self.defines),
                [] if self.only.isChecked() else lines(self.params),
                seeds,
                self.timeout.value(),
                self.wave.isChecked(),
                self.only.isChecked(),
                self.enabled.isChecked(),
                self.inputs,
            )
            option.validate()
            if option.name.casefold() in self.taken:
                raise ValueError(tr("该名称已存在。"))
        except ValueError as exc:
            self.note.setStyleSheet(f"color:{GOLD}")
            self.note.setText(str(exc))
            return
        self.value = option
        super().accept()


class SuiteDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.project = deepcopy(main.project)
        self.tops = sorted(main.index.modules, key=natural)
        self.dest = self.project.folder / "suite.json"
        self.sessions = self.project.folder / "regressions"
        try:
            self.dest_hash = disk_version(self.dest)
        except OSError:
            self.dest_hash = ""
        self.job = None
        self.report = self.folder = self.pick = None
        self.loaded = None
        self.saved = ""
        self.changed = False
        self.rows = []
        self.record = None
        self.completed = False
        body = setup_dialog(self, tr("回归方案与测试结果"), 1100, 704)
        top = row(spacing=10)
        top.addWidget(label(tr("回归方案"), TEXT, 16, QFont.DemiBold))
        self.title = field("", tr("输入方案名称"))
        top.addWidget(self.title, 1)
        self.load = button(tr("导入…"), self.import_plan, image="open")
        self.export = button(tr("导出…"), self.export_plan, image="save")
        self.save = button(tr("保存到工程"), self.persist)
        for w in (self.load, self.export, self.save):
            top.addWidget(w)
        body.addLayout(top)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs, 1)
        self.plan_tab()
        self.result_tab()
        self.message = label("", CYAN, 13)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body.addWidget(self.message)
        foot = row(spacing=9)
        self.stop = button(tr("停止"), self.cancel, "danger", "stop")
        self.stop.setEnabled(False)
        self.retry = button(tr("重跑未通过项"), self.again)
        self.close_btn = button(tr("关闭"), self.reject)
        self.run = button(tr("运行方案"), self.execute, "primary", "play")
        self.run.setDefault(False)
        self.stop.setToolTip(tr("取消队列等待或停止当前仿真，保留已完成记录。 Shift+F5"))
        foot.addWidget(button(tr("打开结果目录"), self.locate, image="open"))
        foot.addWidget(self.html)
        foot.addStretch()
        foot.addWidget(self.close_btn)
        foot.addWidget(self.stop)
        foot.addWidget(self.retry)
        foot.addWidget(self.run)
        body.addLayout(foot)
        QShortcut(QKeySequence("Shift+F5"), self, activated=self.cancel)
        self.title.textEdited.connect(self.dirty)
        self.fast.toggled.connect(self.dirty)
        self.load_start()
        self.load_recent()
        self.tabs.setCurrentIndex(0)
        self.notice()

    def plan_tab(self):
        page = QWidget()
        self.tabs.addTab(page, tr("测试配置"))
        layout = column(page, (0, 10, 0, 0), 9)
        bar = row(spacing=8)
        self.add_btn = button(tr("新用例"), lambda: self.edit("add"), image="add")
        bar.addWidget(self.add_btn)
        for title, action in (
            (tr("编辑"), lambda: self.edit("edit")),
            (tr("复制"), lambda: self.edit("clone")),
            (tr("上移"), lambda: self.move(-1)),
            (tr("下移"), lambda: self.move(1)),
            (tr("移除"), self.remove),
        ):
            bar.addWidget(button(title, action))
        bar.addStretch()
        self.fast = QCheckBox(tr("遇到未通过项即停止"))
        bar.addWidget(self.fast)
        layout.addLayout(bar)
        self.table = Table(
            [tr("状态"), tr("用例名称"), tr("顶层"), tr("引擎"), tr("任务数"), tr("种子或运行模式")],
            [74, 192, 196, 106, 76],
        )
        self.table.cellDoubleClicked.connect(lambda *_: self.edit("edit"))
        self.table.currentCellChanged.connect(self.describe)
        layout.addWidget(self.table, 1)
        self.details = code_view()
        self.details.setMaximumHeight(135)
        self.details.setMinimumHeight(110)
        layout.addWidget(self.details)
        hint = label(
            tr(
                "每项继承当前工程的编译集。相同顶层可设置多组宏、运行参数和种子。先保存源码，再按列表顺序执行。XSim 会按 CPU 负载排队。"
            ),
            MUTED,
            12,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

    def result_tab(self):
        page = QWidget()
        self.tabs.addTab(page, tr("回归结果"))
        layout = column(page, (0, 10, 0, 0), 9)
        bar = row(spacing=8)
        self.past = Combo()
        self.past.setMinimumWidth(270)
        self.past.currentIndexChanged.connect(self.show_session)
        bar.addWidget(label(tr("运行记录"), MUTED))
        bar.addWidget(self.past, 1)
        self.failed = QCheckBox(tr("仅未通过"))
        self.failed.toggled.connect(self.filter_results)
        bar.addWidget(self.failed)
        self.html = button(tr("查看 HTML 报告"), self.open_report)
        self.html.setEnabled(False)
        layout.addLayout(bar)
        self.states = Table(
            [tr("结果"), tr("用例 / 种子"), tr("引擎"), tr("耗时"), tr("与上次比较"), tr("首条自检或异常")],
            [114, 189, 105, 87, 150],
        )
        self.states.currentCellChanged.connect(self.select_row)
        self.states.cellDoubleClicked.connect(lambda *_: self.open_result(False))
        layout.addWidget(self.states, 1)
        self.log = code_view()
        self.log.setMaximumHeight(130)
        self.log.setMinimumHeight(90)
        layout.addWidget(self.log)
        actions = row(spacing=8)
        self.engine = Combo()
        self.engine.setMinimumWidth(132)
        actions.addWidget(self.engine)
        self.go_log = button(tr("打开日志"), lambda: self.open_result(True), "", "terminal")
        self.go_wave = button(tr("查看运行与波形"), lambda: self.open_result(False), "", "wave")
        actions.addWidget(self.go_log)
        actions.addWidget(self.go_wave)
        actions.addStretch()
        self.single = button(tr("单独重跑此项"), self.run_one)
        actions.addWidget(self.single)
        layout.addLayout(actions)
        self.select_row()

    def load_start(self):
        try:
            if self.dest.is_file():
                plan = Suite.read(self.dest)
            elif (self.project.root / "regression.json").is_file() and json_data(
                self.project.root / "regression.json"
            ).get("format") == "VerilogStudio.suite.1":
                plan = Suite.read(self.project.root / "regression.json")
            else:
                plan = default_suite(
                    self.project,
                    self.main.index.benches()[:256] or [self.main.side.top.currentText().strip()],
                )
        except (OSError, ValueError) as exc:
            plan = default_suite(self.project, [self.main.side.top.currentText().strip()])
            self.message.setText(str(exc))
        self.set_plan(plan)

    def set_plan(self, plan):
        self.title.setText(plan.name)
        self.fast.setChecked(plan.fail_fast)
        self.rows = list(plan.cases)
        self.fill()
        self.saved = plan.identity
        self.changed = False

    def current_plan(self):
        return Suite(self.title.text().strip(), self.rows.copy(), self.fast.isChecked())

    def fill(self, selected=0):
        self.table.setRowCount(0)
        for c in self.rows:
            info = tr("仅编译") if c.check else ", ".join(map(str, c.seeds)) or tr("单次仿真")
            self.table.add(
                [tr("启用") if c.enabled else tr("停用"), c.name, c.top, c.engine, len(list(c.jobs())), info],
                c,
                MINT if c.enabled else MUTED,
            )
        if self.rows:
            self.table.setCurrentCell(min(selected, len(self.rows) - 1), 0)
        self.describe()

    def describe(self, *_):
        case = self.table.data_at()
        self.details.setPlainText(describe(case) if case else "")

    def notice(self):
        try:
            plan = self.current_plan()
            jobs = plan.expand()
            count = sum(len(j.engines) for j in jobs)
            self.message.setText(
                tr("{0} 项测试    ·    {1} 次引擎运行", len(jobs), count)
                + (tr("    ·    当前方案未保存") if self.changed else tr("    ·    可导出 JSON 与团队共享"))
            )
            self.run.setEnabled(self.job is None)
            self.retry.setEnabled(
                bool(
                    not self.job
                    and self.report
                    and self.report.get("identity") == plan.identity
                    and any(r["status"] in AGAIN for r in self.report["cases"])
                )
            )
        except ValueError as exc:
            self.run.setEnabled(False)
            self.retry.setEnabled(False)
            self.message.setText(str(exc))

    def dirty(self, *_):
        self.changed = True
        self.notice()

    def edit(self, operation):
        idx = self.table.currentRow()
        if operation != "add" and idx < 0:
            return
        if operation == "add":
            selected = self.main.side.top.currentText().strip()
            value = Scenario(
                tr("用例 {0}", len(self.rows) + 1),
                selected,
                self.project.options.backend,
                timeout=self.project.options.timeout,
            )
        else:
            value = deepcopy(self.rows[idx])
            if operation == "clone":
                from dataclasses import replace

                value = replace(value, name=value.name + tr(" 副本"))
        taken = {c.name.casefold() for i, c in enumerate(self.rows) if operation != "edit" or i != idx}
        dlg = CaseDialog(self, value, self.tops, taken)
        if dlg.exec_():
            if operation == "edit":
                self.rows[idx] = dlg.value
            else:
                idx = len(self.rows)
                self.rows.append(dlg.value)
            self.fill(idx)
            self.dirty()
        dlg.deleteLater()

    def move(self, step):
        i = self.table.currentRow()
        if i >= 0 and 0 <= i + step < len(self.rows):
            self.rows.insert(i + step, self.rows.pop(i))
            self.fill(i + step)
            self.dirty()

    def remove(self):
        i = self.table.currentRow()
        if i >= 0:
            self.rows.pop(i)
            self.fill(i)
            self.dirty()

    def persist(self):
        try:
            plan = self.current_plan()
            self.dest_hash = plan.save(self.dest, expected_hash=self.dest_hash)
            self.saved = plan.identity
            self.changed = False
            self.notice()
            self.message.setText(tr("已保存    {0}", self.dest))
            return True
        except (ValueError, OSError) as exc:
            self.message.setText(str(exc))
            return False

    def discard_ok(self):
        if not self.changed or self.current_plan().identity == self.saved:
            return True
        choice = QMessageBox.question(
            self,
            tr("方案尚未保存"),
            tr("将当前方案保存到工程？"),
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        return choice == QMessageBox.Discard or choice == QMessageBox.Save and self.persist()

    def import_plan(self):
        if not self.discard_ok():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("导入回归方案"), str(self.project.root), "JSON (*.json)"
        )
        if path:
            try:
                previous = self.saved
                self.set_plan(Suite.read(path))
                self.saved = previous
                self.dirty()
                self.tabs.setCurrentIndex(0)
            except (ValueError, OSError) as exc:
                self.message.setText(str(exc))

    def export_plan(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出回归方案"), str(self.project.root / "regression.json"), "JSON (*.json)"
        )
        if path:
            try:
                self.current_plan().save(path)
                self.message.setText(tr("已导出到 ") + path)
            except (ValueError, OSError) as exc:
                self.message.setText(str(exc))

    def load_recent(self):
        self.past.blockSignals(True)
        self.past.clear()
        if self.sessions.is_dir():
            for folder in sorted(self.sessions.iterdir(), reverse=True):
                path = folder / "summary.json"
                if (
                    not re.fullmatch(r"\d{8}-\d{6}-\d{6}-[0-9a-f]{6}", folder.name)
                    or not path.is_file()
                    or not path.resolve().is_relative_to(self.sessions.resolve())
                    or path.stat().st_size > 12 * 1024 * 1024
                ):
                    continue
                data = json_data(path)
                if data.get("format") != RESULT_SCHEMA or data.get("location") != str(self.project.location):
                    continue
                name = str(data.get("name", ""))[:60]
                time = str(data.get("started", ""))[:19].replace("T", " ")
                verdict = TITLES.get(str(data.get("status", "")), tr("未读完"))
                self.past.addItem(f"{time}     {verdict}    ·    {name}", folder)
                if self.past.count() >= 40:
                    break
        self.past.blockSignals(False)
        if self.past.count():
            self.show_session()

    def show_session(self, *_):
        if self.job:
            return
        self.folder = self.past.currentData()
        if self.folder:
            try:
                info = read_report(self.folder / "summary.json", self.project.location)
                if (
                    info.get("format") != RESULT_SCHEMA
                    or info.get("location") != str(self.project.location)
                    or len(info.get("cases", [])) > 256
                ):
                    raise ValueError(tr("回归记录与当前工程不匹配。"))
                self.report = info
                self.fill_results()
                self.notice()
                self.stats()
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
                self.report = None
                self.states.setRowCount(0)
                self.message.setText(tr("当前记录无法完整读取，请选择另一次运行。"))
                self.html.setEnabled(False)
                self.retry.setEnabled(False)
                return
        self.html.setEnabled(bool(self.folder and (self.folder / "report.html").is_file()))

    def stats(self):
        r = self.report
        if not r:
            return
        counts = r.get("counts", {})
        value = "    ·    ".join(f"{TITLES.get(key, key)} {n}" for key, n in counts.items())
        if r.get("status") == "running":
            value = tr("记录尚未完结，可能仍在运行或此前意外退出")
        self.message.setText(
            tr(
                "{0}    ·    总计 {1:.2f} 秒    ·    排队及采样 {2:.2f} 秒",
                value,
                r.get("seconds", 0),
                r.get("queue_wait", 0),
            )
        )

    def fill_results(self):
        self.states.setRowCount(0)
        cases = self.report["cases"]
        for n, r in enumerate(cases):
            self.write_row(n, r)
        self.filter_results()
        if cases:
            index = next((j for j, r in enumerate(cases) if r["status"] in AGAIN), 0)
            self.states.setCurrentCell(index, 0)
        self.select_row()

    def write_row(self, n, r):
        from PyQt5.QtGui import QColor
        from PyQt5.QtWidgets import QTableWidgetItem

        prev = r.get("previous")
        prior = TITLES.get(prev, "—")
        if "same_inputs" in r:
            prior += " · " + (tr("同输入") if r["same_inputs"] else tr("有变更"))
        state = r["status"]
        color = (
            MINT
            if state in SUCCESS
            else RED
            if state in ("failed", "error")
            else CYAN
            if state == "running"
            else GOLD
        )
        if n >= self.states.rowCount():
            self.states.insertRow(n)
        for i, t in enumerate(
            [TITLES[state], r["case"], r["engine"], f"{r['seconds']:.2f} s", prior, r["note"]]
        ):
            item = QTableWidgetItem(str(t))
            item.setToolTip(str(t))
            if i == 0:
                item.setForeground(QColor(color))
            self.states.setItem(n, i, item)
        self.states.setRowHidden(n, self.failed.isChecked() and state in SUCCESS)
        if self.states.currentRow() == n:
            self.select_row()

    def filter_results(self, *_):
        if self.report:
            for i, r in enumerate(self.report["cases"]):
                self.states.setRowHidden(i, self.failed.isChecked() and r["status"] in SUCCESS)

    def chosen(self):
        n = self.states.currentRow()
        if self.report and 0 <= n < len(self.report["cases"]):
            return self.report["cases"][n]
        return None

    def select_row(self, *_):
        self.engine.clear()
        rowinfo = self.chosen()
        ready = not self.job and rowinfo and rowinfo.get("runs")
        self.go_log.setEnabled(bool(ready))
        self.go_wave.setEnabled(bool(ready))
        self.single.setEnabled(
            bool(rowinfo and not self.job and self.report.get("identity") == self.current_plan().identity)
        )
        if not rowinfo:
            self.log.clear()
            return
        for r in rowinfo["runs"]:
            self.engine.addItem(r["engine"], r)
        self.log.setPlainText(
            "\n".join(
                [
                    f"{rowinfo['case']}    ·    {rowinfo['top']}    ·    " + TITLES[rowinfo["status"]],
                    tr("宏和参数    ") + ("   ".join(rowinfo["defines"] + rowinfo["plusargs"]) or tr("无")),
                    *[
                        f"{r['engine']}    {r['stage']}    {r['marker'] or TITLES.get(r['status'], '')}"
                        for r in rowinfo["runs"]
                    ],
                    rowinfo.get("comparison", {}).get("note", "") or rowinfo.get("note", ""),
                ]
            )
        )

    def open_result(self, log_only):
        item = self.engine.currentData()
        if not item or not self.folder or self.job:
            return
        try:
            path = (self.folder / item["folder"]).resolve()
            if not path.is_relative_to(self.folder.resolve() / "runs") or not path.is_dir():
                raise ValueError(tr("运行目录已移动或不可用。"))
            record = Result.restore(path)
            if not record:
                raise ValueError(tr("未找到完整的该次运行记录。"))
            if not self.discard_ok():
                return
            self.record = (record, log_only)
            self.accept()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.message.setText(str(exc))

    def open_report(self):
        if self.folder:
            path = (self.folder / "report.html").resolve()
            if path.is_file() and path.parent == self.folder.resolve() and path.suffix == ".html":
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def locate(self):
        if self.folder:
            self.main.locate(self.folder)
        else:
            self.message.setText(tr("请先运行方案。"))

    def run_one(self):
        value = self.chosen()
        if value and self.report and self.report.get("identity") == self.current_plan().identity:
            self.execute([value["case"]])
        else:
            self.message.setText(tr("所选记录对应另一版方案。请先导入该结果目录的 suite.json。"))

    def again(self):
        try:
            names = retry_names(self.current_plan(), self.report, self.project.location)
            self.execute(names)
        except ValueError as exc:
            self.message.setText(str(exc))

    def active(self, on):
        self.tabs.setTabEnabled(0, not on)
        for w in (self.title, self.load, self.export, self.save, self.close_btn, self.past):
            w.setEnabled(not on)
        self.stop.setEnabled(on)
        self.run.setEnabled(not on)
        self.retry.setEnabled(False)
        self.html.setEnabled(False)
        self.select_row()

    def execute(self, names=None):
        if self.job:
            return
        try:
            plan = self.current_plan()
            plan.expand()
            if self.project.list_changed():
                raise ValueError(tr("编译清单已变化，请关闭窗口并重新载入。"))
            old = self.report if self.report and self.report.get("identity") == plan.identity else None
            if not self.persist():
                return
            tools = Tools.discover()
            self.failed.setChecked(False)
            self.message.setText(tr("检查方案和编译输入…"))

            def work(emit, cancel):
                return run_suite(
                    self.project,
                    plan,
                    self.sessions,
                    selected=names,
                    baseline=old,
                    cancel=cancel,
                    event=lambda k, v: emit((k, v)),
                    tools=tools,
                )

            self.job = Job(self, work, self.suite_finished, self.fail, self.event_data).start()
            self.active(True)
            self.tabs.setCurrentIndex(1)
        except (OSError, ValueError) as exc:
            self.message.setText(str(exc))

    def event_data(self, evt):
        kind, value = evt
        if kind == "status":
            self.message.setText(value)
        elif kind == "begin":
            path, self.report = value
            self.folder = Path(path)
            self.fill_results()
        elif kind == "row":
            n, r = value
            self.report["cases"][n] = r
            self.write_row(n, r)
            if r["status"] == "running":
                self.states.setCurrentCell(n, 0)

    def suite_finished(self, result):
        self.job = None
        self.folder, self.report = result
        self.active(False)
        self.load_recent()
        self.completed = True
        self.stats()

    def fail(self, exc):
        self.job = None
        self.active(False)
        self.notice()
        self.message.setText(tr("运行未完成。") + str(exc))
        self.tabs.setCurrentIndex(0)

    def cancel(self):
        if self.job:
            self.job.cancel()
            self.stop.setEnabled(False)
            self.message.setText(tr("正在停止，保留已完成结果…"))

    def reject(self):
        if self.job:
            self.cancel()
            return
        if self.discard_ok():
            super().reject()


class SuiteActions:
    def open_suite(self):
        if not self.project or self.running or self.loading:
            return
        self.check_external()
        if any(e.document().isModified() for e in self.all_editors()):
            if (
                QMessageBox.question(
                    self,
                    tr("回归测试使用已保存源码"),
                    tr("保存当前编辑内容后打开回归窗口？"),
                    QMessageBox.Save | QMessageBox.Cancel,
                    QMessageBox.Save,
                )
                != QMessageBox.Save
            ):
                return
            if not self.save_all():
                return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.open_suite)
            return
        dialog = SuiteDialog(self)
        dialog.exec_()
        if dialog.record:
            record, log_only = dialog.record
            self.results.show_record(record, log_only=log_only, failure=record.failure_fs is not None)
            self.say(tr("已载入回归用例的运行记录。"))
        elif dialog.completed:
            self.say(dialog.message.text())
        dialog.deleteLater()
