"""Project tree, module navigation, literal workspace search and regression selection."""

import re

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont
from PyQt5.QtWidgets import (
    QCheckBox,
    QFrame,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QSplitter,
    QStackedWidget,
    QTreeWidgetItem,
)

from ..i18n import tr
from ..project import RTL, natural
from ..storage import read_source
from .common import Job, action, tree
from .theme import (
    BLUE,
    CYAN,
    DIM,
    GOLD,
    MINT,
    MUTED,
    TEXT,
    VIOLET,
    Combo,
    button,
    column,
    file_icon,
    font,
    frame,
    icon,
    label,
    row,
    separator,
    tool,
)


def header(title, *items):
    h = frame("side", 38)
    layout = row(h, (13, 3, 7, 3), 1)
    layout.addWidget(label(title, TEXT, 13, QFont.DemiBold), 1)
    for item in items:
        layout.addWidget(item)
    return h


def split(vertical=False):
    w = QSplitter(Qt.Vertical if vertical else Qt.Horizontal)
    w.setChildrenCollapsible(False)
    w.setHandleWidth(2)
    return w


def file_item(parent, name, path):
    item = QTreeWidgetItem(parent, [name])
    item.setData(0, Qt.UserRole, path)
    item.setIcon(0, file_icon(path.suffix.lower()))
    item.setToolTip(0, str(path))
    return item


def visit_hierarchy(tree_widget, index, name):
    tree_widget.clear()
    if not name:
        return
    budget = [1600]

    def add(parent, kind, instance, seen):
        budget[0] -= 1
        mod = index.unit(kind)
        title = instance.name if instance else kind
        item = QTreeWidgetItem(parent, [title])
        item.setIcon(
            0, icon("box" if instance else "chip", MINT if not instance else (BLUE if mod else GOLD), 16)
        )
        if mod:
            tag = tr("VHDL 模型   ·   ") if mod.vhdl else ""
            item.setToolTip(0, tr("{0}{1}   ·   {2}  {3} 行", tag, kind, mod.path.name, mod.line))
            if mod.vhdl:
                item.setIcon(0, file_icon(mod.path.suffix.lower()))
                item.setForeground(0, QColor(CYAN))
            item.setData(0, Qt.UserRole, (mod.path, mod.line))
        else:
            item.setToolTip(0, tr("未找到模块定义，可能是 IP、原语或缺失源文件。"))
            item.setForeground(0, QColor(GOLD))
        if not mod or kind in seen or len(seen) > 48:
            return
        for child in mod.instances:
            if budget[0] <= 0:
                item.setToolTip(0, tr("层次数量超过显示上限，更多内容请用模块导航。"))
                break
            add(item, child.module, child, seen | {kind})
        item.setExpanded(len(seen) < 2)

    add(tree_widget, name, None, set())


class Explorer(QFrame):
    openFile = pyqtSignal(object, int)
    command = pyqtSignal(str, object)
    configChanged = pyqtSignal(str, str)
    batch = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("side")
        self.setMinimumWidth(207)
        self.project = None
        self.index = None
        self.items = {}
        self.search_job = None
        self.saved_text = lambda: {}
        outer = column(self)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self._build_explorer()
        self._build_search()
        self._build_outline()
        self._build_batch()
        self._bench_dirty = False
        self._top_entries = ()
        self.stack.currentChanged.connect(self._activate_page)
        outer.addWidget(separator(False))
        config = frame("config")
        config_layout = column(config, (12, 6, 12, 12), 7)
        c = row()
        c.addWidget(label(tr("仿真配置"), TEXT, 13, QFont.DemiBold), 1)
        c.addWidget(
            tool(
                "settings",
                tr("工程与仿真设置"),
                lambda: self.command.emit("settings", None),
                side=25,
                size=16,
            )
        )
        config_layout.addLayout(c)
        self.top = Combo()
        self.backend = Combo()
        self.backend.addItems(["Icarus", "XSim"])
        self.top.setToolTip(tr("仿真顶层模块"))
        self.backend.setToolTip(tr("仿真器"))
        for text, widget in ((tr("顶层"), self.top), (tr("引擎"), self.backend)):
            s = row(spacing=7)
            name = label(text, DIM, 12)
            name.setFixedWidth(
                max(name.fontMetrics().horizontalAdvance(v) for v in (tr("顶层"), tr("引擎"))) + 2
            )
            s.addWidget(name)
            widget.setMinimumWidth(100)
            s.addWidget(widget, 1)
            config_layout.addLayout(s)
        self.top.activated.connect(self._config)
        self.backend.activated.connect(self._config)
        outer.addWidget(config)

    def _build_explorer(self):
        page = frame("side")
        self.stack.addWidget(page)
        lay = column(page)
        lay.addWidget(
            header(
                tr("资源管理器"),
                tool("new", tr("新建源文件"), lambda: self.command.emit("new", None), size=16, side=26),
                tool("open", tr("打开文件夹"), lambda: self.command.emit("open", None), size=16, side=26),
                tool(
                    "refresh", tr("刷新工程树"), lambda: self.command.emit("refresh", None), size=15, side=26
                ),
            )
        )
        lay.addWidget(separator(False))
        self.panes = split(True)
        lay.addWidget(self.panes, 1)
        self.files = tree()
        self.files.setIconSize(QSize(17, 17))
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self.menu)
        self.files.itemClicked.connect(self.clicked)
        self.files.itemActivated.connect(self.activated)
        self.panes.addWidget(self.files)
        self.files.setMinimumHeight(100)
        sub = frame("side")
        section = column(sub)
        section.addWidget(
            header(
                tr("模块层次"),
                tool("tree", tr("查看设计和模块列表"), lambda: self.command.emit("outline", None), size=16),
            )
        )
        self.nested = tree()
        self.nested.itemClicked.connect(self.jump)
        self.nested.itemActivated.connect(self.jump)
        section.addWidget(self.nested, 1)
        sub.setMinimumHeight(92)
        self.panes.addWidget(sub)
        self.panes.setStretchFactor(0, 3)
        self.panes.setStretchFactor(1, 2)
        self.panes.setSizes([365, 205])

    def _build_search(self):
        page = frame("side")
        self.stack.addWidget(page)
        layout = column(page)
        layout.addWidget(header(tr("工程搜索")))
        top = column(margins=(10, 0, 10, 7), spacing=8)
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText(tr("输入文本，回车搜索"))
        self.query.returnPressed.connect(self.search)
        self.case = QCheckBox(tr("区分大小写"))
        self.count = label("", DIM, 12)
        top.addWidget(self.query)
        top.addWidget(self.case)
        top.addWidget(self.count)
        layout.addLayout(top)
        self.results = tree()
        self.results.itemClicked.connect(self.jump)
        self.results.itemActivated.connect(self.jump)
        layout.addWidget(self.results, 1)

    def _build_outline(self):
        page = frame("side")
        self.stack.addWidget(page)
        lay = column(page)
        self._outline_dirty = True
        self._last_outline_filter = None
        self._unopened = {}
        self._expanded = None
        self._outline_timer = QTimer(self)
        self._outline_timer.setSingleShot(True)
        self._outline_timer.timeout.connect(self.show_modules)
        self.module_count = label("", DIM, 12)
        lay.addWidget(header(tr("模块与端口"), self.module_count))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(tr("筛选模块或信号"))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._outline_query)
        bar = row(margins=(10, 0, 10, 7))
        bar.addWidget(self.filter)
        lay.addLayout(bar)
        self.no_modules = label("", DIM, 12)
        self.no_modules.setAlignment(Qt.AlignCenter)
        self.no_modules.setFixedHeight(36)
        self.no_modules.hide()
        lay.addWidget(self.no_modules)
        self.outline = tree()
        self.outline.itemExpanded.connect(self._expand_symbols)
        self.outline.itemClicked.connect(self.jump)
        self.outline.itemActivated.connect(self.jump)
        self.outline.setContextMenuPolicy(Qt.CustomContextMenu)
        self.outline.customContextMenuRequested.connect(self.module_menu)
        lay.addWidget(self.outline, 1)

    def _build_batch(self):
        page = frame("side")
        self.stack.addWidget(page)
        lay = column(page)
        lay.addWidget(
            header(
                tr("批量回归"), tool("settings", tr("工程设置"), lambda: self.command.emit("settings", None))
            )
        )
        sub = column(margins=(12, 2, 12, 10), spacing=9)
        hint = label(tr("勾选需要仿真的顶层。每个顶层单独编译，结果保存在运行记录中。"), MUTED, 12)
        hint.setWordWrap(True)
        sub.addWidget(hint)
        self.tests_only = QCheckBox(tr("仅显示识别到的测试顶层"))
        self.tests_only.setChecked(True)
        self.tests_only.toggled.connect(self.fill_benches)
        sub.addWidget(self.tests_only)
        lay.addLayout(sub)
        self.benches = QListWidget()
        lay.addWidget(self.benches, 1)
        controls = column(margins=(12, 8, 12, 12), spacing=8)
        self.run_batch = button(tr("运行所选测试"), self.submit, "primary", "batch")
        controls.addWidget(self.run_batch)
        controls.addWidget(
            button(tr("回归方案与结果…"), lambda: self.command.emit("suite", None), image="history")
        )
        lay.addLayout(controls)

    def show_page(self, n):
        self.stack.setCurrentIndex(n)
        self._activate_page(n)
        if n == 1:
            self.query.setFocus()
            self.query.selectAll()
        if n == 2:
            self.filter.setFocus()

    def _config(self, *_):
        if self.project:
            self.configChanged.emit(self.top.currentText(), self.backend.currentText())

    def set_project(self, p, idx):
        if self.search_job:
            self.search_job.cancel()
        self.results.clear()
        self.count.setText("")
        if self.project is None or p.location != self.project.location:
            self._outline_timer.stop()
            self._last_outline_filter = None
            self._expanded = None
            self._unopened.clear()
            self.outline.clear()
            self.filter.blockSignals(True)
            self.filter.clear()
            self.filter.blockSignals(False)
            self.benches.clear()
            self._top_entries = ()
        self.project = p
        enabled = self.files.updatesEnabled()
        if enabled:
            self.files.setUpdatesEnabled(False)
        try:
            self._files_tree(p)
        finally:
            if enabled:
                self.files.setUpdatesEnabled(True)
        self.set_index(idx, True)

    def _files_tree(self, p):
        # Assemble the tree offscreen. Inserting into hundreds of expanded Qt nodes
        # individually triggered a layout pass per file on some Windows styles.
        self.files.clear()
        self.items.clear()
        root = QTreeWidgetItem([p.title])
        root.setFont(0, font(13, QFont.DemiBold))
        root.setIcon(0, icon("chip", MINT, 17))
        root.setToolTip(0, str(p.location))
        folders = {(): root}
        excluded = set(p.options.excluded)
        order = {"rtl": 0, "src": 0, "sim": 1, "tb": 1, "constraints": 2}

        def group(parts):
            if parts not in folders:
                parent = group(parts[:-1])
                f = QTreeWidgetItem(parent, [parts[-1]])
                f.setIcon(0, icon("folder", "#9ab2cf", 17))
                folders[parts] = f
            return folders[parts]

        rows = []
        for path in p.files:
            rel = p.rel(path)
            parts = rel.split("/")
            location = (
                (tr("外部文件"), path.parent.name) if not path.is_relative_to(p.root) else tuple(parts[:-1])
            )
            rows.append(
                ((order.get(parts[0].lower(), 3), len(parts) == 1, natural(rel)), path, rel, location)
            )
        for _, path, rel, parts in sorted(rows, key=lambda row: row[0]):
            item = file_item(group(parts), path.name, path)
            self.items[path] = item
            if rel in excluded:
                item.setForeground(0, QColor("#647389"))
                item.setToolTip(0, tr("已从编译中排除\n") + str(path))
        models = p.model_files
        if models:
            folder = group((tr("IP 与其他依赖"),))
            for f in models:
                i = QTreeWidgetItem(folder, [f.name])
                i.setForeground(0, QColor(GOLD))
                i.setIcon(0, icon("box", GOLD))
                i.setToolTip(0, tr("仅读取到引用，未包含仿真模型。\n") + str(f))
        self.files.addTopLevelItem(root)
        for parts, folder in folders.items():
            if parts != (tr("IP 与其他依赖"),) and (len(p.files) < 52 or len(parts) <= 2):
                folder.setExpanded(True)

    def set_index(self, idx, reset=False):
        self.index = idx
        current = self.top.currentText()
        selected = idx.default_top() if reset or current not in idx.modules else current
        entries = list(dict.fromkeys([*idx.benches(), *idx.modules]))
        if selected and selected not in entries:
            entries.insert(0, selected)
        if tuple(entries) != self._top_entries:
            self.top.clear()
            self.top.addItems(entries)
            self._top_entries = tuple(entries)
        if self.top.currentText() != selected:
            self.top.setCurrentText(selected)
        self.top.setToolTip(tr("仿真顶层   ") + selected)
        self.backend.setCurrentText(idx.project.options.backend)
        visit_hierarchy(self.nested, idx, selected)
        self._outline_dirty = self._bench_dirty = True
        self._outline_timer.stop()
        if reset:
            self.benches.clear()
        if not self.isHidden():
            self._activate_page(self.stack.currentIndex())

    def focus_file(self, path):
        if path in self.items:
            self.files.setCurrentItem(self.items[path])
            self.files.scrollToItem(self.items[path])

    def _outline_query(self, *_):
        if self.index is None:
            return
        self._outline_dirty = True
        if self.isHidden() or self.stack.currentIndex() != 2:
            return
        if len(self.index.modules) + len(self.index.models) > 100:
            self._outline_timer.start(95)
        else:
            self.show_modules()

    def _activate_page(self, n):
        if n == 2 and self._outline_dirty:
            self.show_modules()
        if n == 3 and self._bench_dirty:
            self.fill_benches()

    def _expand_symbols(self, root):
        # Build just the selected module. Empty or previously populated nodes do no work.
        pending = self._unopened.pop(id(root), None)
        if pending is None:
            return
        mod, q = pending
        name = mod.name
        key = name.casefold() if mod.vhdl else name
        ports = {p.name: p for p in mod.ports}
        instances = {i.name: i for i in mod.instances}
        root.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)
        for symbol, line in mod.symbols.items():
            if symbol == key or (q and q not in symbol.casefold()):
                continue
            desc = symbol
            tint = DIM
            if symbol in ports:
                port = ports[symbol]
                desc += f"   {port.direction} {port.width}".rstrip()
                tint = CYAN if port.direction == "input" else VIOLET
            elif symbol in mod.parameters:
                desc += "  =  " + mod.parameters[symbol]
                tint = GOLD
            elif symbol in instances:
                desc += "  ·  " + instances[symbol].module
                tint = BLUE
            child = QTreeWidgetItem(root, [desc])
            child.setData(0, Qt.UserRole, (mod.path, line, 1, name))
            child.setForeground(0, QColor(tint))
            child.setToolTip(0, desc)

    def show_modules(self, *args):
        self._outline_timer.stop()
        tree_widget = self.outline
        self._outline_dirty = False
        q = self.filter.text().strip().casefold()
        if self.index is None:
            self._unopened.clear()
            tree_widget.clear()
            return
        units = [*self.index.modules.values(), *self.index.models.values()]
        visible = []
        for mod in units:
            term = "" if not q or q in mod.name.casefold() else q
            if not term or any(term in x.casefold() for x in mod.symbols):
                visible.append((mod, term))
        same_filter = q == self._last_outline_filter
        scroll = tree_widget.verticalScrollBar().value() if same_filter else 0
        if not self._last_outline_filter and tree_widget.topLevelItemCount():
            self._expanded = {
                (n.data(0, Qt.UserRole)[0], n.text(0))
                for n in (tree_widget.topLevelItem(i) for i in range(tree_widget.topLevelItemCount()))
                if n.isExpanded()
            }
        self._last_outline_filter = q
        enabled = tree_widget.updatesEnabled()
        if enabled:
            tree_widget.setUpdatesEnabled(False)
        try:
            self._unopened.clear()
            tree_widget.clear()
            small = (len(visible) < 3 and self._expanded is None) or (q and len(visible) <= 40)
            for mod, term in visible:
                name = mod.name
                root = QTreeWidgetItem(tree_widget, [name])
                root.setData(0, Qt.UserRole, (mod.path, mod.line, 1, name))
                if mod.vhdl:
                    root.setIcon(0, file_icon(mod.path.suffix.lower()))
                    root.setToolTip(0, tr("XSim 的 VHDL 模型，双击定位到实体"))
                else:
                    root.setIcon(0, icon("box", MINT))
                    root.setToolTip(
                        0, tr("{0}  ·  第 {1} 行\n右键设为顶层或生成代码", mod.path.name, mod.line)
                    )
                key = name.casefold() if mod.vhdl else name
                if len(mod.symbols) > int(key in mod.symbols):
                    root.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                    self._unopened[id(root)] = (mod, term)
                    if small or (not q and self._expanded and (mod.path, name) in self._expanded):
                        root.setExpanded(True)
            self.module_count.setText(f"{len(visible)} / {len(units)}" if q else str(len(units)))
            if not visible:
                self.no_modules.setText(tr("没有匹配的模块或信号") if q else tr("此工程尚未识别到模块"))
            self.no_modules.setVisible(not visible)
            tree_widget.verticalScrollBar().setValue(scroll)
        finally:
            if enabled:
                tree_widget.setUpdatesEnabled(True)

    def fill_benches(self, *args, reset=False):
        if not self.index:
            return
        previous = (
            {}
            if reset
            else {
                self.benches.item(n).text(): self.benches.item(n).checkState()
                for n in range(self.benches.count())
            }
        )
        self.benches.clear()
        self._bench_dirty = False
        tests = self.index.benches()
        test_set = set(tests)
        for name in tests if self.tests_only.isChecked() else self.index.modules:
            item = QListWidgetItem(name)
            item.setCheckState(previous.get(name, Qt.Checked if name in test_set else Qt.Unchecked))
            self.benches.addItem(item)

    def submit(self):
        self.batch.emit(
            [
                self.benches.item(n).text()
                for n in range(self.benches.count())
                if self.benches.item(n).checkState() == Qt.Checked
            ]
        )

    def clicked(self, item, _):
        p = item.data(0, Qt.UserRole)
        if p:
            self.openFile.emit(p, 0)
        elif item.childCount():
            item.setExpanded(not item.isExpanded())

    def activated(self, item, _):
        p = item.data(0, Qt.UserRole)
        if p:
            self.openFile.emit(p, 0)

    def jump(self, item, _):
        dest = item.data(0, Qt.UserRole)
        if dest:
            self.command.emit("jump", dest)
        elif item.childCount():
            item.setExpanded(not item.isExpanded())

    def module_menu(self, p):
        item = self.outline.itemAt(p)
        if item and (dest := item.data(0, Qt.UserRole)) and dest[3] in self.index.modules:
            menu = QMenu(self)
            self.module_actions(menu, dest[3])
            menu.exec_(self.outline.viewport().mapToGlobal(p))

    def module_actions(self, menu, name):
        for label_text, key in (
            (tr("设为仿真顶层"), "sim_top"),
            (tr("设为设计顶层"), "design_top"),
            (tr("生成例化"), "instance"),
            (tr("生成 Testbench"), "bench"),
        ):
            action(menu, label_text, lambda k=key: self.command.emit(k, name))

    def menu(self, pos):
        item = self.files.itemAt(pos)
        p = item.data(0, Qt.UserRole) if item else None
        menu = QMenu(self)
        action(menu, tr("新建模块…"), lambda: self.command.emit("new", p), glyph="new")
        action(menu, tr("加入源文件…"), lambda: self.command.emit("add", None), glyph="add")
        if p:
            action(menu, tr("复制文件路径"), lambda: self.command.emit("copy_path", p), glyph="copy")
            action(menu, tr("在资源管理器中显示"), lambda: self.command.emit("locate", p), glyph="folder")
            if p.suffix.lower() in RTL:
                menu.addSeparator()
                action(menu, tr("加入 / 排除编译"), lambda: self.command.emit("exclude", p))
                entry = self.index.files.get(p)
                if entry:
                    for m in entry.modules:
                        self.module_actions(menu.addMenu(m.name) if len(entry.modules) > 1 else menu, m.name)
        menu.exec_(self.files.viewport().mapToGlobal(pos))

    def search_references(self, path, row, column, word):
        from ..references import references

        if self.search_job:
            self.search_job.cancel()
        self.results.clear()
        self.query.setText(word)
        self.count.setText(tr("正在查找模块内引用与具名连接…"))
        idx = self.index
        memory = self.saved_text()

        def work(emit, cancel):
            return references(idx, memory, path, row, column, word, cancel.is_set)

        def done(data):
            if data and job is self.search_job:
                self.show_hits(data, True)

        def fail(exc):
            if job is self.search_job:
                self.count.setText(str(exc))
                self.count.setToolTip(str(exc))

        job = self.search_job = Job(self, work, done, fail).start()

    def search(self):
        if self.search_job:
            self.search_job.cancel()
        self.results.clear()
        q = self.query.text()
        if not q or not self.project:
            self.count.setText("")
            return
        self.count.setText(tr("搜索中…"))
        memory = self.saved_text()
        paths = list(self.project.files)
        pattern = re.compile(re.escape(q), 0 if self.case.isChecked() else re.I)

        def work(emit, cancel):
            hits = {}
            cnt, skipped = 0, 0
            for path in paths:
                if cancel.is_set():
                    return
                if path.suffix.lower() == ".vcd":
                    continue
                try:
                    if path in memory:
                        text = memory[path]
                    elif path.stat().st_size > 8 * 1024 * 1024:
                        skipped += 1
                        continue
                    else:
                        text = read_source(path)
                except (OSError, ValueError):
                    skipped += 1
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    for m in pattern.finditer(line):
                        col = len(line[: m.start()].encode("utf-16-le")) // 2 + 1
                        hits.setdefault(path, []).append((i, col, line.strip()[:260]))
                        cnt += 1
                        if cnt >= 2000:
                            return hits, cnt, skipped
            return hits, cnt, skipped

        def done(data):
            if not data or job != self.search_job:
                return
            self.show_hits(data)

        job = self.search_job = Job(self, work, done).start()

    def show_hits(self, data, refs=False):
        hits, cnt, skipped = data
        kind = tr("代码引用") if refs else tr("文本")
        suffix = "+" if cnt >= 2000 and not refs else ""
        self.count.setText(
            tr("{0}  {1}{2} 处  ·  {3} 个文件", kind, cnt, suffix, len(hits))
            + (tr("  ·  跳过 {0}", skipped) if skipped else "")
        )
        hint = tr("基于模块声明和具名连接，含声明。按回车改为工程全文搜索。") if refs else tr("工程全文搜索")
        self.count.setToolTip(hint + (tr("  仅展示前 2000 处。") if cnt >= 2000 else ""))
        room = 2000
        for f, rows in hits.items():
            group = QTreeWidgetItem(self.results, [f"{f.name}  ({len(rows)})"])
            group.setIcon(0, file_icon(f.suffix.lower()))
            group.setToolTip(0, str(f))
            for n, col, text in rows[:room]:
                child = QTreeWidgetItem(group, [f"{n}  {text}"])
                child.setData(0, Qt.UserRole, (f, n, col))
                child.setToolTip(0, text)
                child.setForeground(0, QColor(MUTED))
            group.setExpanded(True)
            room -= len(rows)
            if room <= 0:
                break
