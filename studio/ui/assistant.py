"""The AI pane always stages a visible draft. Applying text is a separate undoable action."""

import difflib
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

from PyQt5 import sip
from PyQt5.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QFont, QSyntaxHighlighter, QTextCursor
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QLineEdit,
    QPlainTextEdit,
    QTabWidget,
)

from ..ai import (
    ACTIONS,
    GUIDANCE,
    LEVELS,
    PRESETS,
    STYLES,
    ApiError,
    Profiles,
    capability,
    payload,
    prompt_text,
    replacement,
)
from ..client import Client
from ..context import Quote
from ..findings import Span
from ..i18n import tr
from ..storage import digest
from .common import Job, buttons, setup_dialog
from .context import ContextControls
from .dialogs import field, form
from .editor import Highlighter, _format
from .review import ProposalPanel
from .theme import (
    CYAN,
    DIM,
    MINT,
    MUTED,
    RED,
    TEXT,
    VIOLET,
    Combo,
    button,
    column,
    font,
    label,
    row,
    separator,
    tool,
)


def populate_levels(combo, profile):
    name, levels = capability(profile)
    with QSignalBlocker(combo):
        combo.clear()
        for v in ["auto", *levels]:
            combo.addItem(LEVELS[v], v)
        combo.setCurrentIndex(max(0, combo.findData(profile.level)))
        combo.setEnabled(bool(levels))
    if name == tr("固定开启"):
        tip = tr("此模型始终开启思考。")
    elif not levels:
        tip = tr("没有可确认的思考档位。使用模型默认值，不发送思考参数。")
    elif name == "deepseek":
        tip = tr("关闭时传 thinking.type，指定强度时同时传 reasoning_effort。")
    else:
        tip = tr("字段 {0}。选“模型默认”时省略参数。", name)
    combo.setToolTip(tip)
    return tip


def model_selector(hint):
    combo = Combo()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.lineEdit().setPlaceholderText(hint)
    popup = combo.completer()
    popup.setCompletionMode(QCompleter.PopupCompletion)
    popup.setCaseSensitivity(Qt.CaseInsensitive)
    popup.setFilterMode(Qt.MatchContains)
    combo.setToolTip(tr("输入模型名的一部分即可搜索。也可粘贴完整模型 ID。"))
    return combo


def model_options(combo, p):
    with QSignalBlocker(combo):
        combo.clear()
        combo.addItems(list(p.models))
        combo.setCurrentText(p.model)
        if combo.lineEdit():
            combo.lineEdit().setCursorPosition(0)


class AiSettings(QDialog):
    def __init__(self, parent, profiles):
        super().__init__(parent)
        self.original = profiles
        try:
            disk_changed = profiles.changed_externally()
        except OSError:
            disk_changed = False
        self.profiles = Profiles(profiles.path) if disk_changed else deepcopy(profiles)
        self.working = None
        self.client = None
        self.loading = False
        self.bound = None
        lay = setup_dialog(self, tr("AI 服务与模型"), 720, 615)
        intro = label(tr("从服务端获取当前密钥可见的模型，也可以手工输入模型 ID。"), TEXT, 14, QFont.Medium)
        lay.addWidget(intro)
        f = form()
        self.service = Combo()
        for name, (title, *_) in PRESETS.items():
            self.service.addItem(title, name)
        self.protocol = Combo()
        self.protocol.addItem("Responses  /responses", "responses")
        self.protocol.addItem("Chat Completions  /chat/completions", "chat")
        self.protocol.addItem("Anthropic Messages  /messages", "messages")
        self.url = field(hint=tr("https://…/v1  或  http://127.0.0.1:端口/v1"))
        self.api_key = field(hint=tr("输入 API Key，不会写入工程文件"))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setContextMenuPolicy(Qt.NoContextMenu)
        self.eye = tool("eye", tr("按住查看密钥"), side=30, size=17)
        self.eye.pressed.connect(lambda: self.api_key.setEchoMode(QLineEdit.Normal))
        self.eye.released.connect(lambda: self.api_key.setEchoMode(QLineEdit.Password))
        keyline = row(spacing=5)
        keyline.addWidget(self.api_key, 1)
        keyline.addWidget(self.eye)
        self.remember = QCheckBox(tr("在此 Windows 账号下加密记住密钥"))
        self.environment = QCheckBox(tr("从环境变量读取"))
        check = row(spacing=10)
        check.addWidget(self.remember)
        check.addWidget(self.environment)
        check.addStretch()
        self.model = model_selector(tr("获取模型后可搜索，或手动填写模型 ID"))
        self.refresh = button(tr("获取模型"), self.fetch, "", "refresh")
        self.test_btn = button(tr("测试模型"), self.test_model, "", "check")
        self.test_btn.setToolTip(tr("将向所选模型发送“请只回复 OK”，可能产生 API 费用。没有源码和日志。"))
        self.test_btn.setAutoDefault(False)
        model_line = row(spacing=6)
        model_line.addWidget(self.model, 1)
        model_line.addWidget(self.refresh)
        model_line.addWidget(self.test_btn)
        self.level = Combo()
        self.style = Combo()
        for k, v in STYLES.items():
            self.style.addItem(v, k)
        self.hint = label("", MUTED, 12)
        self.hint.setWordWrap(True)
        self.stream = QCheckBox(tr("流式输出回答"))
        f.addRow(tr("服务商"), self.service)
        f.addRow(tr("基础地址"), self.url)
        f.addRow(tr("接口协议"), self.protocol)
        f.addRow("API Key", keyline)
        f.addRow("", check)
        f.addRow(tr("模型"), model_line)
        f.addRow(tr("思考参数"), self.style)
        f.addRow(tr("思考程度"), self.level)
        f.addRow("", self.hint)
        f.addRow("", self.stream)
        lay.addLayout(f)
        self.info = label("", CYAN, 12)
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.info)
        lay.addStretch()
        note = label(
            tr(
                "获取模型仅查询列表，可能含非文本模型。“测试模型”使用当前思考和流式设置，只发送“请只回复 OK”，不附加源码或日志。测试和正式请求都可能产生 API 费用。"
            ),
            DIM,
            12,
        )
        note.setWordWrap(True)
        lay.addWidget(note)
        self.actions = buttons(self, tr("保存设置"), self.apply)
        lay.addLayout(self.actions)
        self.service.setCurrentIndex(max(0, self.service.findData(self.profiles.active)))
        self.service.currentIndexChanged.connect(self.switch)
        self.model.currentTextChanged.connect(self.levels)
        self.style.currentIndexChanged.connect(self.levels)
        self.protocol.currentIndexChanged.connect(self.levels)
        self.url.textEdited.connect(self.new_origin)
        self.url.textChanged.connect(self.guard_origin)
        self.api_key.textEdited.connect(self.new_key)
        self.environment.toggled.connect(self.use_env)
        self.switch()
        if disk_changed:
            self.info.setText(tr("AI 设置已被其他窗口修改。此处显示磁盘版本，保存后生效。"))

    def use_env(self, checked):
        if checked and not self.loading:
            self.api_key.clear()
            self.remember.setChecked(False)
        self.api_key.setEnabled(not checked)
        self.remember.setEnabled(not checked)
        self.eye.setEnabled(not checked)
        if not self.loading:
            self.new_key()

    def new_origin(self, *_):
        if not self.loading:
            self.api_key.clear()
            self.environment.setChecked(False)
            self.remember.setChecked(False)
            self.new_key()

    def guard_origin(self, *_):
        if (
            not self.loading
            and self.bound
            and self.url.text().strip().rstrip("/") != self.bound.url.strip().rstrip("/")
        ):
            self.new_origin()

    def new_key(self, *_):
        if self.loading or not self.bound:
            return
        self.bound.models = {}
        self.bound.refreshed = ""
        self.model.clear()
        self.info.setText(tr("地址或身份已变化，请重新获取模型。"))

    def switch(self, *args):
        if self.bound:
            self.copy_fields()
        self.loading = True
        name = self.service.currentData()
        self.profiles.active = name
        p = self.bound = self.profiles.items[name]
        self.url.setText(p.url)
        self.url.setReadOnly(name not in ("custom", "bailian"))
        self.url.setClearButtonEnabled(name in ("custom", "bailian"))
        self.protocol.setCurrentIndex(max(0, self.protocol.findData(p.protocol)))
        self.protocol.model().item(self.protocol.findData("messages")).setEnabled(
            name in ("custom", "claude")
        )
        self.protocol.setEnabled(name in ("custom", "openai"))
        self.style.setCurrentIndex(max(0, self.style.findData(p.style)))
        self.style.setEnabled(name == "custom")
        self.api_key.setText(p.key)
        self.stream.setChecked(p.stream)
        self.remember.setChecked(p.remember)
        var = PRESETS[name][3]
        self.environment.setVisible(bool(var))
        self.environment.setText(tr("使用环境变量"))
        self.environment.setToolTip(tr("从环境变量 ") + var + tr(" 读取密钥，仅用于官方地址。"))
        self.environment.setChecked(p.env)
        self.use_env(p.env)
        model_options(self.model, p)
        self.info.setText(
            tr("缓存 {0} 个模型   ·   {1}", len(p.models), p.refreshed)
            if p.models
            else (
                tr("可连接本机服务。远程服务要求使用 HTTPS。")
                if name == "custom"
                else tr("请使用 API 平台密钥。")
            )
        )
        if name == "bailian" and not p.models:
            self.info.setText(tr("先填入百炼业务空间专属地址，替换 {WorkspaceId} 并核对地域，再填写密钥。"))
        self.loading = False
        self.levels(reset=True)

    def copy_fields(self):
        p = self.bound
        p.url = self.url.text().strip().rstrip("/")
        p.key = self.api_key.text().strip()
        p.protocol = self.protocol.currentData()
        p.style = self.style.currentData() if p.service == "custom" else "auto"
        p.remember, p.env = self.remember.isChecked(), self.environment.isChecked()
        p.level = self.level.currentData() or "auto"
        p.model = self.model.currentText().strip()
        p.stream = self.stream.isChecked()

    def levels(self, *args, reset=False):
        if self.loading:
            return
        p = self.bound
        chat = self.protocol.currentData() == "chat"
        for mode in ("switch", "bool"):
            self.style.model().item(self.style.findData(mode)).setEnabled(chat)
        if not chat and self.style.currentData() in ("switch", "bool"):
            with QSignalBlocker(self.style):
                self.style.setCurrentIndex(self.style.findData("auto"))
            p.style = "auto"
        if not reset:
            self.copy_fields()
        self.hint.setText(populate_levels(self.level, p))

    def busy(self, b, testing=False):
        for widget in (
            self.service,
            self.url,
            self.model,
            self.style,
            self.level,
            self.protocol,
            self.api_key,
            self.remember,
            self.environment,
            self.stream,
        ):
            widget.setEnabled(not b)
        self.actions.itemAt(2).widget().setEnabled(not b)
        self.refresh.setText(tr("取消") if b and not testing else tr("获取模型"))
        self.refresh.setEnabled(not b or not testing)
        self.test_btn.setText(tr("取消测试") if b and testing else tr("测试模型"))
        self.test_btn.setEnabled(not b or testing)
        if not b:
            self.protocol.setEnabled(self.bound.service in ("custom", "openai"))
            self.style.setEnabled(self.bound.service == "custom")
            self.api_key.setEnabled(not self.environment.isChecked())
            self.remember.setEnabled(not self.environment.isChecked())

    def test_model(self):
        if self.working:
            self.client.stop()
            self.info.setText(tr("正在取消测试…"))
            return
        self.copy_fields()
        p = deepcopy(self.bound)
        try:
            p.endpoint()
            payload(p, tr("请只回复 OK"))
        except (ApiError, ValueError) as exc:
            self.info.setText(str(exc))
            return
        self.client = client = Client(p)
        self.info.setText(tr("正在测试模型，未附加代码和日志…"))
        self.busy(True, testing=True)
        started = monotonic()

        def finish(value, exc=None):
            self.working = None
            self.busy(False)
            self.levels(reset=True)
            if client.cancelled.is_set():
                self.info.setText(tr("已取消模型测试"))
            elif exc:
                self.info.setText(tr("测试失败  ") + str(exc))
            else:
                msg = tr("测试通过  ·  回复 OK") if value.upper() == "OK" else tr("收到正文，未按预期回复 OK")
                self.info.setText(
                    tr(
                        "{0}  ·  {1}  ·  {2}  ·  {3:.2f} 秒",
                        msg,
                        p.model,
                        LEVELS[p.level],
                        monotonic() - started,
                    )
                )

        self.working = Job(
            self, lambda emit, stop: client.test_model(), finish, lambda exc: finish("", exc)
        ).start()

    def fetch(self):
        if self.working:
            self.client.stop()
            self.info.setText(tr("正在取消请求…"))
            return
        self.copy_fields()
        p = self.bound
        self.info.setText(tr("正在读取当前密钥可见的模型…"))
        self.busy(True)
        self.client = client = Client(deepcopy(p))

        def finish(models, exc=None):
            self.working = None
            self.busy(False)
            if client.cancelled.is_set():
                self.info.setText(tr("获取已取消"))
            elif exc:
                self.info.setText(tr("获取失败  ") + str(exc))
            else:
                p.models = models
                p.refreshed = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if p.model not in models:
                    preferred = ("gpt-", "kimi-", "deepseek-", "qwen", "glm-", "gemini-", "claude-")
                    if p.service == "bailian":
                        preferred = ("qwen",)
                    p.model = next(
                        (
                            s
                            for s in models
                            if s.lower().startswith(preferred)
                            and not any(
                                n in s.lower()
                                for n in (
                                    "audio",
                                    "image",
                                    "realtime",
                                    "tts",
                                    "transcribe",
                                    "search",
                                    "embedding",
                                )
                            )
                        ),
                        next(iter(models)),
                    )
                    p.level = "auto"
                model_options(self.model, p)
                self.info.setText(
                    tr("已获取 {0} 个模型   ·   {1}   ·   请核对要使用的文本模型", len(models), p.refreshed)
                )
            self.levels(reset=True)

        self.working = Job(
            self, lambda emit, stop: client.models(), finish, lambda e: finish(None, e)
        ).start()

    def reject(self):
        if self.working:
            self.client.stop()
        super().reject()

    def apply(self):
        if self.working:
            return
        self.copy_fields()
        try:
            self.bound.endpoint()
            self.profiles.save()
        except (OSError, ValueError, ApiError) as exc:
            self.info.setText(str(exc))
            return
        self.original.items = self.profiles.items
        self.original.active = self.profiles.active
        self.original.file_hash = self.profiles.file_hash
        self.original.last_selection = self.profiles.last_selection
        self.accept()


class DiffColors(QSyntaxHighlighter):
    def highlightBlock(self, text):
        if text.startswith("+"):
            self.setFormat(0, len(text), _format(MINT))
        elif text.startswith("-"):
            self.setFormat(0, len(text), _format(RED))
        elif text.startswith("@@"):
            self.setFormat(0, len(text), _format(CYAN))


class ReviewPatch(QDialog):
    def __init__(self, parent, old, new, name, *, verified=0, proposal=None):
        super().__init__(parent)
        self.simulate = False
        self.before = old
        outer = setup_dialog(self, tr("例化排版预览") if verified else tr("修改预览"), 890, 630)
        head = label(tr("{0}    ·    确认后在编辑器中修改，Ctrl+Z 可撤销。", name), TEXT, 14, QFont.Medium)
        head.setWordWrap(True)
        outer.addWidget(head)
        tabs = QTabWidget()
        self.diff = QPlainTextEdit()
        self.diff.setReadOnly(True)
        self.code = QPlainTextEdit()
        for w in (self.diff, self.code):
            w.setLineWrapMode(QPlainTextEdit.NoWrap)
            w.setFont(font(15, mono=True))
        self.syntax = Highlighter(self.code.document(), ".v")
        self.h = DiffColors(self.diff.document())
        tabs.addTab(self.diff, tr("逐行差异"))
        tabs.addTab(self.code, tr("排版结果") if verified else tr("编辑建议"))
        self.code.setPlainText(new)
        self.code.setReadOnly(bool(verified))
        self.update_diff()
        tabs.currentChanged.connect(lambda _: self.update_diff())
        outer.addWidget(tabs, 1)
        if proposal is not None:
            self.checks = ProposalPanel(self, self.code, proposal)
            outer.addWidget(self.checks)
        actions = row(spacing=8)
        hint = (
            tr("已核对 {0} 个代码符号和注释，内容与顺序一致。", verified)
            if verified
            else tr("仅在选择“应用、保存并仿真”时写入磁盘。")
        )
        actions.addWidget(label(hint, MINT if verified else DIM, 12))
        actions.addStretch()
        actions.addWidget(button(tr("取消"), self.reject))
        if not verified:
            actions.addWidget(button(tr("应用、保存并仿真"), self.accept_run))
        actions.addWidget(button(tr("应用到编辑器"), self.accept, "primary"))
        outer.addLayout(actions)

    def update_diff(self):
        before = self.before.splitlines(keepends=True)
        after = self.code.toPlainText().splitlines(keepends=True)
        lines = difflib.unified_diff(before, after, tr("原选区"), tr("建议文本"), lineterm="")
        self.diff.setPlainText("\n".join(v.rstrip("\n") for v in lines) or tr("文本无变化"))

    def accept_run(self):
        self.simulate = True
        self.accept()


@dataclass
class Draft:
    editor: object
    text: str
    start: int
    end: int
    selected: str
    mode: str
    name: str
    dut: str = ""
    bench: str = ""
    quick: bool = False
    quote: Quote = Quote()
    attachments: tuple = ()
    spans: tuple = ()


def quick_identity(project, profile):
    return (
        project.location,
        profile.service,
        profile.endpoint(),
        profile.protocol,
        profile.model,
        profile.level,
        profile.style,
        profile.stream,
        digest(profile.token().encode("utf-8")),
    )


class QuickPreview(QDialog):
    def __init__(self, parent, profile, project, text, local):
        super().__init__(parent)
        layout = setup_dialog(self, tr("快捷补全请求"), 740, 575)
        title = label(
            f"{PRESETS[profile.service][0]}   ·   {profile.model}   ·   {LEVELS[profile.level]}",
            TEXT,
            15,
            QFont.Medium,
        )
        title.setWordWrap(True)
        layout.addWidget(title)
        target = label(profile.endpoint(), CYAN, 12)
        target.setWordWrap(True)
        layout.addWidget(target)
        note = label(
            tr(
                "仅在按快捷键或点击菜单时请求。附加光标前最多 2,600 个字符、后最多 1,000 个字符和编码规则。请检查内容，调用可能产生费用。"
            ),
            MUTED,
            13,
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        tabs = QTabWidget()
        for name, body in ((tr("发送预览"), text), (tr("编码规则"), GUIDANCE)):
            edit = QPlainTextEdit(body)
            edit.setFont(font(14, mono=True))
            edit.setReadOnly(True)
            tabs.addTab(edit, name)
        self.preview = tabs.widget(0)
        cursor = self.preview.document().find("<CURSOR>", max(0, text.find(tr("\n\n上下文\n"))))
        if not cursor.isNull():
            self.preview.setTextCursor(cursor)
        layout.addWidget(tabs, 1)
        self.skip = QCheckBox(tr("本次工程会话对当前模型跳过重复预览，按 Ctrl+Alt+空格 直接请求"))
        self.skip.setEnabled(local)
        layout.addWidget(self.skip)
        hint = label(
            (tr("适用范围  ") + str(project.location) + tr("。点击状态栏“快捷补全”恢复预览。"))
            if local
            else tr("当前文件在工程目录外或未列入工程，每次均需查看预览。"),
            DIM,
            12,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addLayout(buttons(self, tr("发送本次补全")))


class RequestEditor(QPlainTextEdit):
    submit = pyqtSignal()

    def keyPressEvent(self, event):
        if (
            event.key() in (Qt.Key_Return, Qt.Key_Enter)
            and event.modifiers() in (Qt.ControlModifier, Qt.ControlModifier | Qt.KeypadModifier)
            and not self.isReadOnly()
            and not event.isAutoRepeat()
        ):
            event.accept()
            self.submit.emit()
            return
        super().keyPressEvent(event)


class AiPane(QFrame, ContextControls):
    locate = pyqtSignal(object)
    closed = pyqtSignal()
    applied = pyqtSignal(object, bool)
    testReady = pyqtSignal(object, str)
    status = pyqtSignal(str)
    quickChanged = pyqtSignal(bool)

    def __init__(
        self,
        current,
        get_log,
        related,
        bench_context=None,
        wave_context=None,
        proposal_context=None,
        workspace=None,
    ):
        super().__init__()
        self.setMinimumWidth(315)
        self.setObjectName("side")
        self.current = current
        self.get_log = get_log
        self.related = related
        self.bench_context = bench_context
        self.wave_context = wave_context
        self.quick_scope = None
        self.proposal_context = proposal_context
        self.profiles = Profiles()
        self.draft = None
        self.client = None
        self.job = None
        self.code_result = None
        self.buffer = []
        self.stream_timer = QTimer(self)
        self.stream_timer.setInterval(55)
        self.stream_timer.timeout.connect(self.flush)
        lay = column(self, (12, 6, 12, 12), 8)
        top = row(spacing=3)
        top.addWidget(label(tr("AI 助手"), VIOLET, 15, QFont.DemiBold), 1)
        top.addWidget(tool("settings", tr("服务地址、密钥与获取模型"), self.settings, side=26, size=16))
        top.addWidget(tool("close", tr("收起 AI 助手"), self.closed.emit, side=26, size=16))
        lay.addLayout(top)
        self.service = button(tr("设置 API"), self.settings)
        self.model = model_selector(tr("设置 API，获取并搜索模型"))
        self.model.currentTextChanged.connect(self.change_model)
        self.level = Combo()
        self.level.activated.connect(self.persist)
        self.model.activated.connect(self.persist)
        self.model.lineEdit().editingFinished.connect(self.persist)
        lay.addWidget(self.service)
        mf = row(spacing=8)
        mf.addWidget(label(tr("模型"), DIM, 12))
        mf.addWidget(self.model, 1)
        lay.addLayout(mf)
        mf = row(spacing=8)
        mf.addWidget(label(tr("思考"), DIM, 12))
        mf.addWidget(self.level, 1)
        lay.addLayout(mf)
        lay.addWidget(separator(False))
        mode = row(spacing=5)
        self.mode = Combo()
        for name, txt in ACTIONS.items():
            self.mode.addItem(txt, name)
        mode.addWidget(self.mode, 1)
        self.prepare_btn = button(tr("预览上下文"), self.prepare)
        mode.addWidget(self.prepare_btn)
        lay.addLayout(mode)
        self.question = QPlainTextEdit()
        self.question.setPlaceholderText(tr("补充要求，例如检查复位和跨时钟域信号"))
        self.question.setFixedHeight(63)
        lay.addWidget(self.question)
        extras = row(spacing=8)
        self.include_log = QCheckBox(tr("附加仿真日志"))
        self.include_dut = QCheckBox(tr("附加子模块"))
        extras.addWidget(self.include_log)
        extras.addWidget(self.include_dut)
        extras.addStretch()
        lay.addLayout(extras)
        self.init_context(lay, workspace)
        self.tabs = QTabWidget()
        self.request = RequestEditor()
        self.request.submit.connect(self.send)
        self.request.textChanged.connect(self.preview_meta)
        self.request.setFont(font(13, mono=True))
        self.request.setPlaceholderText(
            tr("先选择任务，再点“预览上下文”。这里将显示发送给模型的代码与日志，你可以在发送前删减。")
        )
        self.request.setReadOnly(True)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(font(14, mono=True))
        self.guide = QPlainTextEdit(GUIDANCE)
        self.guide.setReadOnly(True)
        self.tabs.addTab(self.request, tr("发送预览"))
        self.tabs.addTab(self.output, tr("回答"))
        self.tabs.addTab(self.guide, tr("编码规则"))
        self.init_findings()
        lay.addWidget(self.tabs, 1)
        self.message = label("", MUTED, 12)
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.message.setMaximumHeight(72)
        self.message.setTextFormat(Qt.PlainText)
        lay.addWidget(self.message)
        footer = row(spacing=6)
        self.copy_btn = tool(
            "copy", tr("复制回答"), lambda: QApplication.clipboard().setText(self.output.toPlainText())
        )
        self.apply_btn = button(tr("查看差异"), self.review)
        self.send_btn = button(tr("发送请求"), self.send, "purple")
        self.send_btn.setToolTip(tr("在发送预览中按 Ctrl+Enter 提交请求"))
        footer.addWidget(self.copy_btn)
        footer.addStretch()
        footer.addWidget(self.apply_btn)
        footer.addWidget(self.send_btn)
        lay.addLayout(footer)
        for w in (self.mode, self.question, self.include_log, self.include_dut):
            if w is self.mode:
                w.currentIndexChanged.connect(self.invalidate)
            elif w is self.question:
                w.textChanged.connect(self.invalidate)
            else:
                w.toggled.connect(self.invalidate)
        self.refresh()
        self.invalidate()
        if self.profiles.notice:
            self.notify(self.profiles.notice)

    def notify(self, text):
        self.message.setText(str(text))
        self.message.setToolTip(str(text))
        if self.draft and self.draft.quick:
            self.status.emit(str(text))

    def refresh(self):
        self.check_scope()
        p = self.profiles.current()
        title = PRESETS[p.service][0]
        self.service.setText(f"{title}   ·   " + (tr("设置") if p.model else tr("设置 API")))
        self.service.setToolTip(tr("点击配置服务并刷新模型\n") + p.url)
        model_options(self.model, p)
        populate_levels(self.level, p)

    def settings(self):
        if self.job:
            return
        d = AiSettings(self, self.profiles)
        if d.exec_():
            self.clear_quick()
            self.refresh()
            self.notify(tr("已保存服务设置。发送前请确认模型与上下文。"))

    def change_model(self, text):
        if self.job:
            return
        p = self.profiles.current()
        if text.strip() != p.model:
            self.clear_quick()
        p.model = text.strip()
        self.check_scope()
        populate_levels(self.level, p)
        p.level = self.level.currentData() or "auto"

    def persist(self, *args):
        if not self.job:
            p = self.profiles.current()
            if p.level != (self.level.currentData() or "auto") or p.model != self.model.currentText().strip():
                self.clear_quick()
            p.model = self.model.currentText().strip()
            p.level = self.level.currentData() or "auto"
            try:
                self.profiles.save(only_changes=True)
                return True
            except (OSError, ApiError) as exc:
                self.notify(exc)
                return False

    def invalidate(self, *args):
        if self.job:
            return
        if self.draft and self.draft.editor and not sip.isdeleted(self.draft.editor):
            self.draft.editor.dismiss_suggestion()
        self.request.clear()
        self.request.setReadOnly(True)
        self.draft = None
        self.pending = None
        self.buttons_state()
        self.tabs.setTabText(0, tr("发送预览"))
        self.clear_findings()
        self.code_result = None
        self.apply_btn.setEnabled(False)
        self.apply_btn.setText(tr("预览测试") if self.mode.currentData() == "bench" else tr("查看差异"))
        self.send_btn.setEnabled(False)
        self.notify(tr("手动发送前可编辑预览。模型回复不会自动写入文件。"))

    def reset(self):
        self.clear_quick()
        if self.job:
            self.abort()
        self.output.clear()
        self.request.clear()
        self.question.clear()
        self.code_result = self.draft = None
        self.clear_context()
        self.invalidate()

    def clear_quick(self):
        if self.quick_scope is not None:
            self.quick_scope = None
            self.quickChanged.emit(False)
            self.status.emit(tr("快捷补全已恢复逐次预览。"))

    def stop_quick(self):
        if self.job and self.draft and self.draft.quick:
            self.abort()
            return True
        return False

    def quick_complete(self, project):
        if self.stop_quick():
            return
        if self.job:
            self.status.emit(tr("AI 正在处理其他请求。"))
            return
        e = self.current()
        if not project or not e or not e.hdl:
            self.status.emit(tr("请先在 Verilog 或 SystemVerilog 编辑器中放置光标。"))
            return
        if e.textCursor().hasSelection():
            self.status.emit(tr("快捷补全只在光标处插入。选区请用 Alt+反斜杠 预览替换。"))
            return
        if not self.persist():
            self.status.emit(self.message.text())
            return
        p = self.profiles.current()
        try:
            if not p.model or not p.url or (p.service != "custom" and not p.token()):
                self.settings()
                self.status.emit(tr("请确认服务、模型和思考档位，再按 Ctrl+Alt+空格。"))
                return
            who = quick_identity(project, p)
            before, _, after = e.context()
            content = prompt_text(
                "complete",
                tr("未附加源码"),
                0,
                before[-2600:],
                "",
                after[:1000],
                tr("仅补一条语句或一个短代码块，最多 7 行。"),
            )
            payload(p, content)
            self.check_prompt(content)
        except (ApiError, ValueError) as exc:
            self.status.emit(str(exc))
            return
        self.check_scope()
        initial = e.toPlainText()
        point = e.textCursor().position()
        if self.quick_scope is not None and self.quick_scope != who:
            self.clear_quick()
        local = e.path in project.files and e.path.is_relative_to(project.root)
        if self.quick_scope != who or not local:
            dlg = QuickPreview(self.window(), p, project, content, local)
            if not dlg.exec_():
                self.status.emit(tr("已取消快捷补全，没有发送。"))
                return
            if (
                e is not self.current()
                or sip.isdeleted(e)
                or e.toPlainText() != initial
                or e.textCursor().position() != point
                or e.textCursor().hasSelection()
            ):
                self.status.emit(tr("编辑状态已改变，请重新请求。"))
                return
            if local and dlg.skip.isChecked():
                self.quick_scope = who
                self.quickChanged.emit(True)
        self.invalidate()
        self.mode.setCurrentIndex(self.mode.findData("complete"))
        self.include_log.setChecked(False)
        self.include_dut.setChecked(False)
        self.draft = Draft(e, initial, point, point, "", "complete", e.path.name, quick=True)
        self.request.setPlainText(content)
        self.send()
        if self.job:
            self.notify(tr("快捷补全   ·   正在等待 {0}，按 Esc 可停止。", p.model))
            e.setFocus()

    def choose(self, mode, log=False):
        if self.job:
            self.notify(tr("请求进行中。可先停止本次请求。"))
            return
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.include_log.setChecked(log)
        if mode == "wave":
            self.include_dut.setChecked(False)
        self.prepare()

    def prepare(self, *, diagnostic_only=False):
        if self.job:
            return
        self.check_scope()
        self.invalidate()
        mode = self.mode.currentData()
        e = None if diagnostic_only or (self.quoting and mode == "ask") else self.current()
        if not e and mode not in ("ask", "wave"):
            self.notify(tr("请打开待分析的代码文件。"))
            return
        c = e.textCursor() if e else None
        before, sel, after = e.context() if e else ("", "", "")
        name = e.path.name if e else tr("未选择文件")
        line = e.document().findBlock(c.selectionStart()).blockNumber() + 1 if c else 1
        start, end = (c.selectionStart(), c.selectionEnd()) if c else (0, 0)
        if mode == "fix" and not sel:
            self.notify(tr("请先在编辑器中选择需要修复的代码。"))
            self.send_btn.setEnabled(False)
            return
        if mode == "ask" and not self.question.toPlainText().strip():
            self.notify(tr("请填写要向模型提出的问题。自定义提问仅附加选区。"))
            self.question.setFocus()
            return
        target = sel or (e.toPlainText() if mode in ("explain", "debug") else "")
        if target and not sel and mode in ("explain", "debug"):
            line = 1
        dut = bench = ""
        try:
            question = self.question.toPlainText()
            wave = ""
            if mode == "wave":
                if not self.wave_context:
                    raise ValueError(tr("请先载入 VCD 波形。"))
                wave = self.wave_context()
                if not sel:
                    name = tr("未附加源码")
            if mode == "bench":
                if not self.bench_context or not e.hdl:
                    raise ValueError(tr("请打开被测设计文件并把光标放在目标模块内。"))
                dut, bench, target = self.bench_context(e, line)
                question = tr("被测模块为 {0}，测试顶层请命名为 {1}。\n", dut, bench) + question
            content = prompt_text(
                mode,
                name,
                line,
                before,
                target,
                after,
                question,
                self.get_log() if self.include_log.isChecked() else "",
                self.related() if self.include_dut.isChecked() else "",
                wave,
            )
            content, quote, attachments = self.compose(content, not diagnostic_only)
        except (ApiError, ValueError, OSError) as exc:
            self.invalidate()
            self.notify(exc)
            return
        self.draft = Draft(
            e,
            e.toPlainText() if e else "",
            start,
            end,
            sel,
            mode,
            name,
            dut,
            bench,
            quote=quote,
            attachments=attachments,
        )
        if mode == "debug":
            visible = [Span(item.clip.path, item.clip.first, item.text) for item in attachments]
            if e and target:
                visible.append(Span(e.path, line, target))
            self.draft.spans = tuple(visible)
        self.code_result = None
        self.request.setReadOnly(False)
        self.request.setPlainText(content)
        self.tabs.setCurrentIndex(0)
        self.apply_btn.setEnabled(False)
        self.send_btn.setEnabled(True)
        self.notify(
            tr(
                "{0}   ·   {1:,} 字符   ·   引用 {2} 轮，附件 {3} 段。可编辑后按 Ctrl+Enter 提交，编码规则一同发送。",
                name,
                len(content),
                len(quote.numbers),
                len(attachments),
            )
        )
        if mode == "complete" and self.isVisible():
            self.request.setFocus()

    def check_prompt(self, prompt):
        if not prompt.strip():
            raise ApiError(tr("发送内容不能为空。"))
        if len(prompt) > 60000:
            raise ApiError(tr("预览超过 60,000 字符，请先缩短请求。"))
        if any(key and key in prompt for key in (item.token() for item in self.profiles.items.values())):
            raise ApiError(tr("发送预览中包含已配置的 API 密钥，请先删除。"))

    def send(self):
        if self.job:
            self.abort()
            return
        if not self.draft:
            self.prepare()
            return
        if not self.persist():
            return
        if not self.check_scope() or not self.draft:
            return
        p = deepcopy(self.profiles.current())
        prompt = self.request.toPlainText()
        try:
            p.endpoint()
            if not p.model or (not p.token() and p.service != "custom"):
                self.settings()
                return
            payload(p, prompt)
            self.check_prompt(prompt)
            chosen = self.draft.attachments
            if chosen and self.resolve_files(tuple(a.clip for a in chosen)) != chosen:
                raise ValueError(tr("预览后附加文件已变化，请重新预览上下文。"))
        except (ApiError, ValueError, OSError) as exc:
            self.notify(exc)
            return
        self.clear_findings()
        self.pending = (prompt, p.model)
        self.client = client = Client(p)
        if self.draft.editor and not sip.isdeleted(self.draft.editor):
            self.draft.editor.dismiss_suggestion()
        self.output.clear()
        self.code_result = None
        self.buffer.clear()
        self.tabs.setCurrentIndex(1)
        self.set_busy(True)
        self.notify(tr("等待 {0} 回复…", p.model))
        self.stream_timer.start()

        def finish(text, exc=None):
            if self.job is task:
                self.finish(text, exc)

        task = self.job = Job(
            self,
            lambda emit, stop: client.answer(prompt, emit),
            finish,
            lambda exc: finish("", exc),
            lambda part: self.buffer.append(part) if self.job is task else None,
        ).start()

    def abort(self):
        if self.job:
            self.job.cancel()
            self.client.stop()
            self.job = None
            self.stream_timer.stop()
            self.buffer.clear()
            self.pending = None
            self.set_busy(False)
            self.notify(tr("已停止，未应用任何修改。"))

    def set_busy(self, b):
        for widget in (
            self.service,
            self.level,
            self.model,
            self.mode,
            self.prepare_btn,
            self.question,
            self.include_log,
            self.include_dut,
            *self.context_widgets,
        ):
            widget.setEnabled(not b)
        if not b:
            self.refresh()
            self.buttons_state()
        self.request.setReadOnly(b or bool(self.draft and self.draft.quick))
        self.apply_btn.setEnabled(False)
        self.send_btn.setText(tr("停止") if b else tr("发送请求"))
        self.send_btn.setEnabled(bool(b or self.draft))

    def flush(self):
        if self.buffer:
            bar = self.output.verticalScrollBar()
            follow = bar.value() >= bar.maximum() - 4
            c = QTextCursor(self.output.document())
            c.movePosition(QTextCursor.End)
            c.insertText("".join(self.buffer))
            self.buffer.clear()
            if follow:
                bar.setValue(bar.maximum())

    def finish(self, text, err=None):
        self.job = None
        self.stream_timer.stop()
        self.flush()
        self.set_busy(False)
        if err or self.client.cancelled.is_set():
            self.pending = None
        if self.client.cancelled.is_set() or isinstance(err, InterruptedError):
            self.notify(tr("请求已停止，未应用任何修改。"))
        elif err:
            self.notify(tr("请求失败  ") + str(err))
        elif self.draft:
            if self.pending and self.draft.spans:
                self.show_findings(text, self.pending[0], self.draft.spans)
            self.remember_answer(text)
            if self.output.toPlainText() != text:
                self.output.setPlainText(text)
            self.notify(tr("回答完成。{0}请复核代码和验证结论。", self.finding_note))
            if self.draft.mode in ("complete", "fix", "bench"):
                try:
                    self.code_result = replacement(text)
                    self.apply_btn.setEnabled(True)
                    self.notify(tr("建议已生成。请查看差异并确认后再应用。"))
                    d = self.draft
                    if d.quick and (
                        not self.fresh(d)
                        or d.editor.textCursor().position() != d.start
                        or d.editor.textCursor().hasSelection()
                    ):
                        self.apply_btn.setEnabled(False)
                        self.code_result = None
                        self.notify(tr("输入或光标已变化，快捷补全建议已失效。"))
                        return
                    if d.mode == "bench":
                        self.notify(tr("测试平台已生成。请预览并核对激励和期望值，确认后另存为新文件。"))
                    if (
                        d.mode == "complete"
                        and not d.selected
                        and self.fresh(d)
                        and d.editor.textCursor().position() == d.start
                    ):
                        if d.editor.offer_suggestion(self.code_result, lambda: self.accept_inline(d)):
                            self.notify(tr("完整建议已在光标旁显示。Tab 接受，Esc 取消。"))
                            if self.isVisible() and self.window().isActiveWindow():
                                d.editor.setFocus()
                        elif d.quick:
                            self.notify(tr("建议较长，请打开 AI 助手查看差异并核对。"))
                except ApiError as exc:
                    self.notify(exc)

    def fresh(self, d):
        return bool(
            d
            and d.editor
            and d is self.draft
            and d.editor is self.current()
            and not sip.isdeleted(d.editor)
            and d.editor.toPlainText() == d.text
        )

    def accept_inline(self, d):
        if self.fresh(d) and self.code_result and d.editor.textCursor().position() == d.start:
            d.editor.replace_range(d.start, d.end, self.code_result)
            self.invalidate()
            self.notify(tr("已插入编辑器，可按 Ctrl+Z 撤销。"))
            if d.quick:
                self.status.emit(tr("已插入补全，可按 Ctrl+Z 撤销。"))
            self.applied.emit(d.editor, False)

    def review(self):
        d = self.draft
        if not d or self.code_result is None:
            return
        if not self.fresh(d):
            self.notify(tr("文件已切换、关闭或修改，已拒绝写入旧建议。请重新生成。"))
            return
        if d.mode == "bench":
            self.testReady.emit(d, self.code_result)
            return
        candidate = self.proposal_context(d) if self.proposal_context else None
        dlg = ReviewPatch(self, d.selected, self.code_result, d.name, proposal=candidate)
        if not dlg.exec_():
            return
        if not self.fresh(d):
            self.notify(tr("文件内容已变更，建议已失效。"))
            return
        d.editor.replace_range(d.start, d.end, dlg.code.toPlainText())
        self.invalidate()
        self.notify(tr("已应用到编辑器，可用 Ctrl+Z 撤销。"))
        self.applied.emit(d.editor, dlg.simulate)
