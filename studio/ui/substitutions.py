"""Build an explicit one-shot or per-case input map without editing the synthesis source set."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QCheckBox, QDialog, QFileDialog, QRadioButton

from ..i18n import tr
from ..project import natural
from ..substitutions import Inputs
from .common import Job, setup_dialog
from .history import code_view
from .theme import CYAN, GOLD, MINT, MUTED, RED, Combo, button, label, row


def describe_inputs(value):
    parts = []
    if value.substitutions:
        parts.append(tr("替代 {0} 项", len(value.substitutions)))
    if value.resources:
        parts.append(tr("数据 {0} 项", len(value.resources)))
    if value.auto_models:
        parts.append(tr("自动绑定 IP"))
    if value.relax:
        parts.append(tr("放宽语言检查"))
    return "  ·  ".join(parts) or tr("沿用工程设置")


def lines(view):
    return [line.strip() for line in view.toPlainText().splitlines() if line.strip()]


class RunInputs(QDialog):
    def __init__(self, parent, project, engine, top, initial=None, *, once=False):
        super().__init__(parent)
        self.value = initial or Inputs()
        self.project = deepcopy(project)
        self.engine = engine
        self.once = once
        self.job = None
        self.preview = None
        self.checking = False
        self.setMinimumSize(652, 509)
        body = setup_dialog(self, tr("使用临时文件配置运行") if once else tr("用例模型与数据文件"), 836, 663)
        head = row(spacing=10)
        title = label(f"{engine}    ·    {top}", CYAN, 14)
        title.setTextFormat(Qt.PlainText)
        head.addWidget(title, 1)
        if once:
            self.check_only = QRadioButton(tr("只编译和展开"))
            self.sim = QRadioButton(tr("运行仿真"))
            self.check_only.setChecked(True)
            head.addWidget(self.check_only)
            head.addWidget(self.sim)
        body.addLayout(head)
        explain = label(
            tr("文件只影响本次运行及其快照。使用工程内的相对路径，每行一条。仿真前请确认模型和数据来源。")
            if once
            else tr("以下选择只应用于此用例，保存方案时会一同记录。用例内的同名数据目标优先于工程默认值。"),
            MUTED,
            12,
        )
        explain.setWordWrap(True)
        body.addWidget(explain)
        bar = row(spacing=8)
        bar.addWidget(label(tr("替代模型")))
        self.original = Combo()
        self.original.setEditable(True)
        self.original.setInsertPolicy(self.original.NoInsert)
        self.original.setSizeAdjustPolicy(self.original.AdjustToMinimumContentsLengthWithIcon)
        self.original.setMinimumContentsLength(18)
        self.original.setPlaceholderText(tr("输入要替换的文件名，可筛选"))
        self.original.addItems(
            sorted([project.rel(f) for f in project.sources if f.is_relative_to(project.root)], key=natural)
        )
        self.original.setCurrentIndex(-1)
        self.original.lineEdit().setPlaceholderText(tr("查找原始编译文件，再选择替代模型"))
        self.original.completer().setFilterMode(Qt.MatchContains)
        self.original.completer().setCaseSensitivity(Qt.CaseInsensitive)
        from PyQt5.QtWidgets import QCompleter

        self.original.completer().setCompletionMode(QCompleter.PopupCompletion)
        bar.addWidget(self.original, 1)
        bar.addWidget(button(tr("选择替代模型…"), self.pick_model, image="open"))
        body.addLayout(bar)
        self.models = code_view(editable=True)
        self.models.setPlaceholderText(
            tr(
                "rtl/interface.v => sim/interface_stub.v\n选用包含同名模块的行为文件。原文件整份移出本次编译。"
            )
        )
        self.models.setPlainText("\n".join(self.value.substitutions))
        self.models.setMinimumHeight(64)
        body.addWidget(self.models, 2)
        data = row(spacing=8)
        data.addWidget(label(tr("数据文件")))
        data.addWidget(label(tr("复制到仿真目录，可修改 => 后的目标路径"), MUTED, 12))
        data.addStretch()
        data.addWidget(button(tr("添加数据文件…"), self.pick_data, image="add"))
        body.addLayout(data)
        self.data = code_view(editable=True)
        self.data.setPlainText("\n".join(self.value.resources))
        self.data.setPlaceholderText("coeff/fir_a.mif => fir.mif\nvectors/expected.txt => tests/expected.txt")
        self.data.setMinimumHeight(58)
        body.addWidget(self.data, 2)
        config = row(spacing=10)
        self.auto = QCheckBox(tr("XSim 自动绑定已生成的 IP 模型"))
        self.auto.setToolTip(tr("仅读取当前可定位的 IP 或 BD 产物和已映射的逻辑库。冲突数据不会自动选用。"))
        self.relax = QCheckBox(tr("XSim 放宽语言检查（--relax）"))
        self.relax.setToolTip(tr("用于兼容启用了此选项的 Vivado 工程。某些错误会降级成警告。"))
        for box, val in ((self.auto, self.value.auto_models), (self.relax, self.value.relax)):
            box.setChecked(val)
            box.setEnabled(engine == "XSim" or val)
            config.addWidget(box)
        config.addStretch()
        body.addLayout(config)
        self.hint = label(
            tr("可先核对已保存的源文件与模块名。完整端口和行为由编译器及测试台检查。"), MUTED, 12
        )
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        body.addWidget(self.hint)
        self.info = code_view()
        self.info.setMinimumHeight(69)
        self.info.setPlaceholderText(tr("核对结果将列出替代的模块名、额外定义和输入数据。"))
        body.addWidget(self.info, 2)
        foot = row(spacing=8)
        self.inspect = button(tr("核对文件"), self.review, image="check")
        foot.addWidget(self.inspect)
        foot.addStretch()
        foot.addWidget(button(tr("取消"), self.reject))
        self.ok = button(
            tr("按以上配置运行") if once else tr("应用到用例"),
            self.accept,
            "primary",
            "play" if once else "check",
        )
        foot.addWidget(self.ok)
        body.addLayout(foot)
        self.models.textChanged.connect(self.invalidate)
        self.data.textChanged.connect(self.invalidate)
        self.auto.toggled.connect(self.invalidate)
        self.relax.toggled.connect(self.invalidate)
        if self.once and self.value.substitutions:
            self.ok.setText(tr("核对替代模型…"))

    def invalidate(self, *_):
        if self.job:
            self.job.cancel()
            self.job = None
        self.inspect.setEnabled(True)
        self.ok.setEnabled(True)
        self.info.clear()
        self.preview = None
        if self.once:
            self.ok.setText(tr("核对替代模型…") if lines(self.models) else tr("按以上配置运行"))
        self.note(tr("文件设置有变动，请核对同名模块和数据映射。"))

    def note(self, msg, color=MUTED):
        self.hint.setStyleSheet("color:" + color)
        self.hint.setText(str(msg))

    def pick_model(self):
        orig = self.original.currentText().strip()
        if not orig:
            self.note(tr("请先选中或输入要替换的原始文件。"), GOLD)
            self.original.setFocus()
            return
        file, _ = QFileDialog.getOpenFileName(
            self, tr("选择同名模块的替代模型"), str(self.project.root), "Verilog (*.v *.sv)"
        )
        if file:
            self.models.appendPlainText(orig + " => " + self.project.rel(Path(file).resolve()))
            self.original.setCurrentIndex(-1)

    def pick_data(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            tr("选择仿真输入数据"),
            str(self.project.root),
            tr("仿真数据 (*.mif *.mem *.dat *.coe *.hex *.txt *.csv *.bin);;所有文件 (*)"),
        )
        for file in files:
            f = Path(file).resolve()
            self.data.appendPlainText(self.project.rel(f) + " => " + f.name)

    def spec(self):
        return Inputs(
            lines(self.models), lines(self.data), self.auto.isChecked(), self.relax.isChecked()
        ).validate(self.engine)

    def review(self):
        self.invalidate()
        try:
            settings = self.spec()
        except ValueError as exc:
            self.note(exc, RED)
            return
        self.note(tr("正在核对源文件和模块名…"), CYAN)
        self.inspect.setEnabled(False)
        self.ok.setEnabled(False)
        project = self.project
        engine = self.engine

        def worker(_emit, cancel):
            p = settings.apply(project, engine)
            values = []
            for entry in p.substitutions:
                values.extend(
                    [
                        "、".join(entry["modules"])
                        + "   ·   "
                        + entry["original"]
                        + "  →  "
                        + entry["model"],
                        *entry["notes"],
                    ]
                )
            values.extend(tr("数据   ") + r for r in p.options.resources)
            if settings.auto_models:
                values.append(tr("IP 模型将在运行准备阶段按所选顶层扫描。"))
            if p.options.xsim_relax and engine == "XSim":
                values.append(tr("已启用 XSim 放宽语言检查。"))
            return values, any(item["notes"] for item in p.substitutions)

        def done(result):
            if self.job is not job:
                return
            self.job = None
            self.ok.setEnabled(True)
            self.inspect.setEnabled(True)
            self.preview = settings
            if self.once:
                self.ok.setText(tr("确认并运行"))
            values, warn = result
            self.note(
                tr("检测到其他模块或端口差异，请核对下方记录。")
                if warn
                else tr("文件可读取。替换只影响仿真编译清单。"),
                GOLD if warn else MINT,
            )
            self.info.setPlainText("\n".join(values) or tr("当前没有额外的仿真文件。"))

        def error(exc):
            if self.job is not job:
                return
            self.job = None
            self.note(exc, RED)
            self.ok.setEnabled(True)
            self.inspect.setEnabled(True)

        job = self.job = Job(self, worker, done, error).start()

    def accept(self):
        try:
            self.value = self.spec()
        except ValueError as exc:
            self.note(exc, RED)
            return
        if self.once and self.value.substitutions and self.preview != self.value:
            self.review()
            return
        self.checking = self.once and self.check_only.isChecked()
        super().accept()

    def reject(self):
        if self.job:
            self.job.cancel()
            self.job = None
        super().reject()
