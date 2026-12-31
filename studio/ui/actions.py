"""Simulation and analysis orchestration for the desktop."""

from __future__ import annotations

import csv
import io
import subprocess
from copy import deepcopy
from pathlib import Path

from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QApplication, QFileDialog

from ..constraints import ports_for, review
from ..crosscheck import crosscheck
from ..dependencies import LABELS, stub, vhdl_entity
from ..diagnostics import Collection
from ..hdl import Issue, inspect_file
from ..i18n import tr
from ..netlist import global_block
from ..project import VHDL, natural
from ..runner import STATUS, Tools, tool_environment
from ..semantic import analyze
from ..simulate import Run
from ..storage import atomic_write, log_tail, read_source
from .audit import AuditDialog
from .common import Job
from .dependencies import DependencyDialog
from .dialogs import Paths, Picker
from .panels import TONES, LogRelay
from .snapshot import SnapshotDialog
from .theme import CYAN, DIM, GOLD, MINT, RED, icon


class WorkActions:
    def side_command(self, key, value):
        commands = {
            "new": lambda: self.create_source(value),
            "open": self.open_folder,
            "refresh": self.reload_project,
            "outline": lambda: self.show_side(2),
            "settings": self.settings,
            "suite": self.open_suite,
            "jump": lambda: self.jump(value),
            "instance": lambda: self.generate("instance", value),
            "bench": lambda: self.generate("bench", value),
            "add": lambda: self.choose_file(True),
            "copy_path": lambda: QApplication.clipboard().setText(str(value)),
            "locate": lambda: self.locate(value),
        }
        if key in commands:
            commands[key]()
            return
        if not self.project or self.running:
            return
        cfg = self.project.options
        if key == "sim_top":
            self.change_config(value, cfg.backend)
        elif key == "design_top":
            cfg.design = value
            self.persist_config()
            self.say(tr("设计顶层  ") + value)
        elif key == "exclude":
            rel = self.project.rel(value)
            if rel in cfg.excluded:
                cfg.excluded.remove(rel)
            else:
                cfg.excluded.append(rel)
            self.persist_config()
            self.refresh_tree()

    def refresh_problems(self):
        if not self.index:
            return
        self.issues = list(
            dict.fromkeys([*self.run_issues, *self.semantic_issues, *self.pin_issues, *self.index.issues])
        )
        self.results.set_problems(
            self.issues, getattr(self, "issue_counts", None) if self.run_issues else None
        )
        for ed in self.all_views():
            ed.set_issues(self.issues)
        errors = self.results.error_count
        notes = len(self.issues) - errors
        self.errors.setText(" " + str(errors))
        self.notes.setText(" " + str(notes))
        self.errors.setIcon(icon("error", RED if errors else DIM, 14))
        self.notes.setIcon(icon("warning", GOLD if notes else DIM, 14))
        self.results.problems.setToolTip(
            tr("双击定位源码，右键可预览 AI 排查请求。语法和规范提示来自静态分析，最终以当前仿真器为准。")
        )

    def busy_ui(self, state):
        for w in [self.run_button, self.check_button, self.side.top, self.side.backend, self.side.run_batch]:
            w.setEnabled(not state)
        self.stop_button.setEnabled(bool(self.running))
        self.editor_splitter.setEnabled(not bool(self.loading))
        self.update_web_config()
        for item in self.blocked_actions:
            item.setEnabled(not state)

    def audit_project(self):
        if self.running or self.loading or not self.project:
            return
        if self.project.filelist and any(
            e.path in self.project.manifests and e.document().isModified() for e in self.all_editors()
        ):
            self.say(tr("请先保存编译清单，随后重新体检。"))
            return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.audit_project)
            return
        self.check_external()
        dlg = AuditDialog(self, self.project, self.side.top.currentText().strip(), self.saved_text())
        if dlg.exec_():
            if dlg.intent == "jump":
                self.jump(dlg.destination)
            elif dlg.intent == "dependencies":
                self.inspect_dependencies()
            elif dlg.intent == "libraries":
                self.settings(4, suggested=dlg.report.libraries)
        dlg.deleteLater()

    def inspect_dependencies(self):
        if self.running or self.loading or not self.project:
            return
        if self.project.filelist and any(
            e.path in self.project.manifests and e.document().isModified() for e in self.all_editors()
        ):
            self.say(tr("请先保存编译清单，随后重新检查依赖。"))
            return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.inspect_dependencies)
            return
        top = self.side.top.currentText().strip()
        self.check_external()
        dialog = DependencyDialog(self, self.project, top, self.saved_text())
        if dialog.exec_():
            if dialog.intent == "open":
                self.open_file(dialog.target)
            elif dialog.intent == "add":
                self.attach_dependency(dialog.target)
            elif dialog.intent in ("site", "ask"):
                row, site = dialog.target
                if dialog.intent == "site":
                    self.jump((site.source, site.line, 1))
                else:
                    note = f"{row.name}  ·  {LABELS[row.state]}  ·  {row.note}"
                    self.issue_ai(Issue(tr("提示"), site.source, site.line, note, source=tr("仿真依赖")))
        dialog.deleteLater()

    def attach_dependency(self, row):
        path = row.model
        if not row.attachable or not path:
            return
        try:
            if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError(tr("候选文件不存在或超过索引上限。"))
            text = read_source(path)
            project = deepcopy(self.project)
            if path.suffix.lower() in VHDL:
                if stub(path, text) or not vhdl_entity(text, row.name):
                    raise ValueError(tr("该文件中未找到同名实体，请重新检查依赖。"))
                if path not in project.files:
                    project.files.append(path)
                if path not in [project.path(s) for s in project.options.vhdl]:
                    project.options.vhdl.append(project.rel(path))
                project.options.backend = "XSim"
            else:
                entry = inspect_file(self.project, path, text)
                if stub(path, text) or not any(m.name == row.name for m in entry.modules):
                    raise ValueError(tr("该文件已变化，未找到匹配模块或检测到桩文件，请重新检查依赖。"))
                project.add(path)
                project.options.excluded = [s for s in project.options.excluded if project.path(s) != path]
                if row.state == "netlist":
                    project.options.backend = "XSim"
                    if global_block(text):
                        project.options.xsim_glbl = True
            project.save()
            self.project = project
            self.results.project = self.results.console.project = project
            self.refresh_tree()
            self.open_file(path)
            self.say(
                tr("已在本工具中加入 {0}。按 Ctrl+Shift+D 复核下层依赖，F7 检查编译和库绑定。", path.name)
            )
        except (OSError, ValueError) as exc:
            self.warn(str(exc))

    def semantic_check(self):
        if self.running or self.loading or not self.project:
            return
        if self.project.filelist and any(
            e.path in self.project.manifests and e.document().isModified() for e in self.all_editors()
        ):
            self.say(tr("编译清单尚未保存。请先保存清单，RTL 与头文件可继续在内存检查。"))
            return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.semantic_check)
            return
        top = self.side.top.currentText().strip()
        if not top:
            self.say(tr("请先选择待展开的顶层。"))
            return
        self.check_external()
        memory = self.saved_text()
        project = deepcopy(self.project)
        index = self.index
        self.run_issues = []
        self.semantic_issues = []
        self.refresh_problems()
        self.results.show_page(1)
        self.results.set_result(tr("正在进行语义检查"), CYAN)
        self.results.last = None
        self.results.console.clear()
        self.last_log_text = ""
        self.results.console.log(
            tr("▶ 正在展开 {0}，使用编辑器当前内容。此次检查不保存源码，也不运行仿真。", top)
        )
        if project.options.vhdl:
            self.results.console.log(
                tr(
                    "提示  静态检查只分析 Verilog 部分，VHDL 实体可能显示为缺失模块。请使用 XSim 的 F7 核对实际绑定。"
                )
            )
        self.pending_close = False

        def work(emit, stop):
            try:
                return analyze(project, top, memory, index, stop.is_set)
            except InterruptedError:
                return None

        def done(report):
            stopped = bool(self.running and self.running.stopping.is_set())
            self.running = None
            self.busy_ui(False)
            stale = any(memory.get(e.path, e.source.text) != e.toPlainText() for e in self.all_editors())
            if stopped or not report:
                text = tr("语义检查已停止")
                tone = DIM
            elif stale:
                text = tr("源码已变更，请重新运行语义检查。")
                tone = GOLD
            else:
                self.semantic_issues = report.issues
                self.refresh_problems()
                text = report.summary
                tone = RED if report.errors else (GOLD if report.issues or report.limited else MINT)
                self.results.console.log(
                    tr(
                        "参与展开的源文件 {0} 个。已跳过独立测试文件 {1} 个。",
                        report.files,
                        len(report.skipped),
                    )
                )
                for i in report.issues:
                    prefix = f"{project.rel(i.path)}:{i.line}: " if i.path else ""
                    self.results.console.log(f"{prefix}{i.kind}  {i.message}")
                if report.issues:
                    self.results.show_page(2)
                self.last_log_text = "\n".join(
                    [text, *[f"{i.path.name if i.path else ''} {i.line}  {i.message}" for i in report.issues]]
                )
            self.results.console.log("■ " + text)
            self.results.set_result(text, tone)
            self.say(text)
            if self.pending_close:
                QTimer.singleShot(0, self.close)

        self.running = Job(self, work, done, self.run_error).start()
        self.busy_ui(True)

    def temporary_launch(self):
        if not self.project or self.running or self.loading:
            return
        top = self.side.top.currentText().strip()
        if not top:
            self.say(tr("请先选择仿真顶层。"))
            return
        from .substitutions import RunInputs

        engine = self.side.backend.currentText()
        key = (self.project.location, top, engine)
        old = getattr(self, "last_run_inputs", None)
        previous = old[1] if old and old[0] == key else None
        dialog = RunInputs(self, self.project, engine, top, previous, once=True)
        if dialog.exec_():
            if self.project and key == (
                self.project.location,
                self.side.top.currentText().strip(),
                self.side.backend.currentText(),
            ):
                self.last_run_inputs = (key, dialog.value)
                self.launch(dialog.checking, [top], inputs=dialog.value)
            else:
                self.say(tr("工程或顶层已变动，请重新选择临时配置。"))
        dialog.deleteLater()

    def launch(self, checking=False, targets=None, dual=False, *, inputs=None):
        if not self.flush_editor():
            return
        if not self.project or self.running or self.loading:
            return
        requested = targets
        if targets is None:
            targets = [self.side.top.currentText().strip()]
        if not targets or not all(targets):
            self.say(tr("请先选择仿真顶层。"))
            return
        self.check_external()
        if not self.save_all():
            return
        if self.project.list_changed():
            self.open_project(
                self.project.location,
                refresh=True,
                after=lambda: self.launch(checking, requested, dual, inputs=inputs),
            )
            return
        project = self.project
        engine = self.side.backend.currentText()
        try:
            project.options.validate_backend("Icarus" if dual else engine)
        except ValueError as exc:
            self.warn(str(exc))
            return
        tools = Tools.discover()
        try:
            if dual:
                tools.validate("Icarus")
                tools.validate("XSim")
            else:
                tools.validate(engine, project.options)
        except ValueError as exc:
            self.warn(str(exc))
            self.tool_paths()
            return
        snap = deepcopy(project)
        snap.options.backend = engine
        snap.options.top = targets[0]
        if dual:
            snap.options.wave = True
        snap.options.validate()
        self.run_issues = []
        self.semantic_issues = []
        self.refresh_problems()
        self.results.console.clear()
        self.results.last = None
        self.results.show_page(1)
        self.results.set_result(tr("准备…"), CYAN)
        self.say(
            tr("正在准备 Icarus 与 XSim 交叉验证")
            if dual
            else tr("{0}  ·  准备运行 {1} 个顶层", engine, len(targets))
        )
        self.batch_results = []
        self.last_log_text = ""
        if not checking:
            self.results.wave.clear(keep_selection=True)
        self.pending_close = False
        plan = [("Icarus", targets[0]), ("XSim", targets[0])] if dual else [(engine, t) for t in targets]

        preview_active = self.live_resize.preview_active

        def worker(emit, cancel):
            output = LogRelay(emit, preview_active)
            runs = []
            for k, (backend, top) in enumerate(plan):
                if cancel.is_set():
                    break
                if len(plan) > 1:
                    label = tr("交叉验证") if dual else tr("回归")
                    output.write(f"\n▶ {label} {k + 1} / {len(plan)}")
                config = deepcopy(snap)
                config.options.backend = backend
                config.options.top = top
                if inputs:
                    try:
                        config = inputs.apply(config, backend)
                        if inputs.auto_models:

                            def progress(msg):
                                emit(("stage", msg))
                                output.write(msg)

                            config, binding = inputs.bind(config, tools, cancel.is_set, progress)
                            output.write(binding.summary())
                    except InterruptedError:
                        break
                run = Run(
                    config,
                    top,
                    checking,
                    tools,
                    cancel,
                    output.write,
                    lambda step, name=top, b=backend: emit(("stage", f"{b}  ·  {name}  ·  {step}")),
                )
                result = run.start()
                runs.append(result)
                emit(("result", result))
            report = None
            if dual and len(runs) == 2 and not cancel.is_set():
                emit(("stage", tr("正在核对源码快照与波形")))
                try:
                    report = crosscheck(*runs, cancel=cancel.is_set)
                    if not cancel.is_set():
                        report.write()
                except InterruptedError:
                    report = None
                except OSError as exc:
                    output.write(tr("保存交叉验证报告失败  {0}", exc))
            return runs, report

        def update(data):
            kind, value = data
            if kind == "lines":
                self.results.console.extend(value.take())
            elif kind == "stage":
                self.results.set_result(value, CYAN)
                self.say(value)
            elif kind == "result":
                self.results.last = value
                self.results.refresh_history()

        self.running = Job(
            self,
            worker,
            lambda out: self.runs_done(out[0], targets, checking, dual, out[1]),
            self.run_error,
            update,
        ).start()
        self.busy_ui(True)

    def stop(self):
        if self.running:
            self.running.cancel()
            self.stop_button.setEnabled(False)
            self.say(tr("正在停止本次任务…"))

    def run_error(self, exc):
        self.running = None
        self.busy_ui(False)
        self.results.console.log(tr("运行失败  ") + str(exc))
        self.results.set_result(tr("运行失败"), RED)
        self.results.show_page(1)
        self.say(str(exc))
        if self.pending_close:
            self.close()

    def runs_done(self, runs, targets, checking, dual=False, report=None):
        self.running = None
        self.busy_ui(False)
        self.batch_results = runs
        self.issue_counts = Collection()
        for r in runs:
            self.issue_counts.merge(r.diagnostics)
        self.results.clear_issue_filters()
        self.run_issues = [i for r in runs for i in r.issues]
        self.refresh_problems()
        self.results.refresh_history()
        self.results.console.flush()
        if not runs:
            self.results.set_result(tr("已停止"), DIM)
            self.say(tr("已停止"))
        else:
            r = runs[-1]
            self.results.last = r
            try:
                self.last_log_text = log_tail(r.log, 10_000)
            except (OSError, ValueError):
                self.last_log_text = self.results.console.contents()[-10000:]
            if r.wave and not dual:
                self.results.wave.load(r.wave, r.top, reuse=True)
            if dual:
                if report:
                    self.results.show_crosscheck(report)
                    self.results.console.log("■ " + report.title + "  " + report.note)
                    self.say(report.title)
                else:
                    self.results.set_result(tr("交叉验证已停止"), DIM)
                    self.results.show_page(1)
                    self.say(tr("交叉验证已停止"))
            elif len(targets) > 1:
                ok = sum(x.status == "passed" for x in runs)
                bad = sum(x.status in ("failed", "timeout") for x in runs)
                unknown = sum(x.status == "complete" for x in runs)
                text = tr("{0}/{1} 通过  ·  {2} 失败  ·  {3} 无自检", ok, len(targets), bad, unknown)
                if len(runs) < len(targets) or any(x.status == "stopped" for x in runs):
                    text += tr("  ·  已中止")
                self.results.set_result(text, RED if bad else (MINT if ok == len(targets) else GOLD))
                self.results.console.log("■ " + text)
                self.results.show_page(3)
                self.say(text)
            else:
                self.results.set_result(f"{STATUS[r.status]}  ·  {r.elapsed:.2f} s", TONES[r.status])
                self.say(f"{r.top}   ·   {STATUS[r.status]}")
                if r.status in ("failed", "timeout"):
                    self.results.show_page(2 if any(i.path for i in r.issues) else 1)
                elif r.wave and not checking and r.status != "stopped":
                    self.results.show_page(0)
                elif r.status == "checked" and self.run_issues:
                    self.results.show_page(2)
                else:
                    self.results.show_page(1)
            if any(
                (e.hdl or e.path.suffix.lower() in VHDL) and (e.document().isModified() or e.source.changed())
                for e in self.all_editors()
            ):
                self.results.set_result(tr("源码已变更 · 结果基于快照"), GOLD)
                self.say(tr("运行使用开始时的源码快照。请保存后重新验证最新修改。"))
        if self.pending_close:
            QTimer.singleShot(0, self.close)

    def compare_snapshot(self, result=None):
        record = result or self.results.last
        if not self.project or not record:
            self.say(tr("请先运行一次仿真，或右击运行记录选择“与当前源码对比”。"))
            return
        view = SnapshotDialog(self, self.project, record, self.saved_text())
        if view.exec_() and view.target:
            self.jump(view.target)
        view.deleteLater()

    def inspect_cdc(self):
        if not self.project or self.loading or self.running or not self.index:
            return
        if self.project.filelist and any(
            e.path in self.project.manifests and e.document().isModified() for e in self.all_editors()
        ):
            self.say(tr("请先保存编译清单。RTL 和头文件可保留未保存状态。"))
            return
        if self.project.list_changed():
            self.open_project(self.project.location, refresh=True, after=self.inspect_cdc)
            return
        from .cdc import ClockReview

        self.check_external()
        d = ClockReview(self)
        if d.exec_() and d.issue:
            if d.handoff:
                self.issue_ai(d.issue)
            else:
                self.jump((d.issue.path, d.issue.line))
        d.deleteLater()

    def inspect_timing(self, demo=False):
        from .. import ROOT
        from .timing import TimingDialog

        dialog = TimingDialog(
            self, ROOT / "assets/reports/demo_capture_timing_summary_routed.rpt" if demo else None
        )
        if dialog.exec_() and dialog.term and self.project:
            self.show_side(1)
            self.side.query.setText(dialog.term)
            self.side.search()
        dialog.deleteLater()

    def inspect_xdc(self):
        if not self.index:
            return
        design = self.index.default_top(True)
        mod = self.index.modules.get(design)
        if not mod:
            self.warn(tr("请先在工程设置中指定可解析的设计顶层。"))
            return
        memory = self.saved_text()
        paths = [p for p in self.project.files if p.suffix.lower() == ".xdc"]
        if not paths:
            self.warn(tr("工程中没有 XDC。可加入约束文件，或从工具菜单打开 pcb2xdc。"))
            return
        try:
            content = {p: memory[p] if p in memory else read_source(p) for p in paths}
            props, checks = review(mod, content)
        except (OSError, ValueError) as exc:
            self.warn(str(exc))
            return
        self.pin_issues = checks
        self.refresh_problems()
        known, _ = ports_for(mod)
        table = self.results.xdc
        table.setRowCount(0)
        for name in sorted(set(known) | set(props), key=natural):
            port = known.get(name)
            port_data = props.get(name, {})
            pin, std = port_data.get("PACKAGE_PIN", ""), port_data.get("IOSTANDARD", "")
            errors = [i for i in checks if i.kind == tr("错误") and name in i.message]
            status = (
                tr("冲突")
                if errors
                else (
                    tr("顶层未匹配") if not port else (tr("缺少约束") if not pin or not std else tr("已配对"))
                )
            )
            table.add(
                [name, port.direction if port else "—", pin or "—", std or "—", status],
                (mod.path, port.line if port else mod.line, 1),
                RED if errors else (MINT if status == tr("已配对") else GOLD),
            )
        self.results.show_page(4)
        self.results.set_result(tr("静态核对  ·  {0} 项待复核", len(checks)), GOLD if checks else MINT)
        self.say(
            tr(
                "{0}  ·  {1} 个端口位，{2} 项提示。仅检查文本约束，未校验器件和电压。",
                design,
                len(known),
                len(checks),
            )
        )

    def export_csv(self, history=False):
        table = self.results.history if history else self.results.xdc
        if not history:
            self.inspect_xdc()
        if not table.rowCount():
            self.say(tr("没有可导出的记录。"))
            return
        name, _ = QFileDialog.getSaveFileName(
            self, tr("导出 CSV"), "runs.csv" if history else "ports.csv", "CSV (*.csv)"
        )
        if not name:
            return
        buf = io.StringIO(newline="")
        out = csv.writer(buf)
        out.writerow([table.horizontalHeaderItem(n).text() for n in range(table.columnCount())])
        for r in range(table.rowCount()):
            cells = [table.item(r, i).text() for i in range(table.columnCount())]
            out.writerow(["'" + s if s.lstrip().startswith(("=", "@", "-", "+")) else s for s in cells])
        try:
            atomic_write(Path(name), buf.getvalue().encode("utf-8-sig"))
            self.say(tr("已导出 ") + str(name))
        except OSError as exc:
            self.warn(str(exc))

    def tool_paths(self):
        if Paths(self).exec_():
            self.say(tr("已保存工具路径。"))

    def locate(self, p):
        if not p:
            return
        path = Path(p)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if path.is_dir() else path.parent)))

    def open_external(self, wave=None):
        tools = Tools.discover()
        exe = tools.viewer if wave else tools.pcb
        if not exe:
            self.warn(tr("未检测到外部程序，请先指定工具路径。"))
            self.tool_paths()
            return
        try:
            subprocess.Popen(
                [exe, *([str(wave)] if wave else [])], cwd=str(Path(exe).parent), env=tool_environment()
            )
        except OSError as exc:
            self.warn(str(exc))

    def wave_owner(self, name):
        seg = name.split(".")
        root = self.index.unit(seg[0]) if self.index else None
        for n in seg[1:-1]:
            inst = next((i for i in root.instances if i.name == n), None) if root else None
            if not inst:
                return None
            root = self.index.unit(inst.module)
        return root

    def wave_jump(self, name):
        seg = name.split(".")
        root = self.wave_owner(name)
        if root and root.lookup(seg[-1]):
            self.jump((root.path, root.lookup(seg[-1]), 1))
        else:
            self.say(tr("当前工程未找到该信号的定义。"))

    def trace_symbol(self):
        ed = self.current()
        c = self.results.wave.canvas
        if not ed or not ed.word_here() or not c.trace:
            self.say(tr("请先打开波形，再把光标放在端口或信号名上。"))
            return
        word = ed.word_here()
        cur = ed.textCursor()
        line = cur.blockNumber() + 1
        mod = self.index.at(ed.path, line)
        if mod:
            link = mod.link_at(word, line, cur.positionInBlock() + 1)
            if link:
                mod = self.index.unit(link.module)
        found = [
            s.path
            for s in c.trace.signals
            if s.name == word or (mod and mod.vhdl and s.name.casefold() == word.casefold())
        ]
        exact = [name for name in found if mod and self.wave_owner(name) is mod]
        choices = exact or found
        if not choices:
            self.say(tr("当前 VCD 未记录 {0}，请核对仿真顶层和波形范围。", word))
            return
        if len(choices) > 1 or not exact:
            title = tr("选择实例层次") if exact else tr("未匹配当前模块，请确认同名信号")
            dlg = Picker(self, title, [(path, path) for path in choices])
            if not dlg.exec_() or not dlg.chosen:
                return
            name = dlg.chosen
        else:
            name = choices[0]
        self.results.show_page(0)
        if c.reveal(name):
            self.say(f"{name}   ·   A = {c.trace.exact(c.a)}")

    def related_modules(self):
        e = self.current()
        if not self.index or not e:
            return ""
        mod = self.index.at(e.path, e.textCursor().blockNumber() + 1)
        if not mod:
            return ""
        paths = sorted({unit.path for i in mod.instances if (unit := self.index.unit(i.module))} - {e.path})
        saved = self.saved_text()
        result = ""
        for p in paths:
            text = saved[p] if p in saved else read_source(p)
            result += tr("\n文件 {0}\n{1}", p.name, text)
            if len(result) > 36000:
                raise ValueError(tr("直属子模块超过 36,000 字符，请取消附加并手工节选。"))
        return result

    def issue_ai(self, issue):
        self.toggle_ai(True)
        if self.ai.job:
            self.ai.notify(tr("请求进行中。请先等待完成或停止请求。"))
            return
        location = ""
        if issue.path and issue.path.is_file() and issue.line:
            self.jump((issue.path, issue.line, issue.column))
            ed = self.current()
            if not ed or ed.path != issue.path.resolve():
                return
            first = max(1, issue.line - 24)
            last = min(ed.blockCount(), issue.line + 24)
            if first > last or issue.line > ed.blockCount():
                self.say(tr("原报错行已超出当前文件范围，请重新检查。"))
                return
            begin = ed.document().findBlockByNumber(first - 1)
            end = ed.document().findBlockByNumber(last - 1)
            c = ed.textCursor()
            c.setPosition(begin.position())
            c.setPosition(end.position() + end.length() - 1, c.KeepAnchor)
            ed.setTextCursor(c)
            location = tr(
                "位于 {0} 第 {1} 行，所选源码为第 {2} 到 {3} 行。", ed.path.name, issue.line, first, last
            )
        self.ai.question.setPlainText(
            tr(
                "请排查这条{0}诊断，给出原因、最小修改和复测方法。{1}\n{2}",
                issue.source,
                location,
                issue.message,
            )
        )
        # Do not silently pair a diagnostic with another testbench's log.
        self.ai.include_dut.setChecked(False)
        if location:
            self.ai.choose("debug", False)
        else:
            self.ai.mode.setCurrentIndex(self.ai.mode.findData("ask"))
            self.ai.include_log.setChecked(False)
            self.ai.prepare(diagnostic_only=True)

    def ai_action(self, mode="debug", log=False):
        self.toggle_ai(True)
        self.ai.choose(mode, log)

    def ai_applied(self, editor, run):
        self.activate_view(editor)
        editor.setFocus()
        if run:
            self.launch()

    def log_context(self):
        if self.results.last and self.results.last.log.is_file():
            return log_tail(self.results.last.log, 9000)
        return self.last_log_text
