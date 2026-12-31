"""Independent editor groups, one source buffer per file and separate per-view cursors."""

from __future__ import annotations

from contextlib import contextmanager

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QSize, Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QWidget,
)

from ..i18n import tr
from .common import action
from .editor import Editor, FindBar
from .sidebar import split
from .theme import DIM, MINT, MUTED, VIOLET, file_icon, frame, label, row, tool


class EditorTabs(QTabWidget):
    def __init__(self, win, number):
        super().__init__()
        self.win = win
        self.number = number
        self.setMinimumSize(185, 115)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setDocumentMode(True)
        self.setTabsClosable(False)
        self.setMovable(True)
        self.setUsesScrollButtons(True)
        self.setElideMode(Qt.ElideMiddle)
        self.setIconSize(QSize(17, 17))
        tabs = self.tabBar()
        tabs.setExpanding(False)
        tabs.setDrawBase(False)
        tabs.setObjectName("editorTabs")
        tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        tabs.customContextMenuRequested.connect(self.tab_menu)
        controls = QWidget()
        layout = row(controls, (4, 2, 4, 2), 2)

        def here(func):
            def run():
                win.activate_group(self)
                func()

            return run

        self.new_btn = tool("add", tr("新建源文件   Ctrl+N"), here(win.create_source), side=26)
        self.save_btn = tool("save", tr("保存   Ctrl+S"), here(win.save), side=26)
        self.split_btn = tool("layout", tr("在另一栏打开此文件   Ctrl+\\"), here(win.split_current), side=26)
        self.panel_btn = tool("tabs", tr("显示 / 收起底部面板   Ctrl+J"), win.toggle_panel, side=26)
        self.join_btn = tool("collapse", tr("合并两个编辑组"), here(win.join_groups), side=26)
        for b in (self.new_btn, self.save_btn, self.split_btn, self.join_btn, self.panel_btn):
            layout.addWidget(b)
        self.setCornerWidget(controls)

        self.crumb_bar = frame("crumb", 34)
        line = row(self.crumb_bar, (10, 2, 7, 2), 5)
        self.file_badge = QLabel()
        line.addWidget(self.file_badge)
        self.crumb = label("", MUTED, 12)
        self.crumb.setTextFormat(Qt.PlainText)
        self.crumb.setMinimumWidth(0)
        self.crumb.setMaximumWidth(440)
        self.crumb.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.module_label = label("", MINT, 12, QFont.Medium, True)
        self.module_label.setMinimumWidth(0)
        self.module_label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        line.addWidget(self.crumb)
        line.addWidget(self.module_label)
        line.addStretch()
        self.make_instance = tool(
            "box",
            tr("按模块端口生成具名例化"),
            here(lambda: win.generate("instance")),
            MUTED,
            15,
            25,
            tr("生成例化"),
            "ghost",
        )
        self.make_tb = tool(
            "code",
            tr("生成测试框架"),
            here(lambda: win.generate("bench")),
            MUTED,
            16,
            25,
            tr("生成 TB"),
            "ghost",
        )
        self.debug = tool("bug", tr("AI 排查 Bug"), here(lambda: win.ai_action("debug")), VIOLET, 16, 25)
        for w in (self.make_instance, self.make_tb, self.debug):
            line.addWidget(w)
        self.crumb_bar.setParent(self)
        self.find = FindBar(self.currentWidget)
        self.find.setParent(self)
        self.find.hide()
        self.find.installEventFilter(self)
        tabs.installEventFilter(self)
        self.placing = False
        self.currentChanged.connect(self.switched)
        self.pending_resize = False
        self.setStyleSheet("QTabWidget::pane {border:0;padding-top:34px}")

    def switched(self, *_):
        if not self.win.shuffling and self.currentWidget() is not None:
            self.win.activate_group(self, force=True)

    def eventFilter(self, obj, event):
        if obj is self.tabBar():
            if event.type() == QEvent.MouseButtonPress and event.button() != Qt.MiddleButton:
                self.win.activate_group(self)
            elif event.type() == QEvent.MouseButtonRelease and event.button() == Qt.MiddleButton:
                i = self.tabBar().tabAt(event.pos())
                if i >= 0:
                    self.win.close_view(self.widget(i))
                return True
        if obj is getattr(self, "find", None) and event.type() in (
            QEvent.Resize,
            QEvent.Show,
            QEvent.Hide,
            QEvent.LayoutRequest,
        ):
            self.request_bars()
        return super().eventFilter(obj, event)

    def request_bars(self):
        if hasattr(self, "pending_resize") and not self.pending_resize:
            self.pending_resize = True
            QTimer.singleShot(0, self.place_bars)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        drag = getattr(self.win, "live_resize", None)
        if drag is not None and drag.controls is not None:
            # The border loop may process a preview before a Qt zero timer.
            # Lay out both the tab actions and the editor once for this size.
            self.place_bars()
            return
        if hasattr(self, "web") and self.web.live():
            self.web.place()
        self.request_bars()

    def showEvent(self, event):
        super().showEvent(event)
        # A document may change while this tab group is hidden. Its previous
        # refresh then exited without delivery. Drain pending host state first.
        if hasattr(self, "web"):
            self.web.request()
        self.request_bars()

    def place_bars(self):
        self.pending_resize = False
        if self.placing or self.isHidden():
            return
        self.placing = True
        try:
            w = self.width()
            pair = self.win.split_open()
            band = (pair, w >= 615, w >= 540, w >= 485, w >= 440, w >= 390, w >= 360, w >= 340, w >= 288)
            if band != getattr(self, "_width_band", None):
                self._width_band = band
                self.new_btn.setVisible(w >= 540)
                self.panel_btn.setVisible(w >= 440)
                self.save_btn.setVisible(w >= 340)
                self.split_btn.setVisible(w >= 288 or not pair)
                self.join_btn.setVisible(pair)
                self.make_instance.setVisible(w >= 485)
                self.make_tb.setVisible(w >= 390)
                self.module_label.setVisible(w >= 360)
                detailed = w >= 615
                for btn in (self.make_instance, self.make_tb):
                    btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if detailed else Qt.ToolButtonIconOnly)
            if not self.find.isHidden():
                self.find.compact(w)
            self._elide_path()
            tab_h = max(37, self.tabBar().height())
            self.crumb_bar.setGeometry(0, tab_h, w, 34)
            if self.crumb_bar.isHidden():
                self.crumb_bar.show()
                self.crumb_bar.raise_()
            h = 0 if self.find.isHidden() else self.find.sizeHint().height()
            if h:
                self.find.setGeometry(0, tab_h + 34, w, h)
                self.find.raise_()
            style = f"QTabWidget::pane {{border:0;padding-top:{34 + h}px}}"
            if self.win.editors is not self and pair:
                style += "QTabBar#editorTabs::tab:selected {border-top:2px solid #556476;color:#b6c1cf}"
            if self.styleSheet() != style:
                self.setStyleSheet(style)
            if hasattr(self, "web"):
                if self.web.live() and not self.web.dirty:
                    self.web.place()
                else:
                    self.web.request()
        finally:
            self.placing = False

    def _elide_path(self):
        if not getattr(self, "_path_text", None):
            return
        room = max(55, min(438, self.width() // 2))
        if room != self._path_room:
            self._path_room = room
            self.crumb.setText(self.crumb.fontMetrics().elidedText(self._path_text, Qt.ElideLeft, room))

    def update_crumb(self):
        ed = self.currentWidget()
        if not ed or not self.win.project:
            self._path_text = None
            self.crumb.clear()
            self.module_label.clear()
            return
        rel = self.win.project.rel(ed.path).replace("/", "   ›   ")
        if rel != getattr(self, "_path_text", None) or self.crumb.toolTip() != str(ed.path):
            self._path_text, self._path_room = rel, None
            self.file_badge.setPixmap(file_icon(ed.path.suffix.lower()).pixmap(16, 16))
            self.crumb.setToolTip(str(ed.path))
            self._elide_path()
        idx = self.win.index
        mod = idx.at(ed.path, ed.textCursor().blockNumber() + 1) if idx else None
        self.module_label.setText(("  ›   " + mod.name) if mod else "")
        self.module_label.setToolTip(mod.name if mod else "")

    def tab_menu(self, pos):
        ed = self.widget(self.tabBar().tabAt(pos))
        if not ed:
            return
        win = self.win
        win.activate_view(ed, False)
        menu = QMenu(self)
        action(menu, tr("在另一栏打开此文件"), win.split_current, glyph="layout")
        action(menu, tr("移动到另一栏"), win.move_current, glyph="forward").setEnabled(
            win.split_open() or self.count() > 1
        )
        if win.split_open():
            action(menu, tr("左右 / 上下切换"), win.rotate_groups)
            action(menu, tr("合并两栏"), win.join_groups)
        menu.addSeparator()
        action(menu, tr("关闭"), lambda: win.close_view(ed))
        action(menu, tr("关闭本栏其他标签"), lambda: win.close_others(ed))
        action(menu, tr("本地文件历史…"), win.restore_history)
        action(menu, tr("复制文件路径"), lambda: QApplication.clipboard().setText(str(ed.path)))
        action(menu, tr("在资源管理器中显示"), lambda: win.locate(ed.path))
        menu.exec_(self.tabBar().mapToGlobal(pos))

    def attach(self, ed):
        i = self.addTab(ed, file_icon(ed.path.suffix.lower()), ed.path.name)
        self.setTabToolTip(i, str(ed.path))
        close = tool(
            "close", tr("关闭  Ctrl+W"), lambda: self.win.close_view(ed), color=DIM, side=19, size=13
        )
        self.tabBar().setTabButton(i, QTabBar.RightSide, close)
        self.win.dirty_tab(ed, ed.document().isModified())

    def views(self):
        return [self.widget(i) for i in range(self.count())]

    def view_for(self, path):
        return next((e for e in self.views() if e.path == path), None)


class PaneActions:
    def init_groups(self):
        self.shuffling = False
        self._scans = set()
        self.editor_splitter = split()
        self.editor_splitter.setHandleWidth(4)
        self.groups = [EditorTabs(self, i) for i in range(2)]
        self.editors = self.groups[0]
        for tabs in self.groups:
            self.editor_splitter.addWidget(tabs)
            self.editor_splitter.setStretchFactor(tabs.number, 1)
        self.groups[1].hide()
        self.init_web()
        self.edit_stack.addWidget(self.editor_splitter)
        QApplication.instance().focusChanged.connect(self.view_focus)

    @property
    def find_bar(self):
        return self.editors.find

    @property
    def tabs(self):
        return self.editors.tabBar()

    def view_focus(self, prev, now):
        if self.shuffling or not now or not self.isVisible():
            return
        for group in self.groups:
            if group is now or group.isAncestorOf(now):
                self.activate_group(group)
                if now is group.currentWidget():
                    self.web_focus(now)
                return

    def activate_group(self, group, force=False):
        if self.shuffling or not group.count() or not (group is not self.editors or force):
            return
        self.editors = group
        self.tab_changed()
        self.web_status()
        for item in self.groups:
            item.request_bars()

    def group_of(self, ed):
        if ed is not None and not sip.isdeleted(ed):
            return next((group for group in self.groups if group.indexOf(ed) >= 0), None)
        return None

    @contextmanager
    def shuffling_views(self):
        prior = self.shuffling
        self.shuffling = True
        try:
            yield
        finally:
            self.shuffling = prior

    def activate_view(self, ed, focus=True):
        group = self.group_of(ed)
        if group:
            with self.shuffling_views():
                group.setCurrentWidget(ed)
            self.activate_group(group, force=True)
            if focus:
                ed.setFocus()
                self.web_focus(ed)

    def split_open(self):
        return bool(self.groups[1].count())

    def all_views(self):
        return [e for group in self.groups for e in group.views()]

    def all_editors(self):
        # Retain one representative for every open document, preferring the active view.
        data = {e.path: e for e in self.all_views()}
        for e in self.editors.views():
            data[e.path] = e
        return list(data.values())

    def connect_editor(self, ed):
        ed.goDefinition.connect(self.definition)
        ed.findReferences.connect(self.find_references)
        ed.formatInstance.connect(self.format_current)
        ed.traceSymbol.connect(self.trace_symbol)
        ed.askAi.connect(self.ai_action)
        ed.stopQuick.connect(lambda: self._assistant and self._assistant.stop_quick())
        ed.findRequested.connect(lambda replace: self.open_find(ed, replace))
        ed.fontChanged.connect(self.set_font_size)
        ed.moved.connect(lambda: self.view_moved(ed))
        ed.modified.connect(lambda modified: self.dirty_tab(ed, modified))
        ed.textChanged.connect(lambda: self.view_text(ed))

    def open_find(self, ed, replace):
        if self.group_of(ed):
            self.activate_view(ed, False)
            self.active_command("replace" if replace else "find", lambda: self.find_bar.present(replace))

    def view_moved(self, ed):
        if self.shuffling or not self.project:
            return
        g = self.group_of(ed)
        if g and g.currentWidget() is ed:
            g.web.selection(ed)
            if g is self.editors:
                self.cursor_changed()
            else:
                g.update_crumb()

    def view_text(self, ed):
        if not self.group_of(ed):
            return
        self.group_of(ed).web.content(ed)
        # Qt emits the same edit notification from every view of one document.
        candidate = self.editors.view_for(ed.path)
        if candidate is None or candidate is ed:
            self.text_changed(ed)

    def dirty_tab(self, ed, modified):
        group = self.group_of(ed)
        if group:
            group.setTabText(group.indexOf(ed), ed.path.name + ("  ●" if modified else ""))

    def close_tab(self, n=-1):
        if isinstance(n, bool) or n < 0:
            n = self.editors.currentIndex()
        return self.close_view(self.editors.widget(n))

    def forget_view(self, ed, other=None):
        g = self.group_of(ed)
        if not g:
            return
        if g.web.current() is ed:
            g.web.reset_view()
        group = getattr(self, "undo_group", None)
        if other is not None and group and ed in group[1]:
            group[1][other] = group[1].pop(ed)
        if other is not None:
            ed.detach_document()
        g.removeTab(g.indexOf(ed))
        ed.deleteLater()
        if other is None:
            ed.release_document()

    def close_view(self, ed):
        if not self.flush_editor():
            return False
        group = self.group_of(ed)
        if not group:
            return False
        peer = self.groups[1 - group.number].view_for(ed.path)
        modified = ed.document().isModified()
        if not peer and not self.safe_to_leave([ed]):
            return False
        new_focus = self.current()
        with self.shuffling_views():
            if not peer:
                self.discard_draft(ed.path)
                self._scans.discard(ed.path)
            self.forget_view(ed, peer)
            if new_focus is ed:
                new_focus = group.currentWidget() or peer
        self.organize(new_focus)
        if modified and not peer and ed.indexable and self.project and not self.loading:
            self.refresh_tree()
        return True

    def clear_tabs(self):
        self._scans.clear()
        with self.shuffling_views():
            for group in self.groups:
                group.web.reset_view()
                group.find.hide()
                for e in group.views():
                    self.forget_view(e, self.groups[1 - group.number].view_for(e.path))
            self.groups[1].hide()
            self.editors = self.groups[0]
            self.edit_stack.setCurrentIndex(1)

    def close_others(self, keep):
        g = self.group_of(keep)
        if g:
            for e in reversed(g.views()):
                if e is not keep and not self.close_view(e):
                    return
            self.activate_view(keep)

    def transfer(self, ed, target):
        source = self.group_of(ed)
        if source.web.current() is ed:
            source.web.reset_view()
        prior = target.view_for(ed.path)
        if prior:
            self.forget_view(ed, prior)
            return prior
        source.removeTab(source.indexOf(ed))
        ed.use_renderer(target.web.enabled())
        target.attach(ed)
        return ed

    def organize(self, focus=None, *, equal=False):
        left, right = self.groups
        with self.shuffling_views():
            if not left.count() and right.count():
                active = right.currentWidget()
                for e in right.views():
                    self.transfer(e, left)
                left.setCurrentWidget(active)
            for g in self.groups:
                if not g.count():
                    g.find.hide()
                else:
                    g.update_crumb()
                    g.find.refresh()
                g.request_bars()
            right.setVisible(bool(right.count()))
            if not right.count():
                right.web.stop()
            if not left.count():
                self.editors = left
                self.edit_stack.setCurrentIndex(1)
                self.tab_changed()
                return
            self.edit_stack.setCurrentIndex(0)
            if equal and right.count():
                self.editor_splitter.setSizes([1, 1])
            if not self.group_of(focus):
                focus = self.editors.currentWidget() or left.currentWidget()
        self.activate_view(focus)

    def copy_view(self, ed, dst):
        previous = dst.view_for(ed.path)
        if previous:
            return previous
        ed.share_document(self.editor_splitter)
        twin = Editor(ed.source, self.font_size, self.minimap, shared=ed, web_mode=dst.web.enabled())
        self.connect_editor(twin)
        dst.attach(twin)
        twin.setTextCursor(ed.textCursor())
        twin.verticalScrollBar().setValue(ed.verticalScrollBar().value())
        twin.horizontalScrollBar().setValue(ed.horizontalScrollBar().value())
        twin.set_issues(self.issues)
        self.fill_completions(twin)
        return twin

    def split_current(self):
        ed = self.current()
        if ed is None or self.loading:
            return
        if not self.flush_editor():
            return
        old = self.split_open()
        dst = self.groups[1 - self.editors.number]
        with self.shuffling_views():
            twin = self.copy_view(ed, dst)
        self.organize(twin, equal=not old)
        self.say(tr("两栏共享同一份源码和撤销记录，各自保留光标与查找条件。"))
        return twin

    def move_current(self):
        ed = self.current()
        if not ed or self.loading:
            return
        if not self.flush_editor():
            return
        old = self.split_open()
        if not old and self.editors.count() == 1:
            return self.split_current()
        with self.shuffling_views():
            focus = self.transfer(ed, self.groups[1 - self.editors.number])
        self.organize(focus, equal=not old)
        return focus

    def join_groups(self):
        if self.loading or not self.split_open() or not self.flush_editor():
            return
        left, right = self.groups
        focus = self.current()
        with self.shuffling_views():
            for e in right.views():
                if e is focus and left.view_for(e.path):
                    self.forget_view(left.view_for(e.path), e)
                self.transfer(e, left)
        self.organize(focus)
        self.say(tr("已合并编辑组，所有打开的文件均已保留。"))

    def rotate_groups(self):
        if not self.split_open():
            self.split_current()
        if self.split_open():
            s = self.editor_splitter
            s.setOrientation(Qt.Vertical if s.orientation() == Qt.Horizontal else Qt.Horizontal)
            s.setSizes([1, 1])

    def focus_group(self, n):
        target = self.groups[n]
        if not target.count() and n == 1:
            return self.split_current()
        if target.count():
            self.activate_view(target.currentWidget())

    def session_groups(self):
        p = self.project

        def record(g):
            return {
                "tabs": [
                    [p.rel(ed.path), ed.textCursor().blockNumber() + 1, ed.textCursor().positionInBlock() + 1]
                    for ed in g.views()
                ],
                "active": p.rel(g.currentWidget().path) if g.count() else "",
            }

        return {
            "groups": [record(g) for g in self.groups],
            "focus": self.editors.number,
            "vertical": self.editor_splitter.orientation() == Qt.Vertical,
            "sizes": self.editor_splitter.sizes(),
        }

    def restore_groups(self, state):
        if not isinstance(state, dict):
            return False
        groups = state.get("groups")
        if not isinstance(groups, list) or len(groups) != 2:
            groups = [{"tabs": state.get("files", []), "active": state.get("active", "")}, {}]
        self.editor_splitter.setOrientation(Qt.Vertical if state.get("vertical") is True else Qt.Horizontal)
        p = self.project
        members = {p.rel(f): f for f in p.files if f.suffix.lower() != ".vcd"}
        for g, recipe in zip(self.groups, groups):
            if not isinstance(recipe, dict) or not isinstance(recipe.get("tabs"), list):
                continue
            for item in recipe["tabs"][:25]:
                if not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], str):
                    continue
                rel, line, col = item
                path = members.get(rel)
                if not path or not path.is_file() or g.view_for(path):
                    continue
                if not all(type(n) is int and 0 < n <= 10**9 for n in (line, col)):
                    line = col = 1
                self.open_file(path, line, col, group=g)
            name = recipe.get("active")
            active = g.view_for(members.get(name)) if isinstance(name, str) else None
            if active:
                self.activate_view(active)
        if not self.all_views():
            return False
        g = self.groups[int(state.get("focus") == 1)]
        self.organize(g.currentWidget(), equal=True)
        sizes = state.get("sizes")
        if (
            self.split_open()
            and isinstance(sizes, list)
            and len(sizes) == 2
            and all(type(n) is int and 0 < n < 50000 for n in sizes)
        ):
            self.editor_splitter.setSizes(sizes)
        return True
