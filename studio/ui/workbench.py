"""Verilog Studio main window."""

from __future__ import annotations

import ctypes
import os
from ctypes.wintypes import MSG
from pathlib import Path

from PyQt5.QtCore import QEvent, Qt, QTimer
from PyQt5.QtGui import QCloseEvent, QFont, QKeySequence
from PyQt5.QtWidgets import (
    QActionGroup,
    QApplication,
    QDialog,
    QLabel,
    QMainWindow,
    QMenuBar,
    QMessageBox,
    QShortcut,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QWidget,
)

from .. import ROOT, VERSION
from ..i18n import choose, english, tr
from ..i18n import language as ui_language
from ..project import FILELISTS
from ..runner import Tools
from ..storage import app_home, json_data
from .actions import WorkActions
from .binding import BindingActions
from .changes import ChangeActions
from .common import action, setup_dialog
from .files import FileActions, example_directory, plan_example
from .history import HistoryActions
from .modes import SearchButton, ViewModes
from .monaco import EditorEngine
from .panels import Results
from .panes import PaneActions
from .resizing import WM_NCMOUSEMOVE, WM_RESIZE_FRAME, WM_RESIZE_LAYOUT, WM_SIZE, LiveResize
from .sidebar import Explorer, split
from .suite import SuiteActions
from .theme import (
    CYAN,
    DIM,
    GOLD,
    MINT,
    MUTED,
    RED,
    TEXT,
    VIOLET,
    button,
    column,
    frame,
    icon,
    label,
    row,
    separator,
    tool,
)


class Studio(
    ViewModes,
    EditorEngine,
    PaneActions,
    FileActions,
    HistoryActions,
    ChangeActions,
    BindingActions,
    SuiteActions,
    WorkActions,
    QMainWindow,
):
    def __init__(self, location=None, *, fresh_demo=False):
        super().__init__()
        self.setWindowTitle("Verilog Studio")
        self.setWindowIcon(icon("logo", size=128))
        self.setAcceptDrops(True)
        self.setMinimumSize(1010, 640)
        self.state_path = app_home() / "session.json"
        self.state = json_data(self.state_path)
        self.init_history()
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(
            min(max(1010, self.state.get("width", 1440)), screen.width()),
            min(max(640, self.state.get("height", 920)), screen.height()),
        )
        self.font_size = self.state.get("font", 16)
        self.minimap = self.state.get("minimap", True)
        self.project = self.index = None
        self.issues = []
        self.run_issues = []
        self.semantic_issues = []
        self.pin_issues = []
        self.jumps = []
        self.redo_jumps = []
        self.recent_views = []
        self.commands = []
        self.blocked_actions = []
        self.running = self.loading = self.scan_job = None
        self.pending_close = False
        self.checking_external = False
        self.last_log_text = ""
        self.batch_results = []
        self.rail_buttons = []
        self.hidden_for_ai = False
        self.tools = Tools.discover()
        self.analysis_timer = QTimer(self)
        self.analysis_timer.setSingleShot(True)
        self.analysis_timer.timeout.connect(self.live_inspect)
        self.base = QWidget()
        self.setCentralWidget(self.base)
        self.body = column(self.base)
        self.top = self.make_top()
        self.body.addWidget(self.top)
        content = row()
        self.body.addLayout(content, 1)
        content.addWidget(self.make_rail())
        self.workspace = split()
        content.addWidget(self.workspace, 1)
        self.side = Explorer()
        self.workspace.addWidget(self.side)
        self.side.saved_text = self.saved_text
        self.side.command.connect(self.side_command)
        self.side.openFile.connect(self.open_file)
        self.side.configChanged.connect(self.change_config)
        self.side.batch.connect(lambda targets: self.launch(targets=targets))
        self.vertical = split(True)
        self.vertical.setMinimumWidth(420)
        self.workspace.addWidget(self.vertical)
        self.editor_area = self.make_editors()
        self.vertical.addWidget(self.editor_area)
        self.results = Results()
        self.vertical.addWidget(self.results)
        self.results.goto.connect(self.jump)
        self.results.status.connect(self.say)
        self.results.expand.connect(self.expand_results)
        self.results.hidePanel.connect(self.toggle_panel)
        self.results.showPanel.connect(self.show_panel)
        self.results.rerun.connect(lambda name: self.launch(targets=[name]))
        self.results.analyze.connect(lambda: self.ai_action("debug", True))
        self.results.reviewIssue.connect(self.issue_ai)
        self.results.snapshotRequested.connect(self.compare_snapshot)
        self.results.wave.jump.connect(self.wave_jump)
        self.results.wave.external.connect(self.open_external)
        self.results.folder.connect(self.locate)
        # Reserve the third splitter slot without constructing a hidden assistant.
        self._assistant = None
        self.assistant_slot = QWidget()
        self.assistant_slot.setMinimumWidth(315)
        self.workspace.addWidget(self.assistant_slot)
        self.results.wave.analyzeRange.connect(lambda: self.ai_action("wave"))
        self.results.wave.inspectStream.connect(self.show_handshake)
        self.workspace.setStretchFactor(0, 0)
        self.workspace.setStretchFactor(1, 1)
        self.workspace.setStretchFactor(2, 0)
        self.vertical.setStretchFactor(0, 1)
        self.vertical.setStretchFactor(1, 0)
        self.assistant_slot.hide()
        self.ai_width = max(325, min(640, self.state.get("ai_width", 375)))
        self.side_width = max(210, min(470, self.state.get("side_width", 265)))
        self.wave_height = max(170, min(650, self.state.get("panel_height", 297)))
        self.workspace.setSizes([self.side_width, 1000, self.ai_width])
        self.vertical.setSizes([560, self.wave_height])
        self.body.addWidget(self.make_status())
        self.check_history()
        self.make_menus()
        self.install_shortcuts()
        self.show_side(0)
        self.busy_ui(False)
        self.live_resize = LiveResize(self)
        if os.name == "nt":
            try:
                value = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(int(self.winId())), 20, ctypes.byref(value), ctypes.sizeof(value)
                )
            except (AttributeError, OSError):
                pass
        initial = location or self.state.get("last")
        prepare = None
        if fresh_demo or not initial or not Path(initial).exists():
            initial, prepare = plan_example(fresh_demo)
        self.initial_location = Path(initial)
        self.initial_open = QTimer(self)
        self.initial_open.setSingleShot(True)
        self.initial_open.timeout.connect(lambda: self.open_project(self.initial_location, _prepare=prepare))
        self.initial_open.start(0)

    def make_top(self):
        top = frame("top", 52)
        lay = row(top, (14, 5, 12, 5), 5)
        brand = QLabel()
        brand.setPixmap(icon("logo", size=32).pixmap(29, 29))
        lay.addWidget(brand)
        lay.addSpacing(3)
        self.brand = label("Verilog Studio", "#eff4fa", 16, QFont.DemiBold)
        lay.addWidget(self.brand)
        lay.addSpacing(12)
        self.menus = QMenuBar()
        self.menus.setNativeMenuBar(False)
        self.menus.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        lay.addWidget(self.menus)
        lay.addStretch()
        self.back_button = tool("back", tr("返回上一个位置  Alt+←"), self.back, MUTED, 17, 27)
        self.forward_button = tool("forward", tr("前进到下一个位置  Alt+→"), self.forward, MUTED, 17, 27)
        self.back_button.setEnabled(False)
        self.forward_button.setEnabled(False)
        lay.addWidget(self.back_button)
        lay.addWidget(self.forward_button)
        self.quick = SearchButton(self.quick_open)
        lay.addWidget(self.quick)
        self.compact_search = tool("search", tr("快速导航  Ctrl+P"), self.quick_open, MUTED, 18, 30)
        lay.addWidget(self.compact_search)
        lay.addStretch()
        self.assistant_btn = tool(
            "spark", tr("AI 助手  Ctrl+Alt+A"), self.toggle_ai, VIOLET, 18, 32, tr("AI 助手"), "assistant"
        )
        lay.addWidget(self.assistant_btn)
        lay.addSpacing(5)
        lay.addWidget(separator())
        lay.addSpacing(6)
        self.check_button = button(tr("检查"), lambda: self.launch(True), "", "check")
        self.check_button.setToolTip(tr("编译与展开检查  F7"))
        self.run_button = button(tr("运行仿真  F5"), self.launch, "primary", "play")
        self.run_button.setToolTip(tr("保存后运行仿真  F5"))
        for b in (self.check_button, self.run_button):
            b.setFixedHeight(32)
            lay.addWidget(b)
        self.stop_button = tool("stop", tr("停止仿真  Shift+F5"), self.stop, RED, 19, 31)
        lay.addWidget(self.stop_button)
        return top

    def make_rail(self):
        rail = frame("rail")
        rail.setFixedWidth(51)
        lay = column(rail, (0, 6, 0, 7), 2)
        for n, (name, title) in enumerate(
            (
                ("files", tr("资源管理器   Ctrl+Shift+E")),
                ("search", tr("工程搜索   Ctrl+Shift+F")),
                ("tree", tr("模块与端口   Ctrl+Shift+O")),
                ("batch", tr("批量回归   Ctrl+Shift+R")),
            )
        ):
            b = tool(name, title, lambda idx=n: self.side_toggle(idx), DIM, 22, 48, role="railButton")
            b.setCheckable(True)
            b.setFixedWidth(50)
            lay.addWidget(b)
            self.rail_buttons.append((b, name))
        lay.addSpacing(5)
        lay.addWidget(separator(False))
        lay.addWidget(
            tool("spark", tr("AI 助手   Ctrl+Alt+A"), self.toggle_ai, VIOLET, 22, 48, role="railButton")
        )
        lay.addStretch()
        lay.addWidget(tool("help", tr("帮助和快捷键   F1"), self.help_page, DIM, 21, 47, role="railButton"))
        lay.addWidget(tool("settings", tr("工程设置"), self.settings, DIM, 22, 47, role="railButton"))
        return rail

    def make_editors(self):
        editor_area = frame("editorArea")
        editor_area.setMinimumHeight(120)
        outer = column(editor_area)
        self.edit_stack = QStackedWidget()
        outer.addWidget(self.edit_stack, 1)
        self.init_groups()
        welcome = frame("side")
        center = column(welcome, (24, 24, 24, 24), 14)
        center.addStretch()
        title = label("Verilog Studio", TEXT, 27, QFont.DemiBold)
        title.setAlignment(Qt.AlignCenter)
        center.addWidget(title)
        for text, fn in (
            (tr("打开工程文件夹"), self.open_folder),
            (tr("导入 Vivado 工程"), self.choose_xpr),
            (tr("打开编译清单"), self.choose_list),
            (tr("新建模块"), self.create_source),
            (tr("打开示例"), lambda: self.open_project(example_directory())),
        ):
            b = button(text, fn)
            b.setFixedWidth(230)
            center.addWidget(b, 0, Qt.AlignHCenter)
        center.addStretch()
        self.edit_stack.addWidget(welcome)
        self.edit_stack.setCurrentIndex(1)
        return editor_area

    def make_status(self):
        bottom = frame("status", 29)
        lay = row(bottom, (11, 2, 13, 2), 9)
        self.errors = tool("error", tr("错误"), lambda: self.results.show_page(2), DIM, 14, 23, "0")
        self.notes = tool("warning", tr("警告与提示"), lambda: self.results.show_page(2), DIM, 14, 23, "0")
        self.state_text = label(tr("就绪"), MUTED, 12)
        self.quick_badge = tool(
            "spark",
            tr("已允许本次会话直接请求。点击恢复逐次预览。"),
            lambda: self.ai.clear_quick(),
            VIOLET,
            14,
            23,
            tr("快捷补全"),
        )
        self.quick_badge.hide()
        self.state_text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.position = label("", MUTED, 12)
        self.codec = label("", MUTED, 12)
        self.language = label("", CYAN, 12)
        lay.addWidget(self.errors)
        lay.addWidget(self.notes)
        lay.addWidget(separator())
        lay.addWidget(self.state_text, 1)
        self.recovery_badge = tool(
            "history", tr("恢复草稿"), lambda: self.restore_history(True), GOLD, 15, 24, tr("恢复草稿")
        )
        lay.addWidget(self.recovery_badge)
        self.disk_badge = tool(
            "compare",
            tr("合并编辑器和磁盘内容"),
            lambda: self.merge_disk(self.current()),
            GOLD,
            15,
            24,
            tr("有外部修改"),
        )
        self.disk_badge.hide()
        lay.addWidget(self.disk_badge)
        lay.addWidget(self.quick_badge)
        self.mode_strip = self.make_modes()
        lay.addWidget(self.mode_strip)
        lay.addWidget(separator())
        self.engine_label = tool("code", tr("选择编辑器"), self.switch_engine, MINT, 14, 23, "Monaco")
        lay.addWidget(self.engine_label)
        self.web_status()
        for item in (self.position, label(tr("空格  4"), MUTED, 12), self.codec, self.language):
            lay.addWidget(item)
            lay.addSpacing(9)
        return bottom

    def make_menus(self):
        def add(menu, text, fn, key=None, glyph=None, block=False):
            item = action(menu, text, fn, key, glyph)
            self.commands.append(item)
            if block:
                self.blocked_actions.append(item)
            return item

        def edit(method):
            return lambda: self.current() and getattr(self.current(), method)()

        m = self.menus.addMenu(tr("文件"))
        add(m, tr("新建工程…"), self.new_project, glyph="chip", block=True)
        add(m, tr("新建源文件…"), self.create_source, "Ctrl+N", "new", True)
        add(m, tr("打开文件…"), self.choose_file, "Ctrl+O", "file", True)
        add(m, tr("打开文件夹…"), self.open_folder, "Ctrl+K, Ctrl+O", "open", True)
        add(m, tr("导入 Vivado 工程…"), self.choose_xpr, glyph="box", block=True)
        add(m, tr("打开编译清单…"), self.choose_list, glyph="list", block=True)
        add(m, tr("导出编译清单…"), self.export_list, glyph="save", block=True)
        add(m, tr("添加已有源文件…"), lambda: self.choose_file(True), glyph="add", block=True)
        self.recent = m.addMenu(tr("最近工程"))
        self.update_recent()
        m.addSeparator()
        add(m, tr("保存"), self.save, "Ctrl+S", "save")
        add(m, tr("全部保存"), self.save_all, "Ctrl+Shift+S")
        add(m, tr("另存为 UTF-8…"), self.save_as)
        add(m, tr("本地文件历史…"), self.restore_history, "Ctrl+Alt+J", "history", True)
        add(m, tr("恢复未保存草稿…"), lambda: self.restore_history(True), glyph="history", block=True)
        add(m, tr("合并外部修改…"), lambda: self.merge_disk(self.current()), glyph="compare", block=True)
        add(m, tr("草稿与本地历史设置…"), self.local_settings, glyph="settings")
        add(m, tr("关闭标签"), self.close_tab, "Ctrl+W")
        add(m, tr("新建一份示例工程"), lambda: self.open_project(example_directory(True)), block=True)
        m.addSeparator()
        add(m, tr("退出"), self.close, "Alt+F4")
        m = self.menus.addMenu(tr("编辑"))
        add(m, tr("撤销"), edit("undo"), "Ctrl+Z")
        add(m, tr("重做"), edit("redo"), "Ctrl+Y")
        m.addSeparator()
        add(m, tr("剪切"), edit("cut"), "Ctrl+X")
        add(m, tr("复制"), edit("copy"), "Ctrl+C")
        add(m, tr("粘贴"), edit("paste"), "Ctrl+V")
        add(m, tr("全选"), edit("selectAll"), "Ctrl+A")
        m.addSeparator()
        add(m, tr("查找"), lambda: self.active_command("find", self.find_bar.present), "Ctrl+F", "search")
        add(
            m,
            tr("替换"),
            lambda: self.active_command("replace", lambda: self.find_bar.present(True)),
            "Ctrl+H",
        )
        add(m, tr("工程搜索"), lambda: self.show_side(1), "Ctrl+Shift+F")
        add(m, tr("工程替换与预览…"), self.replace_project, "Ctrl+Shift+H", "compare", True)
        add(m, tr("重命名 Verilog 符号…"), lambda: self.replace_project(True), "F2", "code", True)
        add(m, tr("整组撤销上次工程替换"), self.undo_changes, "Ctrl+Alt+Z", block=True)
        add(
            m,
            tr("切换行注释"),
            lambda: self.active_command(
                "comments", lambda: self.current() and self.current().change_lines("comment")
            ),
            "Ctrl+/",
        )

        def editor_command(key):
            return lambda: self.editors.web.action(key)

        tools = m.addMenu(tr("Monaco 编辑"))
        self.editor_commands = []
        for title, name in (
            (tr("显示代码建议    Ctrl+空格"), "suggest"),
            (tr("在下方添加光标    Ctrl+Alt+↓"), "addCursor"),
            (tr("向下复制行    Shift+Alt+↓"), "copyDown"),
            (tr("折叠所有区块    Ctrl+K, Ctrl+0"), "fold"),
            (tr("展开所有区块    Ctrl+K, Ctrl+J"), "unfold"),
            (tr("更多编辑器命令…"), "commands"),
        ):
            self.editor_commands.append(add(tools, title, editor_command(name)))
        add(
            m,
            tr("选中所有相同内容"),
            lambda: self.active_command("multi", lambda: self.find_bar.present()),
            "Ctrl+F2",
        )
        add(m, tr("整理当前模块例化…"), self.format_current, "Alt+Shift+F", "code")
        m = self.menus.addMenu(tr("视图"))
        self.use_web_action = add(m, tr("使用 Monaco 编辑器"), self.switch_engine, glyph="code")
        self.use_web_action.setCheckable(True)
        self.use_web_action.setEnabled(self.web_available)
        self.web_status()
        add(m, tr("资源管理器"), lambda: self.show_side(0), "Ctrl+Shift+E", "files")
        add(m, tr("显示 / 收起侧栏"), lambda: self.side_toggle(self.side.stack.currentIndex()), "Ctrl+B")
        add(m, tr("显示 / 收起底部面板"), self.toggle_panel, "Ctrl+J")
        add(m, tr("模块与端口"), lambda: self.show_side(2), "Ctrl+Shift+O", "tree")
        add(m, tr("在另一栏打开此文件"), self.split_current, "Ctrl+\\", "layout")
        add(m, tr("移动到另一栏"), self.move_current, "Ctrl+Alt+\\", "forward")
        add(m, tr("切换到第一栏"), lambda: self.focus_group(0), "Ctrl+1")
        add(m, tr("切换到第二栏"), lambda: self.focus_group(1), "Ctrl+2")
        add(m, tr("左右 / 上下切换"), self.rotate_groups, "Ctrl+Shift+\\")
        add(m, tr("合并两栏"), self.join_groups, glyph="collapse")
        add(m, tr("显示 / 收起缩略图"), self.toggle_map)
        add(m, tr("放大编辑器"), lambda: self.set_font_size(self.font_size + 1), "Ctrl+=")
        add(m, tr("缩小编辑器"), lambda: self.set_font_size(self.font_size - 1), "Ctrl+-")
        self.mode_actions = {}
        for name, text, key in (("code", tr("专注代码"), "F11"), ("wave", tr("专注波形"), "Shift+F11")):
            act = add(m, text, lambda mode=name: self.switch_view(mode), key)
            act.setCheckable(True)
            self.mode_actions[name] = act
        add(m, tr("恢复联调视图"), lambda: self.switch_view("work"))
        add(m, tr("重置布局"), self.reset_layout)
        m.addSeparator()
        language_menu = m.addMenu("Language / 语言")
        self.language_actions = QActionGroup(self)
        self.language_actions.setExclusive(True)
        for lang, title in (("zh", "简体中文"), ("en", "English")):
            item = add(language_menu, title, lambda code=lang: self.select_language(code))
            item.setCheckable(True)
            item.setData(lang)
            self.language_actions.addAction(item)
            item.setChecked(lang == ui_language())
        m = self.menus.addMenu(tr("转到"))
        add(m, tr("运行命令…"), lambda: self.quick_open("commands"), "Ctrl+Shift+P", "terminal")
        add(m, tr("快速打开文件…"), self.quick_open, "Ctrl+P", "search")
        add(m, tr("转到行…"), self.goto_line, "Ctrl+G")
        add(m, tr("跳转定义"), self.definition, "F12")
        add(m, tr("查找引用"), self.find_references, "Shift+F12", "search")
        add(m, tr("跳转到模块…"), lambda: self.quick_open("modules"), "Ctrl+T")
        add(m, tr("跳转到本页符号…"), lambda: self.quick_open("symbols"), glyph="tree")
        add(m, tr("返回上一个位置"), self.back, "Alt+Left", "back")
        add(m, tr("前进到下一个位置"), self.forward, "Alt+Right", "forward")
        m = self.menus.addMenu(tr("运行"))
        add(m, tr("工程体检与 XSim 清单…"), self.audit_project, "Ctrl+Shift+F7", "list", True)
        add(m, tr("检查仿真依赖…"), self.inspect_dependencies, "Ctrl+Shift+D", "tree", True)
        add(m, tr("XSim 模型与 IP 绑定方案…"), self.binding_plan, "Ctrl+Alt+M", "box", True)
        add(m, tr("撤回上次 IP 绑定…"), self.undo_binding, glyph="back", block=True)
        add(m, tr("语义检查（含未保存内容）"), self.semantic_check, "Ctrl+F7", "check", True)
        add(m, tr("编译与展开检查"), lambda: self.launch(True), "F7", "check", True)
        add(m, tr("运行仿真"), self.launch, "F5", "play", True)
        add(m, tr("临时替代模型与数据文件…"), self.temporary_launch, "Ctrl+Shift+F5", "box", True)
        add(m, tr("Icarus 与 XSim 交叉验证"), lambda: self.launch(dual=True), "Ctrl+F5", "compare", True)
        add(m, tr("停止仿真"), self.stop, "Shift+F5", "stop")
        add(m, tr("批量回归"), lambda: self.show_side(3), "Ctrl+Shift+R", "batch")
        add(m, tr("回归方案与测试结果…"), self.open_suite, "Ctrl+Alt+R", "batch", True)
        add(m, tr("下一项问题"), lambda: self.results.next_problem(1), "F8", "next")
        add(m, tr("上一项问题"), lambda: self.results.next_problem(-1), "Shift+F8", "previous")
        add(m, tr("诊断对比与导出…"), lambda: self.results.inspect_issues(), "Ctrl+Shift+M", "warning")
        add(m, tr("运行记录"), lambda: self.results.show_page(3), glyph="history")
        add(m, tr("对比仿真快照与当前源码…"), self.compare_snapshot, "Ctrl+Alt+V", "compare")
        add(m, tr("导出运行记录 CSV…"), lambda: self.export_csv(True))
        m.addSeparator()
        add(m, tr("工程与仿真设置…"), self.settings, "Ctrl+,", "settings", True)
        add(m, tr("编译文件与顺序…"), lambda: self.settings(1), block=True)
        add(m, tr("XSim 模型和仿真库…"), lambda: self.settings(4), block=True)
        m = self.menus.addMenu(tr("波形"))
        add(m, tr("打开 VCD…"), self.open_wave, glyph="wave")
        add(m, tr("按信号与时段打开…"), self.open_segment, "Ctrl+Alt+O", "open")
        add(m, tr("重选当前波形的信号与时段…"), lambda: self.open_segment(True), glyph="cursor")
        add(m, tr("在波形中定位光标信号"), self.trace_symbol, "Ctrl+Alt+W", "wave")
        add(m, tr("定位波形游标…"), self.results.wave.position_cursors, glyph="cursor")
        add(m, tr("定位首次失败时刻"), self.results.locate_failure, "Ctrl+Alt+E", "cursor")
        add(m, tr("数值曲线与定点统计…"), self.results.wave.canvas.configure_plot, "Ctrl+Alt+Q", "pulse")
        add(m, tr("查找波形与测量…"), self.results.wave.measure, "Ctrl+Alt+F", "search")
        add(m, tr("逐拍检查 Valid / Ready…"), self.show_handshake, "Ctrl+Alt+H", "wave")
        add(m, tr("导出波形区间 CSV…"), self.results.wave.export_csv, glyph="save")
        add(m, tr("比对当前显示信号…"), self.results.wave.compare_file, glyph="compare")
        m.addSeparator()
        add(m, tr("添加波形书签…"), self.results.wave.canvas.add_mark, "Ctrl+Alt+N", "marker")
        add(m, tr("管理波形书签…"), self.results.wave.canvas.manage_marks, "Ctrl+Shift+B", "list")
        add(
            m, tr("上一个波形书签"), lambda: self.results.wave.canvas.next_mark(False), "Shift+F6", "previous"
        )
        add(m, tr("下一个波形书签"), self.results.wave.canvas.next_mark, "F6", "next")
        m.addSeparator()
        add(m, tr("保存波形配置…"), self.results.wave.save_view, glyph="save")
        add(m, tr("加载波形配置…"), self.results.wave.open_view, glyph="open")
        add(m, tr("重置波形显示"), self.results.wave.defaults, glyph="refresh")
        m.addSeparator()
        add(m, tr("用外部查看器打开"), self.results.wave.open_external, glyph="ext")
        m = self.menus.addMenu(tr("工具"))
        add(m, tr("生成具名例化…"), lambda: self.generate("instance"), "Ctrl+Alt+I", "box")
        add(m, tr("生成空连接例化…"), lambda: self.generate("empty"))
        add(m, tr("生成 Testbench…"), lambda: self.generate("bench"), "Ctrl+Alt+T", "code")
        m.addSeparator()
        add(m, tr("RTL 跨时钟域检查…"), self.inspect_cdc, "Ctrl+Alt+C", "tree", True)
        add(m, tr("实现报告与时序对比…"), self.inspect_timing, "Ctrl+Alt+F8", "pulse")
        add(m, tr("核对顶层与 XDC"), self.inspect_xdc, glyph="pins")
        add(m, tr("导出管脚核对 CSV…"), self.export_csv)
        add(m, tr("启动 pcb2xdc"), self.open_external, glyph="ext")
        m.addSeparator()
        add(m, tr("工具路径…"), self.tool_paths, glyph="settings")
        m = self.menus.addMenu("AI")
        add(m, tr("显示 / 收起 AI 助手"), self.toggle_ai, "Ctrl+Alt+A", "spark")
        add(m, tr("补全光标处"), lambda: self.ai_action("complete"), "Alt+\\", "code")
        add(m, tr("快捷补全光标处…"), lambda: self.ai.quick_complete(self.project), "Ctrl+Alt+Space", "spark")
        add(m, tr("恢复快捷补全预览"), lambda: self.ai.clear_quick())
        add(m, tr("排查代码 Bug"), lambda: self.ai_action("debug"), "Ctrl+Alt+D", "bug")
        add(m, tr("分析仿真日志"), lambda: self.ai_action("debug", True), "Ctrl+Alt+L", "terminal")
        add(m, tr("分析波形区间…"), lambda: self.ai_action("wave"), "Ctrl+Alt+Y", "wave")
        add(m, tr("修复选区"), lambda: self.ai_action("fix"))
        add(m, tr("生成自检 Testbench…"), lambda: self.ai_action("bench"), "Ctrl+Alt+B", "batch")
        add(m, tr("解释代码"), lambda: self.ai_action("explain"))
        add(m, tr("设置 API 与获取模型…"), lambda: self.ai.settings(), glyph="settings")
        m = self.menus.addMenu(tr("帮助"))
        add(m, tr("上手指南与快捷键"), self.help_page, "F1", "help")
        add(m, tr("打开示例工程"), lambda: self.open_project(example_directory()), block=True)
        add(
            m, tr("打开流接口握手示例"), lambda: self.open_project(example_directory(stream=True)), block=True
        )
        add(
            m,
            tr("新建随机反压回归示例"),
            lambda: self.open_project(example_directory(True, stream=True)),
            block=True,
        )
        add(
            m,
            tr("打开 XSim 混合仿真示例"),
            lambda: self.open_project(example_directory(mixed=True)),
            block=True,
        )
        add(
            m,
            tr("打开替代模型与数据示例"),
            lambda: self.open_project(example_directory(variants=True)),
            block=True,
        )
        add(
            m, tr("打开双时钟握手示例"), lambda: self.open_project(example_directory(bridge=True)), block=True
        )
        add(m, tr("查看时序分析演示"), lambda: self.inspect_timing(demo=True), glyph="pulse")
        add(m, tr("关于 Verilog Studio"), self.about)

    def select_language(self, lang):
        try:
            choose(app_home(), lang)
        except OSError as exc:
            for item in self.language_actions.actions():
                item.setChecked(item.data() == ui_language())
            self.warn(str(exc))
            return
        if lang != ui_language():
            QMessageBox.information(
                self,
                "Language / 语言",
                "下次启动时将使用简体中文。当前工程保持打开。\nChinese will be used at next launch."
                if lang == "zh"
                else "English will be used at next launch. Your project stays open.\n下次启动时将使用英文。",
            )

    def show_handshake(self):
        self.results.show_page(0)
        self.results.wave.handshake()

    def install_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self.cycle(1))
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self.cycle(-1))
        QShortcut(
            QKeySequence("F3"),
            self,
            activated=lambda: self.active_command("next", lambda: self.find_bar.step(1)),
        )
        QShortcut(
            QKeySequence("Shift+F3"),
            self,
            activated=lambda: self.active_command("previous", lambda: self.find_bar.step(-1)),
        )

    def cycle(self, step):
        if self.editors.count():
            self.editors.setCurrentIndex((self.editors.currentIndex() + step) % self.editors.count())

    def update_recent(self):
        self.recent.clear()
        for s in self.state.get("recent", []):
            if s and Path(s).exists():
                action(self.recent, s, lambda path=s: self.open_project(path))
        self.recent.setEnabled(bool(self.recent.actions()))

    def set_font_size(self, n):
        self.font_size = min(30, max(11, n))
        for e in self.all_views():
            e.set_font_size(self.font_size)
        self.update_web_config()
        self.say(tr("编辑器字号  {0} px", self.font_size))

    def toggle_map(self):
        self.minimap = not self.minimap
        for e in self.all_views():
            e.show_map = self.minimap
            e._resize()
        self.update_web_config()

    def nativeEvent(self, event_type, message):
        if event_type == b"windows_generic_MSG" and message:
            msg = MSG.from_address(int(message))
            code = msg.message
            if code == 0x8319:  # WM_APP + 0x319. Only a pane number crosses the message queue.
                groups = getattr(self, "groups", ())
                if 0 <= msg.wParam < len(groups):
                    page = groups[msg.wParam].web.page
                    if page is not None:
                        page.notify_messages()
                return True, 0
            if hasattr(self, "live_resize"):
                if code == WM_NCMOUSEMOVE:
                    self.live_resize.border_hover(msg.wParam)
                if code == WM_SIZE and self.live_resize.queue_size(msg.wParam, msg.lParam):
                    return True, 0
                self.live_resize.message(code)
                if code in (WM_RESIZE_FRAME, WM_RESIZE_LAYOUT):
                    return True, 0
            if code == 0x0232 and hasattr(self, "results"):  # WM_EXITSIZEMOVE
                self.results.wave.canvas.finish_resize()
                for group in self.groups:
                    if group.web.page:
                        group.web.page.bounds()
        return super().nativeEvent(event_type, message)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "live_resize"):
            self.live_resize.schedule()
        if hasattr(self, "quick"):
            w = self.width()
            band = w >= 1260, w > 1070, w >= 1380, w >= 1000, w >= 920
            if band != getattr(self, "_width_band", None):
                self._width_band = band
                self.quick.setVisible(band[0])
                self.quick.setFixedWidth(276 if band[2] else 211)
                self.compact_search.setVisible(not band[0])
                self.back_button.setVisible(band[2])
                self.forward_button.setVisible(band[2])
                self.brand.setText("Verilog Studio" if band[1] else "Verilog")
                self.brand.setVisible(band[4])
                self.assistant_btn.setToolButtonStyle(
                    Qt.ToolButtonTextBesideIcon if band[3] else Qt.ToolButtonIconOnly
                )
                self.check_button.setText(tr("检查") if band[3] else "")
                self.check_button.setAccessibleName(self.check_button.toolTip())
                self.run_button.setText(tr("运行仿真  F5") if band[4] else "F5")
        if (
            hasattr(self, "workspace")
            and hasattr(self, "assistant_slot")
            and not self.assistant_slot.isHidden()
            and self.width() < 1370
        ):
            if self.side.isVisible():
                self.hidden_for_ai = True
                self.hide_side()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows" and not getattr(self, "_tracking_screen", False):
            self._tracking_screen = True
            handle = self.windowHandle()
            handle.screenChanged.connect(self.live_resize.watch_screen)
            self.live_resize.watch_screen(handle.screen())

    def show_side(self, n):
        self.leave_focus()
        restore_width = self.side.isHidden()
        self.side.show()
        if restore_width:
            self._size_workspace(self.side_width, self.assistant_slot.width() if self.assistant_slot.isVisible() else 0)
        self.side.show_page(n)
        for i, (item, name) in enumerate(self.rail_buttons):
            item.setChecked(n == i)
            item.setIcon(icon(name, MINT if n == i else DIM, 22))

    def hide_side(self):
        if self.side.isVisible():
            self.side_width = self.side.width()
        self.side.hide()
        for item, name in self.rail_buttons:
            item.setChecked(False)
            item.setIcon(icon(name, DIM, 22))

    def side_toggle(self, n):
        if self.side.isVisible() and self.side.stack.currentIndex() == n:
            self.hide_side()
        else:
            if self.width() < 1370:
                self.toggle_ai(False)
            self.show_side(n)

    def _size_workspace(self, side_width, assistant_width):
        available = self.workspace.width() - self.workspace.handleWidth() * (
            int(side_width > 0) + int(assistant_width > 0)
        )
        self.workspace.setSizes(
            [side_width, max(420, available - side_width - assistant_width), assistant_width]
        )

    @property
    def ai(self):
        if self._assistant is not None:
            return self._assistant
        from .assistant import AiPane

        pane = AiPane(
            self.current,
            self.log_context,
            self.related_modules,
            self.bench_context,
            self.results.wave.ai_context,
            self.proposal_context,
            workspace=lambda: (self.project, self.all_editors(), self.index),
        )
        pane.locate.connect(self.jump)
        pane.closed.connect(lambda: self.toggle_ai(False))
        pane.status.connect(self.say)
        pane.applied.connect(self.ai_applied)
        pane.testReady.connect(self.review_bench)
        pane.quickChanged.connect(self.quick_badge.setVisible)
        pane.hide()
        placeholder = self.workspace.replaceWidget(2, pane)
        self._assistant = self.assistant_slot = pane
        placeholder.deleteLater()
        return pane

    def toggle_ai(self, on=None):
        self.leave_focus()
        on = self.assistant_slot.isHidden() if on is None else on
        if on:
            if self.width() < 1370 and self.side.isVisible():
                self.hidden_for_ai = True
                self.hide_side()
            width = self.side.width() if self.side.isVisible() else 0
            self.ai.show()
            self._size_workspace(width, self.ai_width)
        else:
            if self.assistant_slot.isVisible():
                self.ai_width = self.assistant_slot.width()
            self.assistant_slot.hide()
            if self.hidden_for_ai:
                self.hidden_for_ai = False
                self.show_side(self.side.stack.currentIndex())
        self.assistant_btn.setStyleSheet("background:#332e4a" if on else "")

    def toggle_panel(self):
        if self.view_mode != "work":
            self.leave_focus()
            self.editor_area.show()
            self.results.show()
            self.results.max_btn.setIcon(icon("up", DIM, 16))
            return
        if self.results.isHidden():
            self.show_panel()
        else:
            self.editor_area.show()
            self.results.hide()
            self.results.max_btn.setIcon(icon("up", DIM, 16))

    def show_panel(self):
        if self.view_mode == "code":
            self.leave_focus(restore_tab=False)
        self.results.show()

    def expand_results(self):
        if self.view_mode != "work":
            self.leave_focus(restore_tab=False)
            self.editor_area.show()
            self.results.show()
            self.results.max_btn.setIcon(icon("up", DIM, 16))
            return
        if self.editor_area.isHidden():
            self.editor_area.show()
            self.results.max_btn.setIcon(icon("up", DIM, 16))
        else:
            self.editor_area.hide()
            self.results.max_btn.setIcon(icon("down", DIM, 16))

    def reset_layout(self):
        self.show_side(0)
        self.toggle_ai(False)
        self.results.show()
        self.editor_area.show()
        self.workspace.setSizes([265, 1000, 0])
        self.vertical.setSizes([550, 297])
        self.side.panes.setSizes([365, 205])
        self.results.max_btn.setIcon(icon("up", DIM, 16))
        self.set_font_size(16)

    def open_segment(self, current=False):
        self.results.show_page(0)
        self.results.wave.pick_segment(current)

    def open_wave(self):
        self.results.show_page(0)
        self.results.wave.pick_file()

    def say(self, text):
        if hasattr(self, "state_text"):
            self.state_text.setText(str(text))
            self.state_text.setToolTip(str(text))

    def warn(self, text):
        self.say(str(text).splitlines()[0])
        QMessageBox.warning(self, "Verilog Studio", str(text))

    def about(self):
        t = Tools.discover()
        text = tr(
            "Verilog Studio  {0}\n\nIcarus   {1}\nXSim   {2}\n波形查看器   {3}\n原理图工具   {4}\n本机设置   {5}\n编辑区   {6}\n\nQt  ·  slang  ·  Icarus Verilog",
            VERSION,
            t.iverilog or tr("未找到"),
            t.xsim or tr("未找到"),
            t.viewer or tr("未配置"),
            t.pcb or tr("未配置"),
            app_home(),
            "Monaco 0.58.0 · WebView2" if self.editors.web.live() else tr("经典编辑器"),
        )
        QMessageBox.information(self, tr("关于 Verilog Studio"), text)

    def help_page(self):
        d = QDialog(self)
        lay = setup_dialog(d, tr("上手指南与快捷键"), 765, 570)
        text = QTextBrowser()
        text.setOpenExternalLinks(True)
        text.setMarkdown(
            (ROOT / ("assets/guide.en.md" if english() else "assets/guide.md")).read_text(encoding="utf-8")
        )
        lay.addWidget(text)
        lay.addWidget(button(tr("关闭"), d.accept))
        d.exec_()

    def changeEvent(self, e):
        super().changeEvent(e)
        if hasattr(self, "live_resize") and e.type() in (QEvent.ActivationChange, QEvent.WindowStateChange):
            if e.type() == QEvent.ActivationChange:
                self.live_resize.activation_changed()
            else:
                self.live_resize.abort()
            for group in self.groups:
                if group.web.page:
                    group.web.page.request_bounds()
                    if not self.isMinimized():
                        group.web.request()
        if e.type() == QEvent.ActivationChange and self.isActiveWindow() and hasattr(self, "project"):
            QTimer.singleShot(0, self.check_external)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and all(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            p = Path(url.toLocalFile())
            external_src = p.suffix.lower() in (".v", ".sv", ".vh", ".svh", ".xdc") and (
                not self.project or p.resolve() not in self.project.files
            )
            if p.is_dir() or p.suffix.lower() in FILELISTS | {".xpr"} or external_src:
                self.open_project(p, preview_list=p.is_file() and p.suffix.lower() in FILELISTS)
                break
            if p.is_file():
                self.open_file(p)
        e.acceptProposedAction()

    def closeEvent(self, e: QCloseEvent):
        self.live_resize.abort()
        if self.running:
            if (
                QMessageBox.question(
                    self,
                    tr("正在运行"),
                    tr("停止正在运行的任务并退出？"),
                    QMessageBox.Yes | QMessageBox.Cancel,
                    QMessageBox.Cancel,
                )
                == QMessageBox.Yes
            ):
                self.pending_close = True
                self.stop()
            e.ignore()
            return
        if not self.safe_to_leave():
            self.pending_close = False
            e.ignore()
            return
        if self._assistant is not None and self.ai.client and self.ai.job:
            self.ai.client.stop()
        self.initial_open.stop()
        self.stop_web()
        self.discard_draft()
        self.history_pool.shutdown(wait=True)
        if self.history:
            self.history.close()
            self._history = None
        if self.lock:
            self.lock.unlock()
        if self.loading:
            self.loading.cancel()
            self.loading = None
        self.analysis_timer.stop()
        if self.scan_job:
            self.scan_job.cancel()
            self.scan_job = None
        self.results.wave.clear()
        if self.project:
            self.remember_tabs()
            self.state["last"] = str(self.project.location)
        self.state.update(
            font=self.font_size,
            minimap=self.minimap,
            width=self.width(),
            height=self.height(),
            side_width=self.side.width() if self.side.isVisible() else self.side_width,
            panel_height=self.results.height()
            if self.results.isVisible() and self.editor_area.isVisible()
            else self.wave_height,
            ai_width=self.assistant_slot.width() if self.assistant_slot.isVisible() else self.ai_width,
        )
        try:
            self.save_session()
        except OSError:
            pass
        super().closeEvent(e)
