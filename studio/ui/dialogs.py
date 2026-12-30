"""Configuration editors and quick navigation."""

from copy import deepcopy
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QShortcut,
    QSpinBox,
    QTabWidget,
    QWidget,
)

from ..i18n import tr
from ..project import RTL, resource_paths
from ..runner import Tools
from ..storage import app_home, save_json
from .common import buttons, setup_dialog
from .editor import Highlighter
from .review import ProposalPanel
from .theme import (
    DIM,
    GOLD,
    MUTED,
    TEXT,
    Combo,
    button,
    column,
    file_icon,
    font,
    label,
    row,
)


def field(value="", hint=""):
    edit = QLineEdit(value)
    edit.setPlaceholderText(hint)
    edit.setClearButtonEnabled(True)
    return edit


def combobox(values, value, editable=False):
    combo = Combo()
    combo.setEditable(editable)
    combo.addItems(list(values))
    combo.setCurrentText(value or "")
    return combo


def form():
    layout = QFormLayout()
    layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    layout.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
    layout.setHorizontalSpacing(18)
    layout.setVerticalSpacing(12)
    layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    return layout


class Settings(QDialog):
    def __init__(self, parent, project, index, tab=0):
        super().__init__(parent)
        self.project = project
        cfg = self.options = deepcopy(project.options)
        outer = setup_dialog(self, tr("工程与仿真设置"), 720, 570)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        root = QWidget()
        self.tabs.addTab(root, tr("仿真选项"))
        layout = column(root, (18, 16, 18, 14), 14)
        fields = form()
        self.top = combobox(index.modules, index.default_top(), True)
        self.design = combobox(index.modules, index.default_top(True), True)
        self.backend = combobox(["Icarus", "XSim"], cfg.backend)
        self.language = combobox(["2012", "2005-sv", "2005"], cfg.language)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 86400)
        self.timeout.setValue(cfg.timeout)
        self.timeout.setSuffix(tr(" 秒"))
        self.wave = QCheckBox(tr("自动记录 VCD 波形"))
        self.wave.setChecked(cfg.wave)
        self.isolate = QCheckBox(tr("单独编译各测试顶层，跳过无关的独立测试文件"))
        self.isolate.setChecked(cfg.isolate_tests)
        for name, w in (
            (tr("仿真顶层"), self.top),
            (tr("设计顶层"), self.design),
            (tr("仿真器"), self.backend),
            (tr("语言标准"), self.language),
            (tr("每次运行超时"), self.timeout),
            ("", self.wave),
            ("", self.isolate),
        ):
            fields.addRow(name, w)
        layout.addLayout(fields)
        hint = label(
            tr(
                "Icarus 按指定语言标准运行。XSim 在 2012 和 2005-sv 模式下按 SystemVerilog 编译。\n每次运行保存独立的源码快照、仿真日志和波形。只有明确的自检标记才会判为通过。"
            ),
            DIM,
            12,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()
        if project.model_files:
            note = label(
                tr(
                    "检测到 {0} 个 IP、BD 或非 Verilog 引用。Ctrl+Shift+D 可查看关联仿真模型。",
                    len(project.model_files),
                ),
                GOLD,
            )
            note.setWordWrap(True)
            note.setToolTip("\n".join(str(p) for p in project.model_files))
            layout.addWidget(note)
        files = QWidget()
        self.tabs.addTab(files, tr("编译文件"))
        layout = column(files, (12, 12, 12, 12), 7)
        head = row(spacing=6)
        head.addWidget(label(tr("勾选参与编译的源文件，拖动调整编译顺序。"), MUTED))
        head.addStretch()
        head.addWidget(button(tr("全选"), lambda: self.toggle(True)))
        head.addWidget(button(tr("全不选"), lambda: self.toggle(False)))
        layout.addLayout(head)
        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        layout.addWidget(self.list, 1)
        enabled = project.sources
        for p in [*enabled, *[s for s in project.files if s.suffix.lower() in RTL and s not in enabled]]:
            item = QListWidgetItem(file_icon(p.suffix.lower()), project.rel(p))
            item.setToolTip(str(p))
            item.setData(Qt.UserRole, project.rel(p))
            item.setCheckState(Qt.Checked if p in enabled else Qt.Unchecked)
            item.setFlags(item.flags() & ~Qt.ItemIsDropEnabled)
            self.list.addItem(item)
        layout.addWidget(
            label(tr("头文件通过 include 引入，不单独编译。未勾选文件仍保留在磁盘和工程树中。"), DIM, 12)
        )
        paths = QWidget()
        self.tabs.addTab(paths, tr("宏和包含目录"))
        layout = column(paths, (14, 14, 14, 14), 6)
        self.macros = self.multi(layout, tr("编译宏，每行一个"), cfg.defines, "SIMULATION\nDATA_WIDTH=8")
        self.includes = self.multi(
            layout, tr("包含目录，每行一个，支持相对路径"), cfg.includes, "rtl/include"
        )
        layout.addWidget(button(tr("添加包含目录…"), self.add_inc))
        data = QWidget()
        self.tabs.addTab(data, tr("激励与数据"))
        layout = column(data, (14, 14, 14, 14), 6)
        self.plus = self.multi(layout, tr("仿真运行参数，每行一个"), cfg.plusargs, "+SEED=101")
        self.resources = self.multi(
            layout,
            tr("仿真数据，每行写工程相对路径。指定运行文件名时使用 源路径 => 目标路径"),
            cfg.resources,
            "vectors/input.hex\nip/ram/init.mif => init.mif",
        )
        data_buttons = row(spacing=8)
        data_buttons.addWidget(button(tr("按原相对路径添加…"), self.add_resources))
        local = button(tr("按文件名放入运行根目录…"), lambda: self.add_resources(True))
        local.setToolTip(tr("如 ip/ram/init.mif => init.mif。运行时复制，原文件保持不变。"))
        data_buttons.addWidget(local)
        layout.addLayout(data_buttons)
        models = QWidget()
        self.tabs.addTab(models, tr("XSim 模型"))
        layout = column(models, (14, 14, 14, 14), 7)
        self.vhdl = self.multi(
            layout, tr("补充 VHDL 模型，按编译先后顺序每行一个文件"), cfg.vhdl, "models/gated_word.vhd"
        )
        layout.addWidget(button(tr("添加 VHDL 文件…"), self.add_vhdl))
        self.libs = self.multi(
            layout,
            tr("额外逻辑库名，每行一个，须已在本机 XSim 映射"),
            cfg.xsim_libraries,
            tr("每行填写一个映射好的库名，无需填写 -L"),
        )
        self.dialect = combobox(
            [
                tr("自动 · XPR 按文件类型，其他工程按语言标准"),
                tr("按后缀 · .v 为 Verilog，.sv 为 SystemVerilog"),
                tr("跟随语言标准 · .sv 始终按 SystemVerilog"),
            ],
            "",
        )
        self.dialect.setCurrentIndex(("auto", "extension", "language").index(cfg.xsim_dialect))
        layout.addWidget(self.dialect)
        compile_line = row(spacing=9)
        self.xsim_opt = combobox(
            [
                tr("跟随工具默认"),
                tr("0 · 关闭优化"),
                tr("1 · 基础优化"),
                tr("2 · 常用优化"),
                tr("3 · 高级优化"),
            ],
            "",
        )
        self.xsim_opt.setCurrentIndex(cfg.xsim_opt + 1)
        self.xsim_opt.setToolTip(tr("较低等级可减轻展开时的编译开销，运行时可能变慢。仅影响 XSim。"))
        self.xsim_mt = combobox([tr("自动"), tr("关闭并行"), *[str(i) for i in range(2, 65)]], "")
        self.xsim_mt.setCurrentIndex(cfg.xsim_mt)
        self.xsim_mt.setToolTip(tr("xelab 并行编译任务数，与仿真排队规则独立。"))
        for caption, widget in ((tr("展开优化"), self.xsim_opt), (tr("并行编译"), self.xsim_mt)):
            compile_line.addWidget(label(caption))
            compile_line.addWidget(widget, 1)
        layout.addLayout(compile_line)
        self.mode2008 = QCheckBox(tr("将上述模型按 VHDL-2008 编译"))
        self.mode2008.setChecked(cfg.vhdl_2008)
        self.glbl = QCheckBox(tr("展开全局模块 glbl（优先使用功能网表中的定义，否则从本机 Vivado 加载）"))
        self.glbl.setChecked(cfg.xsim_glbl)
        self.relax = QCheckBox(tr("使用 --relax 放宽 XSim 语言规则（仅用于兼容既有工程）"))
        self.relax.setChecked(cfg.xsim_relax)
        layout.addWidget(self.relax)
        layout.addWidget(self.mode2008)
        layout.addWidget(self.glbl)
        hint = label(
            tr(
                "混合仿真仍以 Verilog 或 SystemVerilog 模块为顶层。加入模型、逻辑库或 glbl 会使用 XSim。Ctrl+F7 仅检查 Verilog 部分，混合绑定请按 F7 验证。"
            ),
            DIM,
            12,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.tabs.setCurrentIndex(tab)
        outer.addLayout(buttons(self, tr("保存工程设置"), self.apply))

    def toggle(self, checked):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def multi(self, layout, title, lines, hint):
        layout.addWidget(label(title))
        widget = QPlainTextEdit("\n".join(lines))
        widget.setFont(font(14, mono=True))
        widget.setPlaceholderText(hint)
        layout.addWidget(widget, 1)
        return widget

    def add_inc(self):
        p = QFileDialog.getExistingDirectory(self, tr("包含目录"), str(self.project.root))
        if p:
            self.includes.appendPlainText(self.project.rel(Path(p)))

    def add_resources(self, flat=False):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            tr("选择工程数据文件"),
            str(self.project.root),
            tr("数据 (*.hex *.mem *.dat *.mif *.txt *.coe)"),
        )
        for p in paths:
            rel = self.project.rel(Path(p))
            self.resources.appendPlainText(
                rel + " => " + Path(p).name if flat and rel != Path(p).name else rel
            )

    def add_vhdl(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("选择 VHDL 仿真模型"), str(self.project.root), tr("VHDL 模型 (*.vhd *.vhdl)")
        )
        for p in paths:
            self.vhdl.appendPlainText(self.project.rel(Path(p).resolve()))
        if paths:
            self.backend.setCurrentText("XSim")

    def lines(self, w):
        return list(dict.fromkeys(v.strip() for v in w.toPlainText().splitlines() if v.strip()))

    def apply(self):
        cfg = self.options
        cfg.top = self.top.currentText().strip()
        cfg.design = self.design.currentText().strip()
        cfg.language = self.language.currentText()
        cfg.backend = self.backend.currentText()
        cfg.timeout = self.timeout.value()
        cfg.wave = self.wave.isChecked()
        cfg.isolate_tests = self.isolate.isChecked()
        cfg.defines = self.lines(self.macros)
        cfg.includes = self.lines(self.includes)
        cfg.plusargs = self.lines(self.plus)
        cfg.resources = self.lines(self.resources)
        cfg.vhdl = self.lines(self.vhdl)
        cfg.xsim_libraries = self.lines(self.libs)
        cfg.vhdl_2008 = self.mode2008.isChecked()
        cfg.xsim_dialect = ("auto", "extension", "language")[self.dialect.currentIndex()]
        cfg.xsim_glbl = self.glbl.isChecked()
        cfg.xsim_relax = self.relax.isChecked()
        cfg.xsim_opt = self.xsim_opt.currentIndex() - 1
        cfg.xsim_mt = self.xsim_mt.currentIndex()
        if cfg.vhdl or cfg.xsim_libraries or cfg.xsim_glbl:
            cfg.backend = "XSim"
        cfg.order, cfg.excluded = [], []
        for i in range(self.list.count()):
            item = self.list.item(i)
            cfg.order.append(item.data(Qt.UserRole))
            if item.checkState() != Qt.Checked:
                cfg.excluded.append(item.data(Qt.UserRole))
        try:
            cfg.validate()
            missing = [s for s in cfg.includes if not self.project.path(s).is_dir()]
            if missing:
                raise ValueError(tr("找不到包含目录 ") + ", ".join(missing))
            if missing := ([s for s in cfg.vhdl if not self.project.path(s).is_file()]):
                raise ValueError(tr("找不到 VHDL 文件 ") + ", ".join(missing))
            for source, target in resource_paths(cfg.resources):
                path = self.project.path(source)
                if not path.is_relative_to(self.project.root) or not path.is_file():
                    raise ValueError(tr("找不到工程内的仿真数据文件 ") + source)
        except ValueError as exc:
            QMessageBox.warning(self, tr("配置错误"), str(exc))
            return
        self.accept()


class Paths(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        lay = setup_dialog(self, tr("工具路径"), 720, 410)
        lay.addWidget(label(tr("留空时自动探测。可在下方指定其他版本。"), MUTED))
        self.fields = {}
        tools = Tools.discover()
        self.paths = (
            ("icarus_dir", tr("Icarus Verilog   ·   bin 目录"), tools.iverilog),
            ("xsim_dir", tr("Vivado XSim   ·   bin 目录"), tools.xvlog),
            ("viewer", tr("外部波形查看器   ·   Surfer / GTKWave"), tools.viewer),
            ("pcb", tr("原理图转约束工具   ·   pcb2xdc"), tools.pcb),
        )
        from ..storage import json_data

        init = json_data(app_home() / "tools.json")
        for name, title, tool_path in self.paths:
            is_dir = name.endswith("_dir")
            default = (str(Path(tool_path).parent) if is_dir else tool_path) if tool_path else tr("未检测到")
            lay.addWidget(label(title, TEXT))
            line = row(spacing=6)
            box = field(init.get(name, ""), default)
            box.setToolTip(default)
            line.addWidget(box, 1)
            line.addWidget(button(tr("浏览…"), lambda w=box, d=is_dir: self.browse(w, d)))
            lay.addLayout(line)
            self.fields[name] = box
        lay.addStretch()
        lay.addLayout(buttons(self, tr("保存"), self.apply))

    def browse(self, w, folder):
        p = (
            QFileDialog.getExistingDirectory(self, tr("选择工具目录"), w.text())
            if folder
            else QFileDialog.getOpenFileName(self, tr("选择程序"), w.text(), tr("Windows 程序 (*.exe)"))[0]
        )
        if p:
            w.setText(p)

    def apply(self):
        cfg = {k: v.text().strip() for k, v in self.fields.items()}
        for key, val in cfg.items():
            if not val:
                continue
            p = Path(val)
            names = {
                "icarus_dir": ["iverilog.exe", "vvp.exe"],
                "xsim_dir": ["xvlog.bat", "xelab.bat", "xsim.bat"],
            }.get(key)
            if (
                not p.is_absolute()
                or (names and not all((p / n).is_file() for n in names))
                or (not names and (not p.is_file() or p.suffix.lower() != ".exe"))
            ):
                QMessageBox.warning(
                    self, tr("无效工具路径"), tr("请检查文件是否存在，以及目录下的工具是否齐全。\n") + val
                )
                return
        try:
            save_json(app_home() / "tools.json", cfg)
        except OSError as exc:
            QMessageBox.warning(self, tr("写入失败"), str(exc))
            return
        self.accept()


class Picker(QDialog):
    def __init__(self, parent, title, values):
        super().__init__(parent)
        self.values = values
        self.chosen = None
        lay = setup_dialog(self, title, 660, 455)
        self.query = field(hint=title + tr("，输入任意部分，按 Enter 确认"))
        self.query.textChanged.connect(self.search)
        self.items = QListWidget()
        lay.addWidget(self.query)
        lay.addWidget(self.items, 1)
        self.query.returnPressed.connect(self.select)
        self.items.itemActivated.connect(self.select)
        QShortcut(QKeySequence("Down"), self, activated=lambda: self.move_by(1))
        QShortcut(QKeySequence("Up"), self, activated=lambda: self.move_by(-1))
        self.search("")
        self.query.setFocus()

    def move_by(self, delta):
        self.items.setCurrentRow(max(0, min(self.items.count() - 1, self.items.currentRow() + delta)))

    def search(self, q):
        self.items.clear()
        q = q.strip().lower()
        score = []
        for i, (title, obj) in enumerate(self.values):
            s = title.lower()
            if all(token in s for token in q.split()):
                kind = 0 if s.startswith(q) or Path(s).name.startswith(q) else 1
            else:
                seq = iter(s)
                if not all(char in seq for char in q):
                    continue
                kind = 2
            score.append((kind, i))
        for _, i in sorted(score)[:350]:
            title, obj = self.values[i]
            item = QListWidgetItem(title)
            if isinstance(obj, Path):
                item.setIcon(file_icon(obj.suffix.lower()))
            item.setData(Qt.UserRole, i)
            self.items.addItem(item)
        self.items.setCurrentRow(0)

    def select(self, *args):
        item = self.items.currentItem()
        if item:
            self.chosen = self.values[item.data(Qt.UserRole)][1]
            self.accept()


class ListPreview(QDialog):
    def __init__(self, parent, project, index):
        super().__init__(parent)
        layout = setup_dialog(self, tr("预览编译清单"), 780, 565)
        cfg = project.options
        layout.addWidget(
            label(
                tr(
                    "{0}    ·    {1} 个编译单元    ·    {2} 个模块",
                    project.title,
                    len(project.sources),
                    len(index.modules),
                ),
                TEXT,
                15,
            )
        )
        lines = [
            tr("仿真顶层    ") + (index.default_top() or tr("待选择")),
            tr("语言标准    ") + cfg.language,
            tr("隔离独立测试文件    ") + (tr("开启") if cfg.isolate_tests else tr("关闭")),
        ]
        if project.warnings:
            lines += ["", tr("工程提示"), *project.warnings]
        for title, values in (
            (tr("顺序"), [project.rel(p) for p in project.sources]),
            (tr("宏"), cfg.defines),
            (tr("包含目录"), [project.rel(p) for p in project.includes]),
            (tr("编译清单"), [project.rel(p) for p in project.manifests]),
        ):
            if values:
                lines += ["", title, *[f"  {i:>3}    {item}" for i, item in enumerate(values, 1)]]
        self.edit = QPlainTextEdit()
        self.edit.setReadOnly(True)
        self.edit.setFont(font(14, mono=True))
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.edit.setPlainText("\n".join(lines))
        layout.addWidget(self.edit, 1)
        desc = label(
            tr("仅载入清单列出的文件。工程设置另行保存，不改写原清单。打开后可按 Ctrl+, 调整。"), DIM, 12
        )
        desc.setWordWrap(True)
        layout.addWidget(desc)
        layout.addLayout(buttons(self, tr("打开工程")))


class Preview(QDialog):
    def __init__(self, parent, title, text, confirm=tr("插入编辑器"), *, proposal=None):
        super().__init__(parent)
        lay = setup_dialog(self, title, 780, 640)
        self.edit = QPlainTextEdit()
        self.edit.setFont(font(15, mono=True))
        self.edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.edit.setPlainText(text)
        self.lexer = Highlighter(self.edit.document(), ".v")
        lay.addWidget(self.edit, 1)
        if proposal is not None:
            self.checks = ProposalPanel(self, self.edit, proposal)
            lay.addWidget(self.checks)
        line = row(spacing=8)
        self.info = label(tr("请复核参数、时钟、复位与信号连接。"), DIM, 12)
        line.addWidget(self.info, 1)
        line.addWidget(button(tr("复制"), self.copy, image="copy"))
        line.addWidget(button(tr("关闭"), self.reject))
        line.addWidget(button(confirm, self.accept, "primary"))
        lay.addLayout(line)

    def copy(self):
        QApplication.clipboard().setText(self.edit.toPlainText())
        self.info.setText(tr("已复制到剪贴板"))
