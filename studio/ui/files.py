"""Project and tab lifecycle, file conflicts and HDL navigation."""

from __future__ import annotations

import shutil
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from PyQt5 import sip
from PyQt5.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from .. import ROOT
from ..filelist import export_text
from ..formatting import format_instance
from ..generate import bench, instance, new_module, validate_bench
from ..hdl import Index, inspect_file, parse
from ..i18n import tr
from ..project import HEADERS, RTL, Project
from ..review import Proposal
from ..storage import ChangedOnDisk, Document, app_home, atomic_write
from .common import Job
from .dialogs import ListPreview, Picker, Preview, Settings
from .editor import Editor
from .theme import DIM


def plan_example(fresh=False, mixed=False, *, stream=False, bridge=False, variants=False):
    from ..examples import EXAMPLES

    name = (
        "gray_variants"
        if variants
        else "clock_bridge"
        if bridge
        else "stream_stage"
        if stream
        else "mixed_gate"
        if mixed
        else "pulse_counter"
    )
    target = app_home() / "examples" / name
    if fresh:
        target = target.parent / ("example_" + uuid4().hex[:6]) / name

    def prepare():
        if target.is_dir():
            return
        src = ROOT / "examples" / name
        target.mkdir(parents=True, exist_ok=True)
        for rel in EXAMPLES[name]:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copyfile(src / rel, dest)

    return target, prepare


def example_directory(fresh=False, mixed=False, *, stream=False, bridge=False, variants=False):
    target, prepare = plan_example(fresh, mixed, stream=stream, bridge=bridge, variants=variants)
    prepare()
    return target


def is_example(p):
    return p.root.name == "pulse_counter" and (
        p.root.is_relative_to(app_home() / "examples")
        or p.root == (ROOT / "examples/pulse_counter").resolve()
    )


class FileActions:
    def current(self):
        return self.editors.currentWidget()

    def saved_text(self):
        return {e.path: e.toPlainText() for e in self.all_editors()}

    def open_folder(self):
        path = QFileDialog.getExistingDirectory(
            self, tr("打开 Verilog 工程目录"), str(self.project.root if self.project else Path.home())
        )
        if path:
            self.open_project(Path(path))

    def choose_xpr(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("导入 Vivado 工程"),
            str(self.project.root if self.project else Path.home()),
            tr("Vivado 工程 (*.xpr)"),
        )
        if path:
            self.open_project(Path(path))

    def choose_list(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("打开 Verilog 编译清单"),
            str(self.project.root if self.project else Path.home()),
            tr("编译清单 (*.f *.flist *.filelist)"),
        )
        if path:
            self.open_project(Path(path), preview_list=True)

    def export_list(self):
        if not self.project:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("导出编译顺序、宏和包含目录"),
            str(self.project.root / "sources.f"),
            tr("编译清单 (*.f *.flist *.filelist)"),
        )
        if not path:
            return
        try:
            output = Path(path)
            if not output.suffix:
                output = output.with_suffix(".f")
            if output.exists():
                raise ValueError(tr("目标文件已存在，请选择新文件名，保留原有编译清单。"))
            text = export_text(self.project, output, self.side.top.currentText().strip())
            with output.open("x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            self.say(tr("编译清单已导出到 {0}。运行参数和激励请在工程设置中配置。", output))
        except (OSError, ValueError) as exc:
            self.warn(str(exc))

    def choose_file(self, add=False):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            tr("加入工程") if add else tr("打开文件"),
            str(self.project.root if self.project else Path.home()),
            tr(
                "设计文件 (*.v *.sv *.vh *.svh *.vhd *.vhdl *.xdc *.tcl *.sdc *.vcd *.xpr *.mem *.hex *.coe);;所有文件 (*)"
            ),
        )
        if not files:
            return
        if not self.project or (
            not add
            and Path(files[0]).resolve() not in self.project.files
            and Path(files[0]).suffix.lower() in RTL | HEADERS | {".xdc"}
        ):
            self.open_project(Path(files[0]))
            return
        for item in files:
            path = Path(item).resolve()
            if path.suffix.lower() == ".xpr":
                self.open_project(path)
                return
            if add:
                self.project.add(path)
            self.open_file(path)
        if add and self.persist_config():
            self.refresh_tree()

    def open_project(self, location, refresh=False, *, preview_list=False, after=None, _prepare=None):
        if self.running:
            self.say(tr("请等待当前仿真结束或先停止。"))
            return
        self.initial_open.stop()
        if self.loading:
            self.loading.cancel()
        location = Path(location).resolve()
        if _prepare is None and not location.exists():
            self.warn(tr("路径不存在\n{0}", location))
            return
        if not refresh and not self.safe_to_leave():
            return
        if not refresh:
            self.remember_tabs()
        self.say(tr("正在读取工程与模块…"))

        def work(emit, stop):
            if _prepare:
                _prepare()
            p = Project.open(location)
            return p, Index(p).scan(stop.is_set)

        def done(result):
            if task is not self.loading:
                return
            self.loading = None
            self.busy_ui(False)
            p, idx = result
            if preview_list and p.filelist:
                preview = ListPreview(self, p, idx)
                confirmed = preview.exec_()
                preview.deleteLater()
                if not confirmed:
                    self.say(tr("已取消打开清单。"))
                    return
            if refresh:
                self.semantic_issues = []
                self.run_issues = []
                self.pin_issues = []
                self.project, self.index = p, idx
                self.results.project = self.results.console.project = p
                for e in self.all_editors():
                    if e.indexable and e.document().isModified() and e.path in p.files:
                        idx.files[e.path] = inspect_file(p, e.path, e.toPlainText())
                idx.rebuild()
                self.side.set_project(p, idx)
                self.tab_changed()
                self.refresh_problems()
                self.check_external()
                self.say(tr("已刷新  ·  {0} 个模块", len(idx.modules)))
                if after:
                    after()
                return
            self.leave_focus()
            self.analysis_timer.stop()
            if self.scan_job:
                self.scan_job.cancel()
                self.scan_job = None
            if self._assistant is not None:
                self._assistant.reset()
            self.find_bar.dismiss()
            if self.project is not None:
                self.discard_draft()
            self.clear_tabs()
            self.undo_group = None
            self.project, self.index = p, idx
            self.jumps = []
            self.redo_jumps = []
            self._jump_buttons()
            self.recent_views = []
            self.run_issues, self.pin_issues, self.semantic_issues = [], [], []
            self.last_log_text = ""
            self.results.set_project(p)
            self.side.set_project(p, idx)
            self.results.console.log(f"▶ {p.location}")
            self.results.console.log(
                tr(
                    "已读取 {0} 个文件，{1} 个编译单元，{2} 个模块。",
                    len(p.files),
                    len(p.sources),
                    len(idx.modules),
                )
            )
            for warning in p.warnings:
                self.results.console.log(tr("提示  ") + warning)
            self.show_side(0)
            key = str(p.location)
            recents = self.state.get("recent", [])
            updated = ([key] + [q for q in recents if q != key])[:10]
            changed = self.state.get("last") != key or updated != recents
            self.state["recent"] = updated
            self.state["last"] = key
            if changed:
                self.queue_recent()
            self.update_recent()
            state = self.state.get("sessions", {}).get(key, {})
            opened = self.restore_groups(state)
            if location.is_file() and not (p.xpr or p.filelist):
                self.open_file(location)
            elif not opened:
                mod = idx.modules.get(idx.default_top(True))
                tb = idx.modules.get(idx.default_top())
                if is_example(p):
                    for m in (mod, tb):
                        if m:
                            self.open_file(m.path)
                default = (
                    mod.path
                    if mod
                    else (
                        tb.path
                        if tb
                        else next((f for f in p.files if f.suffix.lower() in RTL | HEADERS), None)
                    )
                )
                if default:
                    self.open_file(default)
            self.refresh_problems()
            self.tab_changed()
            if is_example(p) and not self.results.historical and (ROOT / "assets/reference.vcd").is_file():
                self.results.wave.load(ROOT / "assets/reference.vcd", tr("示例参考"))
                self.results.set_result(tr("示例参考波形"), DIM)
                self.results.show_page(0)
            elif self.results.historical:
                self.results.show_record(self.results.historical[0])
            elif location.suffix.lower() != ".vcd":
                self.results.show_page(1)
            self.setWindowTitle(f"{p.title}  —  Verilog Studio")
            self.say(
                tr("已加载 {0} 个模块", len(idx.modules))
                + (tr("  ·  {0} 条工程提示，见输出", len(p.warnings)) if p.warnings else "")
            )

        def fail(exc):
            if task is not self.loading:
                return
            self.loading = None
            self.busy_ui(False)
            self.warn(tr("打开工程失败\n") + str(exc))

        task = self.loading = Job(self, work, done, fail).start()
        self.busy_ui(True)
        # Only load the local editor runtime while the first index is built.
        if self.project is None and self.isVisible():
            self.groups[0].web.start(preload=True)

    def reload_project(self):
        if self.project:
            self.open_project(self.project.location, refresh=True)

    def remember_tabs(self):
        if not self.project:
            return
        p = self.project
        data = self.state.setdefault("sessions", {})
        tabs = [
            [p.rel(e.path), e.textCursor().blockNumber() + 1, e.textCursor().positionInBlock() + 1]
            for e in self.all_editors()
        ]
        data[str(p.location)] = {
            **self.session_groups(),
            "files": tabs,
            "active": p.rel(self.current().path) if self.current() else "",
        }
        if len(data) > 15:
            self.state["sessions"] = {k: v for k, v in data.items() if k in self.state.get("recent", [])}

    def open_file(self, path, line=0, col=1, *, group=None):
        if not path:
            return
        path = Path(path).resolve()
        if not self.project or path.suffix.lower() == ".xpr" or path.is_dir():
            self.open_project(path)
            return
        if path.suffix.lower() == ".vcd":
            self.results.show_page(0)
            self.results.wave.load(path)
            self.results.set_result(tr("外部波形"), DIM)
            return
        dst = group if group is not None else self.editors
        ed = dst.view_for(path)
        existing = self.groups[1 - dst.number].view_for(path) if not ed else None
        if existing:
            if group is None:
                ed = existing
            else:
                with self.shuffling_views():
                    ed = self.copy_view(existing, dst)
        if not ed:
            try:
                doc = Document.load(path)
            except (OSError, ValueError) as exc:
                self.warn(tr("无法打开 {0}\n{1}", path, exc))
                return
            ed = Editor(doc, self.font_size, self.minimap, web_mode=dst.web.enabled())
            self.connect_editor(ed)
            with self.shuffling_views():
                dst.attach(ed)
        if self.editor_area.isHidden():
            self.expand_results()
        self.edit_stack.setCurrentIndex(0)
        if group is not None and group.isHidden():
            group.show()
        self.activate_view(ed, False)
        if line:
            ed.goto(line, col)
        ed.setFocus()
        self.web_focus(ed)
        self.side.focus_file(path)
        return ed

    def safe_to_leave(self, editors=None):
        if not self.flush_editor():
            return False
        items = [w for w in (self.all_editors() if editors is None else editors) if w.document().isModified()]
        if not items:
            return True
        if self.loading:
            return False
        tip = "\n".join(e.path.name for e in items)
        choice = QMessageBox.question(
            self,
            tr("有未保存的更改"),
            tr("是否保存以下文件？\n\n") + tip,
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        return choice == QMessageBox.Discard or (
            choice == QMessageBox.Save and all(self.save(e) for e in items)
        )

    def save_all(self):
        if not self.flush_editor():
            return False
        return all(self.save(ed) for ed in self.all_editors() if ed.document().isModified())

    def save(self, ed=None):
        if not self.flush_editor():
            return False
        ed = ed or self.current()
        if not ed:
            return True
        if not ed.document().isModified():
            return True
        if ed.source.changed():
            return self.merge_disk(ed, save=True)
        if not self.before_write(ed.source):
            return False
        encoding = None
        while True:
            try:
                ed.source.save(ed.toPlainText(), encoding=encoding)
                break
            except ChangedOnDisk:
                return self.merge_disk(ed, save=True)
            except UnicodeEncodeError:
                if (
                    QMessageBox.question(
                        self,
                        tr("字符无法编码"),
                        tr("原编码无法保存这些字符。是否改用 UTF-8？"),
                        QMessageBox.Yes | QMessageBox.Cancel,
                        QMessageBox.Cancel,
                    )
                    != QMessageBox.Yes
                ):
                    return False
                encoding = "utf-8"
            except OSError as exc:
                self.warn(str(exc))
                return False
        ed.document().setModified(False)
        ed.has_conflict = False
        self.discard_draft(ed.path)
        if ed is self.current():
            self.disk_badge.hide()
        self.inspect_now(ed)
        self.say(tr("已保存 {0}", ed.path.name))
        self.cursor_changed()
        return True

    def save_as(self, ed=None):
        if not self.flush_editor():
            return False
        ed = ed or self.current()
        if not ed:
            return False
        path, _ = QFileDialog.getSaveFileName(self, tr("另存为"), str(ed.path), tr("所有文件 (*)"))
        if not path:
            return False
        dst = Path(path).resolve()
        if dst == ed.path and ed.source.changed() and ed.path.exists():
            self.say(tr("请选择其他副本名称或使用“合并外部修改”。"))
            return False
        if dst == ed.path and ed.path.exists():
            return self.save(ed)
        if any(w is not ed and w.path == dst for w in self.all_editors()):
            self.warn(tr("目标文件已在其他标签打开。"))
            return False
        try:
            if dst.exists():
                prior = Document.load(dst)
                if not self.before_write(prior, tr("另存前")):
                    return False
                expected = prior.saved_hash
            else:
                expected = ""
            data = ed.source.disk_text(ed.toPlainText()).encode("utf-8")
            atomic_write(dst, data, expected_hash=expected)
        except (OSError, ValueError, ChangedOnDisk) as exc:
            self.warn(str(exc))
            return False
        self.project.add(dst)
        mirrors = [v for v in self.all_views() if v.path == ed.path]
        if len(mirrors) == 1:
            ed.document().setModified(False)
        self.close_view(ed)
        self.persist_config()
        self.refresh_tree()
        self.open_file(dst)
        self.say(tr("已另存为 UTF-8   ·   {0}", dst.name))
        return True

    def check_external(self):
        if self.checking_external or not self.project or self.loading or self.running:
            return
        self.checking_external = True
        try:
            for ed in self.all_editors():
                ed.has_conflict = ed.source.changed()
                if ed.has_conflict:
                    if ed.document().isModified() or not ed.path.is_file():
                        self.say(tr("{0} 在磁盘上有变更，保存前请核对。", ed.path.name))
                        if not ed.path.is_file():
                            ed.document().setModified(True)
                        continue
                    try:
                        src = Document.load(ed.path)
                    except (OSError, ValueError) as exc:
                        self.say(str(exc))
                        continue
                    pos = ed.textCursor().position()
                    scroll = ed.verticalScrollBar().value()
                    ed.source = src
                    ed.has_conflict = False
                    ed.setPlainText(src.text)
                    c = ed.textCursor()
                    c.setPosition(min(pos, ed.document().characterCount() - 1))
                    ed.setTextCursor(c)
                    ed.verticalScrollBar().setValue(scroll)
                    ed.document().setModified(False)
                    self.inspect_now(ed)
                    self.say(tr("已重新载入外部修改 {0}", ed.path.name))
        finally:
            self.disk_badge.setVisible(bool(getattr(self.current(), "has_conflict", False)))
            self.checking_external = False

    def tab_changed(self, *args):
        ed = self.current()
        if hasattr(self, "disk_badge"):
            self.disk_badge.setVisible(bool(getattr(ed, "has_conflict", False)))
        if not ed:
            self.editors.crumb.setText(tr("尚未打开文件"))
            self.cursor_changed()
            return
        if not self.project:
            return
        self.find_bar.refresh()
        self.editors.update_crumb()
        self.recent_views = [ed.path] + [f for f in self.recent_views if f != ed.path][:49]
        self.side.focus_file(ed.path)
        ed.set_issues(self.issues)
        self.fill_completions(ed)
        self.editors.web.schedule_meta()
        self.cursor_changed()

    def cursor_changed(self):
        ed = self.current()
        if not ed:
            for w in (self.position, self.codec, self.language, self.editors.module_label):
                w.clear()
            return
        c = ed.textCursor()
        self.position.setText(tr("行 {0}，列 {1}", c.blockNumber() + 1, c.positionInBlock() + 1))
        encoding = ed.source.encoding.upper().replace("-SIG", " BOM")
        ending = {"\n": "LF", "\r\n": "CRLF", "\r": "CR"}.get(ed.source.eol, "LF")
        self.codec.setText(encoding + "    " + (tr("混合 · ") if ed.source.endings else "") + ending)
        self.language.setText(
            {
                ".v": "Verilog",
                ".sv": "SystemVerilog",
                ".vh": "Verilog Header",
                ".svh": "SV Header",
                ".vhd": tr("VHDL 模型"),
                ".vhdl": tr("VHDL 模型"),
                ".xdc": "XDC",
                ".tcl": "Tcl",
            }.get(ed.path.suffix.lower(), tr("文本"))
        )
        mod = self.index.at(ed.path, c.blockNumber() + 1) if self.index else None
        self.editors.module_label.setText(("  ›   " + mod.name) if mod else "")

    def fill_completions(self, ed):
        if self.index:
            info = self.index.files.get(ed.path)
            symbols = [s for m in info.modules for s in m.symbols] if info else []
            ed.set_symbols([*self.index.modules, *(m.name for m in self.index.models.values())], symbols)

    def text_changed(self, ed):
        self.queue_draft(ed)
        if self.project and ed.indexable and not self.loading:
            ed._buffer.index_stale = True
            self._scans.add(ed.path)
            if self.semantic_issues:
                self.semantic_issues = []
                self.refresh_problems()
                self.results.set_result(tr("源码已改 · 请重新检查"), DIM)
            self.analysis_timer.start(550)
            if ed.document().isModified() and self.results.last:
                self.results.set_result(tr("源码已改 · 上次运行"), DIM)
                if self.run_issues:
                    self.run_issues = []
                    self.refresh_problems()

    def live_inspect(self):
        # Switching tabs while typing must not drop a pending update for the other pane.
        if not self.project or not self._scans or self.scan_job:
            return
        current = self.project
        dirty, self._scans = self._scans, set()
        batch = {}
        for ed in self.all_editors():
            if ed.path not in dirty or not ed.indexable:
                continue
            if ed.document().characterCount() > 2_000_000:
                self.say(tr("大文件将在保存时更新索引。"))
                continue
            batch[ed.path] = (ed._buffer, ed.document().revision(), ed.toPlainText())
        if not batch:
            return

        def work(emit, stop):
            return {
                path: inspect_file(current, path, text)
                for path, (_, _, text) in batch.items()
                if not stop.is_set()
            }

        def done(results, exc=None):
            if self.scan_job is not task:
                return
            self.scan_job = None
            if current is not self.project:
                return
            if exc:
                self.say(tr("实时索引失败  ") + str(exc))
            applied = False
            for ed in self.all_editors():
                if ed.path not in results:
                    continue
                old, rev, _ = batch[ed.path]
                if old is ed._buffer and rev == ed.document().revision():
                    self.index.files[ed.path] = results[ed.path]
                    ed._buffer.index_stale = False
                    applied = True
            if applied:
                self.index.rebuild()
                self.side.set_index(self.index)
                self.refresh_problems()
                for group in self.groups:
                    if group.currentWidget():
                        group.update_crumb()
                        self.fill_completions(group.currentWidget())
                self.cursor_changed()
            if self._scans and not self.analysis_timer.isActive():
                self.analysis_timer.start(10)

        task = self.scan_job = Job(self, work, done, lambda exc: done({}, exc)).start()

    def inspect_now(self, ed):
        if not self.project:
            return
        if ed.path.suffix.lower() in HEADERS:
            self.refresh_tree()
        elif ed.indexable:
            self.index.files[ed.path] = inspect_file(self.project, ed.path, ed.toPlainText())
            ed._buffer.index_stale = False
            self._scans.discard(ed.path)
            self.index.rebuild()
            self.side.set_index(self.index)
            self.refresh_problems()
            self.fill_completions(ed)
        if ed.path.suffix.lower() == ".xdc":
            self.pin_issues = []
            self.refresh_problems()

    def refresh_tree(self):
        self.semantic_issues = []
        self.index = Index(self.project).scan()
        for e in self.all_editors():
            if e.document().isModified() and e.indexable:
                self.index.files[e.path] = inspect_file(self.project, e.path, e.toPlainText())
        self.index.rebuild()
        self.side.set_project(self.project, self.index)
        self.tab_changed()
        self.refresh_problems()

    def persist_config(self):
        if not self.project:
            return False
        try:
            self.project.save()
            return True
        except (OSError, ValueError) as exc:
            self.warn(tr("保存工程配置失败\n") + str(exc))
            return False

    def settings(self, tab=0, *, suggested=()):
        if not self.project or self.running:
            return
        d = Settings(self, self.project, self.index, tab)
        if suggested:
            names = list(dict.fromkeys(self.project.options.xsim_libraries + list(suggested)))
            d.libs.setPlainText("\n".join(names))
            d.backend.setCurrentText("XSim")
            d.setWindowTitle(tr("已预填导出记录中的库名，请核对版本与映射后保存  ·  Verilog Studio"))
        if d.exec_():
            old = self.project.options
            self.project.options = d.options
            if not self.persist_config():
                self.project.options = old
                return
            for entry in self.project.options.vhdl:
                path = self.project.path(entry)
                if path not in self.project.files:
                    self.project.files.append(path)
            self.refresh_tree()
            self.say(tr("工程配置已更新"))

    def change_config(self, top, engine):
        if self.project and not self.running:
            try:
                self.project.options.validate_backend(engine)
            except ValueError as exc:
                self.side.set_index(self.index, True)
                self.say(str(exc))
                return
            if top != self.project.options.top:
                self.semantic_issues = []
                self.run_issues = []
                self.refresh_problems()
            old = deepcopy(self.project.options)
            self.project.options.top = top
            self.project.options.backend = engine
            if not self.persist_config():
                self.project.options = old
            self.side.set_index(self.index, True)
            self.say(tr("仿真顶层 {0}   ·   {1}", self.project.options.top, self.project.options.backend))

    def jump(self, dest, remember=True):
        if not dest:
            return
        ed = self.current()
        if remember and ed:
            c = ed.textCursor()
            self.jumps.append((ed.path, c.blockNumber() + 1, c.positionInBlock() + 1))
            self.jumps = self.jumps[-100:]
            self.redo_jumps.clear()
            self._jump_buttons()
        self.open_file(dest[0], dest[1], dest[2] if len(dest) > 2 else 1)

    def _jump_buttons(self):
        self.back_button.setEnabled(bool(self.jumps))
        self.forward_button.setEnabled(bool(self.redo_jumps))

    def _navigate_history(self, stack, opposite):
        if not stack or not self.flush_editor():
            return
        ed = self.current()
        dest = stack.pop()
        if ed:
            cur = ed.textCursor()
            opposite.append((ed.path, cur.blockNumber() + 1, cur.positionInBlock() + 1))
            del opposite[:-100]
        self._jump_buttons()
        self.jump(dest, False)

    def back(self):
        self._navigate_history(self.jumps, self.redo_jumps)

    def forward(self):
        self._navigate_history(self.redo_jumps, self.jumps)

    def prepare_navigation(self, ed):
        # A link can change from an incomplete ".(...)" to a valid named port
        # before the debounce timer has had time to update its destination.
        if (
            getattr(ed._buffer, "index_stale", False)
            and ed.indexable
            and ed.path.suffix.lower() not in HEADERS
            and ed.document().characterCount() <= 2_000_000
        ):
            self.inspect_now(ed)

    def definition(self, name=None):
        ed = self.current()
        if ed and self.index:
            self.prepare_navigation(ed)
            word = name or ed.word_here()
            c = ed.textCursor()
            target = self.index.definition(word, ed.path, c.blockNumber() + 1, c.positionInBlock() + 1)
            if target:
                self.jump(target)
            else:
                self.say(tr("未找到 {0} 的定义。", word))

    def find_references(self):
        ed = self.current()
        if not ed or not ed.indexable or not self.index or not ed.word_here():
            self.say(tr("请把光标放在模块名、端口、参数或信号名上。"))
            return
        self.prepare_navigation(ed)
        c = ed.textCursor()
        word = ed.word_here()
        self.show_side(1)
        self.side.search_references(ed.path, c.blockNumber() + 1, c.positionInBlock() + 1, word)

    def format_current(self):
        ed = self.current()
        if not ed or not ed.hdl:
            self.say(tr("请先打开包含例化的 Verilog 或 SystemVerilog 文件。"))
            return
        original = ed.toPlainText()
        try:
            change = format_instance(
                original,
                ed.textCursor().blockNumber() + 1,
                ed.path,
                self.project.includes,
                self.project.options.defines,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            self.warn(tr("未修改源码。\n{0}", exc))
            return
        if change.before == change.after:
            self.say(tr("当前例化已符合排版规则。"))
            return
        from .assistant import ReviewPatch

        dlg = ReviewPatch(self, change.before, change.after, ed.path.name, verified=change.count)
        if dlg.exec_():
            if sip.isdeleted(ed) or ed is not self.current() or original != ed.toPlainText():
                self.say(tr("文件发生变化，请重新预览。"))
                return
            ed.replace_range(change.start, change.end, change.after)
            ed.setFocus()
            self.say(tr("已整理当前例化。源文件尚未保存，可按 Ctrl+Z 撤销。"))

    def goto_line(self):
        ed = self.current()
        if ed:
            n, ok = QInputDialog.getInt(
                self, tr("转到行"), tr("行号"), ed.textCursor().blockNumber() + 1, 1, ed.blockCount()
            )
            if ok:
                self.jump((ed.path, n, 1))

    def quick_open(self, mode="files"):
        from .navigator import QuickNavigator

        if not self.project or self.loading or not self.flush_editor():
            return
        dlg = QuickNavigator(self, mode)
        try:
            if not dlg.exec_() or not dlg.chosen:
                if self.current() and self.editor_area.isVisible():
                    self.web_focus(self.current())
                return
            self.navigate_result(dlg)
        finally:
            dlg.deleteLater()

    def navigate_result(self, dlg):
        if self.loading or self.project is not dlg.project or not dlg.chosen:
            return
        target = dlg.chosen.target
        if dlg.active == "commands":
            if not sip.isdeleted(target) and target.isEnabled():
                target.trigger()
            return
        if dlg.active == "files":
            dst = (target, dlg.line, dlg.col)
        else:
            dst = target
        if dlg.split and self.current() and dst[0].suffix.lower() != ".vcd":
            if not self.flush_editor():
                return
            old = self.split_open()
            peer = self.groups[1 - self.editors.number]
            self.open_file(*dst, group=peer)
            opened = peer.view_for(dst[0])
            if opened:
                self.organize(opened, equal=not old)
            return
        if dst[1]:
            self.jump(dst)
        else:
            self.open_file(dst[0])

    def new_project(self):
        directory = QFileDialog.getExistingDirectory(
            self, tr("在所选目录内创建新工程"), str(self.project.root.parent if self.project else Path.home())
        )
        if not directory:
            return
        name, ok = QInputDialog.getText(self, tr("新建工程"), tr("工程与顶层模块名"), text="my_design")
        if not ok:
            return
        try:
            name = name.strip()
            template = new_module(name)
            dst = Path(directory) / name
            if not parse(dst / "rtl" / (name + ".v"), template).modules:
                raise ValueError(tr("模块名不得使用保留字。"))
            dst.mkdir(exist_ok=False)
            for folder in ("rtl", "sim", "constraints"):
                (dst / folder).mkdir()
            atomic_write(dst / "rtl" / (name + ".v"), template.encode(), expected_hash="")
            p = Project.open(dst)
            p.options.design = name
            mod = Index(p).scan().modules.get(name)
            if not mod:
                raise ValueError(tr("模块名不得使用保留字。"))
            atomic_write(dst / "sim" / ("tb_" + name + ".v"), bench(mod).encode("utf-8"), expected_hash="")
            p.options.top = "tb_" + name
            p.save()
            self.open_project(dst)
        except (OSError, ValueError) as exc:
            self.warn(tr("创建工程失败\n") + str(exc))

    def create_source(self, relative=None, text=None, suggestion=None):
        if not self.project:
            self.new_project()
            return
        root = self.project.root
        directory = relative.parent if relative else (root / "rtl" if (root / "rtl").is_dir() else root)
        if text is not None:
            directory = root / "sim" if (root / "sim").is_dir() else root
        types = tr("Verilog (*.v);;SystemVerilog (*.sv);;头文件 (*.vh *.svh);;约束 (*.xdc);;文本 (*.txt)")
        if suggestion:
            types = (
                "SystemVerilog (*.sv);;Verilog (*.v)"
                if suggestion.endswith(".sv")
                else "Verilog (*.v);;SystemVerilog (*.sv)"
            )
        path, _ = QFileDialog.getSaveFileName(
            self, tr("新建源文件"), str(directory / (suggestion or "new_module.v")), types
        )
        if not path:
            return
        p = Path(path).resolve()
        try:
            if p.exists():
                raise ValueError(tr("该文件已存在。新建文件不会覆盖旧文件，请另选文件名。"))
            if suggestion and p.suffix.lower() not in RTL:
                raise ValueError(tr("测试文件请选择 .v 或 .sv 扩展名。"))
            if text is None:
                text = new_module(p.stem) if p.suffix.lower() in RTL else ""
            atomic_write(p, text.encode("utf-8"), expected_hash="")
            self.project.add(p)
            if suggestion:
                self.project.options.top = Path(suggestion).stem
            self.persist_config()
            self.refresh_tree()
            self.open_file(p)
            self.say(tr("已创建 {0}", p.name))
            return p
        except (OSError, ValueError) as exc:
            self.warn(str(exc))

    def bench_context(self, editor, line):
        source = editor.toPlainText()
        data = inspect_file(self.project, editor.path, source)
        mod = next((m for m in data.modules if m.line <= line <= m.last), None)
        if not mod and len(data.modules) == 1:
            mod = data.modules[0]
        if not mod or mod.bench:
            raise ValueError(tr("请把光标放在需要测试的设计模块中。"))
        name = base = f"tb_{mod.name}_ai"
        n = 2
        while name in self.index.modules:
            name = f"{base}_{n}"
            n += 1
        body = "\n".join(source.split("\n")[mod.line - 1 : mod.last])
        return mod.name, name, body

    def proposal_context(self, draft):
        if not self.project or not self.ai.fresh(draft) or not draft.editor.hdl:
            return None
        return Proposal(
            deepcopy(self.project),
            self.side.top.currentText().strip(),
            self.saved_text(),
            draft.editor.path,
            draft.start,
            draft.end,
            draft.dut,
            draft.bench,
        )

    def review_bench(self, draft, code):
        if self.running or self.loading or not self.ai.fresh(draft):
            self.ai.notify(tr("工程或代码状态已变化，请在任务结束后重新预览。"))
            return
        dlg = Preview(
            self,
            tr("AI 测试预览  ·  ") + draft.bench,
            code,
            tr("另存为新测试…"),
            proposal=self.proposal_context(draft),
        )
        dlg.info.setText(tr("核对期望值与结束条件。保存后需手动按 F5 仿真。"))
        while dlg.exec_():
            if not self.ai.fresh(draft):
                self.ai.notify(tr("设计文件已变更，请重新生成测试。"))
                return
            text = dlg.edit.toPlainText().rstrip() + "\n"
            try:
                if draft.bench in self.index.modules:
                    raise ValueError(tr("测试顶层已存在，请重新生成。"))
                validate_bench(text, draft.dut, draft.bench)
            except ValueError as exc:
                self.warn(tr("测试预览需要调整。\n{0}", exc))
                continue
            if self.create_source(text=text, suggestion=draft.bench + ".sv"):
                self.ai.invalidate()
                self.ai.notify(tr("已新建测试平台并切换仿真顶层。请复核后按 F7 检查、F5 运行。"))
            return

    def generate(self, kind, name=None):
        if not self.index:
            return
        ed = self.current()
        if ed and ed.hdl:
            self.inspect_now(ed)
        mod = self.index.modules.get(name) if name else None
        if not mod and ed:
            mod = self.index.modules.get(ed.word_here()) or self.index.at(
                ed.path, ed.textCursor().blockNumber() + 1
            )
        if not mod:
            d = Picker(self, tr("选择模块"), [(m.name, m) for m in self.index.modules.values()])
            if not d.exec_():
                return
            mod = d.chosen
        try:
            if kind == "bench":
                d = Preview(self, tr("生成 tb_{0}", mod.name), bench(mod), tr("新建测试文件…"))
                if d.exec_():
                    self.create_source(text=d.edit.toPlainText(), suggestion=f"tb_{mod.name}.v")
            else:
                d = Preview(
                    self,
                    tr("生成例化  ·  ") + mod.name,
                    instance(mod, empty=kind == "empty"),
                    tr("复制并关闭"),
                )
                if d.exec_():
                    d.copy()
                    self.say(tr("已复制例化代码，在目标位置按 Ctrl+V 粘贴。"))
        except ValueError as exc:
            self.warn(str(exc))
