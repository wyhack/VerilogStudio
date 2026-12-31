"""Reversible workbench views. Moving focus never replaces a document."""

from __future__ import annotations

from PyQt5.QtCore import QRect, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import QPushButton, QToolButton

from ..i18n import tr
from .theme import DIM, MINT, font, frame, icon, row


class SearchButton(QPushButton):
    def __init__(self, callback):
        super().__init__()
        self.setAccessibleName(tr("查找文件、模块、符号或命令"))
        self.setToolTip(tr("快速导航  Ctrl+P\n# 模块     @ 本页符号     > 命令"))
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(276, 33)
        self.clicked.connect(lambda: callback())

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            lit = self.underMouse() or self.hasFocus()
            p.setBrush(QColor("#1a2937" if lit else "#101823"))
            p.setPen(QPen(QColor(MINT if lit else "#344455"), 1))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
            icon("search", MINT if lit else "#94a8bf", 17).paint(p, QRect(11, 8, 17, 17))
            p.setFont(font(13))
            p.setPen(QColor("#bccee1" if lit else "#9aacbf"))
            key = "Ctrl P"
            left = 36
            reserve = 59
            name = tr("查找文件、模块或命令") if self.width() > 232 else tr("快速导航")
            p.drawText(
                QRect(left, 0, self.width() - reserve - left, self.height()),
                int(Qt.AlignVCenter | Qt.AlignLeft),
                name,
            )
            box = QRect(self.width() - 50, 7, 41, 19)
            p.setBrush(QColor("#1d2a38"))
            p.setPen(QColor("#344456"))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(QColor("#aec1d4"))
            p.setFont(font(11))
            p.drawText(box, Qt.AlignCenter, key)
        finally:
            p.end()


class ViewModes:
    def make_modes(self):
        self.view_mode = "work"
        self.prior_layout = None
        self.mode_buttons = {}
        strip = frame("modeStrip", 24)
        strip.setFixedWidth(173)
        strip.setStyleSheet("""
            QFrame#modeStrip {background:#101922;border:1px solid #2a3947;border-radius:5px}
            QToolButton#mode {border:0;padding:0;background:transparent;color:#a3b6ca;border-radius:3px;}
            QToolButton#mode:hover {background:#203344;color:#e4eff9;}
            QToolButton#mode:checked {background:#1d4142;color:#66e8c5;}
        """)
        layout = row(strip, (3, 2, 3, 2), 1)
        for mode, title, tip in (
            ("code", tr("代码"), tr("专注代码  F11")),
            ("work", tr("联调"), tr("代码与结果  ·  恢复常规布局")),
            ("wave", tr("波形"), tr("专注波形  Shift+F11")),
        ):
            b = QToolButton()
            b.setObjectName("mode")
            b.setText(title)
            b.setFixedSize(55, 20)
            b.setFont(font(12, QFont.DemiBold))
            b.setAccessibleName(tip)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setChecked(mode == self.view_mode)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda checked=False, m=mode: self.switch_view(m))
            self.mode_buttons[mode] = b
            layout.addWidget(b)
        return strip

    def _indicate_mode(self):
        for mode, b in self.mode_buttons.items():
            b.setChecked(mode == self.view_mode)
        for mode, act in getattr(self, "mode_actions", {}).items():
            act.setChecked(mode == self.view_mode)

    def _capture_layout(self):
        return dict(
            notice=self.state_text.text(),
            main=self.workspace.sizes(),
            vertical=self.vertical.sizes(),
            side=not self.side.isHidden(),
            assistant=not self.assistant_slot.isHidden(),
            panel=not self.results.isHidden(),
            editor=not self.editor_area.isHidden(),
            page=self.results.tabs.currentIndex(),
            hidden_for_ai=self.hidden_for_ai,
        )

    def leave_focus(self, *, restore_tab=True):
        prior = self.prior_layout
        if prior is None:
            return
        self.prior_layout = None
        self.view_mode = "work"
        if self.state_text.text() == getattr(self, "_focus_message", ""):
            self.say(prior["notice"])
        self._indicate_mode()
        self.editor_area.setVisible(prior["editor"])
        self.results.setVisible(prior["panel"])
        if restore_tab:
            self.results.tabs.setCurrentIndex(prior["page"])
        self.results.max_btn.setIcon(icon("up" if prior["editor"] else "down", DIM, 16))
        if prior["side"] and not (prior["assistant"] and self.width() < 1370):
            self.show_side(self.side.stack.currentIndex())
        self.assistant_slot.setVisible(prior["assistant"])
        self.hidden_for_ai = prior["hidden_for_ai"] or (
            prior["assistant"] and prior["side"] and self.width() < 1370
        )
        self.assistant_btn.setStyleSheet("background:#332e4a" if prior["assistant"] else "")
        self.workspace.setSizes(prior["main"])
        self.vertical.setSizes(prior["vertical"])

    def switch_view(self, mode):
        if mode not in self.mode_buttons:
            return
        if self.loading or not self.flush_editor():
            self._indicate_mode()
            return
        if hasattr(self, "live_resize"):
            self.live_resize.abort()
        if self.view_mode == mode and mode != "work":
            self.leave_focus()
        elif mode == "work":
            self.leave_focus()
            self.editor_area.show()
            self.results.show()
            self.results.max_btn.setIcon(icon("up", DIM, 16))
        else:
            if self.prior_layout is None:
                self.prior_layout = self._capture_layout()
                if self.results.isVisible() and self.editor_area.isVisible():
                    self.wave_height = self.results.height()
                if self.assistant_slot.isVisible():
                    self.ai_width = self.assistant_slot.width()
                self.hide_side()
                self.assistant_slot.hide()
                self.hidden_for_ai = False
                self.assistant_btn.setStyleSheet("")
            self.view_mode = mode
            if mode == "code":
                self.editor_area.show()
                self.results.hide()
                self.say(tr("专注代码    ·    F11 返回原布局"))
            else:
                self.results.show()
                self.editor_area.hide()
                self.results.tabs.setCurrentIndex(0)
                self.results.max_btn.setIcon(icon("down", DIM, 16))
                self.results.wave.canvas.setFocus()
                self.say(tr("专注波形    ·    Shift+F11 返回原布局"))
            self._focus_message = self.state_text.text()
        self._indicate_mode()
        if self.editor_area.isVisible() and self.current():
            self.current().setFocus()
            self.web_focus(self.current())
