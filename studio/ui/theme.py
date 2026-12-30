"""Shared native controls and vector marks, with no external fonts or web assets."""

from functools import lru_cache

from PyQt5.QtCore import QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
)

from .. import ROOT

BG = "#10151e"
BASE = "#131a24"
PANEL = "#161e29"
RAIL = "#101620"
LINE = "#283341"
TEXT = "#d5deeb"
DIM = "#8797ac"
MUTED = "#a9b6c8"
MINT = "#49d9b1"
CYAN = "#6acbf4"
BLUE = "#80afff"
VIOLET = "#b7a2ff"
GOLD = "#efbe75"
RED = "#ff858e"
GREEN = "#9dd58d"
MONO = "Cascadia Mono"
UI = "Microsoft YaHei UI"

SHAPES = {
    "files": "M14 3H6a2 2 0 0 0-2 2v12m5-10v14h11V11l-4-4z M16 7v5h4",
    "file": "M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h4",
    "folder": "M3 6a1 1 0 0 1 1-1h6l2 2h8a1 1 0 0 1 1 1v11H3z M3 10h18",
    "open": "M3 18V5h7l2 2h8v3 M3 19l3-8h16l-3 8z",
    "add": "M5 12h14 M12 5v14",
    "new": "M13 3H5v18h9 M13 3v5h6l-6-5 M18 12v8 M14 16h8",
    "save": "M5 3h12l4 4v14H3V3z M8 3v6h8V3 M7 21v-7h10v7",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
    "chip": "M5 5h14v14H5z M9 9h6v6H9z M9 2v3 M15 2v3 M9 19v3 M15 19v3 M2 9h3 M2 15h3 M19 9h3 M19 15h3",
    "tree": "M9 3h6v5H9z M12 8v4 M5 16v-4h14v4 M2 16h6v5H2z M16 16h6v5h-6z",
    "play": "M6 3.5v17l14-8.5z",
    "run": "M4 4v16l12-8z M19 5v14",
    "stop": "M6 6h12v12H6z",
    "wave": "M2 16h5V7h5v9h5V7h5",
    "pulse": "M2 12h5l3-8 4 16 3-8h5",
    "terminal": "M4 6l6 6-6 6 M12 18h8",
    "check": "M3.5 12l5.5 5.5L21 5.5",
    "ok": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M8 12l3 3 5-6",
    "bug": "M7 9h10v6a5 5 0 0 1-10 0z M9 9V7a3 3 0 0 1 6 0v2 M3 8l4 3 M21 8l-4 3 M3 14h4 M17 14h4 M4 20l4-3 M20 20l-4-3 M12 13v6",
    "error": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M9 9l6 6 M9 15l6-6",
    "warning": "M12 3L2 20h20z M12 9v4 M12 16h.01",
    "history": "M3 11a9 9 0 1 1 2 7 M3 5v6h6 M12 7v5l4 2",
    "refresh": "M20 10A8 8 0 0 0 5 7L3 10m0-6v6h6 M4 14a8 8 0 0 0 15 3l2-3m0 6v-6h-6",
    "copy": "M8 8h12v13H8z M4 16V3h12",
    "close": "M6 6l12 12 M6 18L18 6",
    "minus": "M5 12h14",
    "up": "M6 15l6-6 6 6",
    "down": "M6 9l6 6 6-6",
    "forward": "M9 6l6 6-6 6",
    "left": "M15 6l-6 6 6 6",
    "expand": "M4 9V4h5 M15 4h5v5 M20 15v5h-5 M9 20H4v-5",
    "collapse": "M9 4v5H4 M20 9h-5V4 M15 20v-5h5 M4 15h5v5",
    "zoom_in": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6 M7 10h6 M10 7v6",
    "zoom_out": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6 M7 10h6",
    "fit": "M3 5v14 M21 5v14 M6 12h12 M9 9l-3 3 3 3 M15 9l3 3-3 3",
    "previous": "M5 5v14 M19 6l-9 6 9 6",
    "next": "M19 5v14 M5 6l9 6-9 6",
    "compare": "M3 6h12l-3-3 M15 6l-3 3 M21 18H9l3 3 M9 18l3-3 M6 11v8 M18 5v8",
    "settings": "M10 3h4l.6 2.2 2.1.9L19 5l2 3-1.5 2v3.6l1.5 2-2 3.4-2.3-1.1-2.1.9L14 21h-4l-.6-2.2-2.1-.9L5 19l-2-3.4 1.5-2V10L3 8l2-3 2.3 1.1 2.1-.9z M15.5 12a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0",
    "spark": "M10 3c.8 6 2.5 8 8 9-5.5 1-7.2 3-8 9-.8-6-2.5-8-8-9 5.5-1 7.2-3 8-9z M19 2v6 M16 5h6 M19 16v4 M17 18h4",
    "help": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M9.5 9a2.5 2.5 0 0 1 5 .2c0 2-2.5 2.2-2.5 4 M12 17h.01",
    "ext": "M13 4h7v7 M20 4l-9 9 M10 5H4v15h15v-6",
    "trash": "M3 6h18 M6 6l1 15h10l1-15 M10 10v7 M14 10v7 M9 6V3h6v3",
    "send": "M3 3l18 9-18 9 3-9z M6 12h14",
    "list": "M8 6h12 M8 12h12 M8 18h12 M3 6h.5 M3 12h.5 M3 18h.5",
    "pins": "M5 4h14v16H5z M2 8h6 M2 12h6 M2 16h6 M16 8h6 M16 12h6 M16 16h6",
    "box": "M12 2L3 7v10l9 5 9-5V7z M3 7l9 5 9-5 M12 12v10",
    "code": "M7 7l-5 5 5 5 M17 7l5 5-5 5 M14 4l-4 16",
    "tabs": "M3 4h18v16H3z M3 15h18 M9 4v11",
    "layout": "M3 4h18v16H3z M15 4v16",
    "back": "M20 12H4l6-6 M4 12l6 6",
    "bolt": "M14 2L4 14h7l-1 8 10-12h-7z",
    "eye": "M2 12s3-7 10-7 10 7 10 7-3 7-10 7S2 12 2 12 M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    "v": "M3 4l6 16 6-16 M17 10v7h4v-7",
    "marker": "M5 20V4h13l-3 5 3 5H5",
    "cursor": "M5 4h5v16H5 M14 4h5 M14 20h5 M16 4v16",
    "batch": "M3 5h10 M3 10h7 M3 15h5 M13 10v11l9-5.5z",
}


def font(size=13, weight=QFont.Normal, mono=False):
    f = QFont(MONO if mono else UI)
    if mono and hasattr(f, "setFamilies"):
        f.setFamilies([MONO, "Consolas", UI])
    f.setPixelSize(size)
    f.setWeight(weight)
    f.setStyleStrategy(QFont.PreferAntialias)
    if mono:
        f.setFixedPitch(True)
    return f


@lru_cache(maxsize=300)
def icon(name, color=MUTED, size=20):
    if name == "logo":
        svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
        <rect width="32" height="32" rx="8" fill="#46dcb5"/>
        <path d="M4.5 8h4L15 24h2.8L24 8h3.5" stroke="#0c2630" fill="none" stroke-linejoin="round" stroke-width="3.2"/>
        <path d="M12.8 8l3.6 9L20 8" fill="#0c2630"/></svg>"""
    else:
        fill = color if name in ("play", "stop") else "none"
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{SHAPES[name]}" fill="{fill}" stroke="{color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg>'
    renderer = QSvgRenderer(svg.encode())
    img = QPixmap(size * 2, size * 2)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    renderer.render(painter)
    painter.end()
    img.setDevicePixelRatio(2)
    return QIcon(img)


@lru_cache(maxsize=64)
def file_icon(suffix):
    if suffix in (
        ".v",
        ".sv",
        ".vh",
        ".svh",
        ".xdc",
        ".tcl",
        ".sdc",
        ".vhd",
        ".vhdl",
        ".f",
        ".flist",
        ".filelist",
    ):
        name, color = {
            ".v": ("V", MINT),
            ".sv": ("SV", VIOLET),
            ".vh": ("H", MINT),
            ".svh": ("SH", VIOLET),
            ".vhd": ("VH", CYAN),
            ".vhdl": ("VH", CYAN),
            ".f": ("F", BLUE),
            ".flist": ("F", BLUE),
            ".filelist": ("F", BLUE),
            ".xdc": ("X", GOLD),
            ".tcl": ("T", CYAN),
            ".sdc": ("S", GOLD),
        }[suffix]
        pix = QPixmap(40, 40)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        fill = QColor(color)
        fill.setAlpha(30)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(1, 2, 38, 36), 7, 7)
        p.setPen(QColor(color))
        p.setFont(font(27 if len(name) == 1 else 22, QFont.Bold, True))
        p.drawText(pix.rect(), Qt.AlignCenter, name)
        p.end()
        pix.setDevicePixelRatio(2)
        return QIcon(pix)
    return icon("wave" if suffix == ".vcd" else "file", CYAN if suffix == ".vcd" else DIM)


def row(parent=None, margins=(0, 0, 0, 0), spacing=0):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def column(parent=None, margins=(0, 0, 0, 0), spacing=0):
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def frame(name="frame", height=None):
    w = QFrame()
    w.setObjectName(name)
    if height:
        w.setFixedHeight(height)
    return w


def label(text, color=TEXT, size=13, weight=QFont.Normal, mono=False):
    t = QLabel(text)
    t.setTextFormat(Qt.PlainText)
    t.setFont(font(size, weight, mono))
    t.setStyleSheet(f"color:{color};background:transparent;border:0;")
    return t


def separator(vertical=True):
    w = frame()
    w.setStyleSheet(f"background:{LINE};")
    if vertical:
        w.setFixedSize(1, 20)
    else:
        w.setFixedHeight(1)
    return w


def tool(name, tip, fn=None, color=MUTED, size=17, side=28, text="", role="tool"):
    w = QToolButton()
    w.setObjectName(role)
    w.setIcon(icon(name, color, size))
    w.setIconSize(QSize(size, size))
    w.setToolTip(tip)
    w.setAccessibleName(tip)
    w.setCursor(Qt.PointingHandCursor)
    w.setFocusPolicy(Qt.NoFocus)
    w.setFixedHeight(side)
    if text:
        w.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        w.setText(" " + text)
    else:
        w.setFixedWidth(side)
    if fn:
        w.clicked.connect(lambda _checked=False: fn())
    return w


def button(title, fn=None, role="", image=None):
    btn = QPushButton(title)
    btn.setObjectName(role)
    btn.setCursor(Qt.PointingHandCursor)
    if image:
        btn.setIcon(icon(image, "#0c2523" if role == "primary" else MUTED, 17))
    if fn:
        btn.clicked.connect(lambda checked=False: fn())
    btn.setAutoDefault(False)
    return btn


class Combo(QComboBox):
    def __init__(self, *args):
        super().__init__(*args)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setMaxVisibleItems(18)

    def wheelEvent(self, event):
        if self.hasFocus() and self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        hint = icon("down", DIM, 14)
        hint.paint(QPainter(self), self.width() - 21, self.height() // 2 - 7, 14, 14)


def initialize(app):
    global MONO
    if MONO not in QFontDatabase().families():
        MONO = "Consolas"
    app.setStyle("Fusion")
    app.setFont(font())
    app.setWindowIcon(icon("logo", size=128))
    pal = QPalette()
    for role, color in (
        (QPalette.Window, BASE),
        (QPalette.WindowText, TEXT),
        (QPalette.Base, BG),
        (QPalette.Text, TEXT),
        (QPalette.Light, LINE),
        (QPalette.Mid, LINE),
        (QPalette.Button, PANEL),
        (QPalette.ButtonText, TEXT),
        (QPalette.AlternateBase, PANEL),
        (QPalette.Highlight, "#254963"),
        (QPalette.HighlightedText, "#ffffff"),
        (QPalette.ToolTipBase, "#263343"),
        (QPalette.ToolTipText, TEXT),
        (QPalette.PlaceholderText, DIM),
        (QPalette.Link, MINT),
    ):
        pal.setColor(role, QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(STYLE.replace("@CHECK@", (ROOT / "assets/selected.svg").as_posix()))


STYLE = """
QWidget {color:#d5deeb; background:#131a24; outline:0; selection-color:white; selection-background-color:#28516a}
QFrame {border:0}
QLabel {background:transparent}
QFrame#top, QFrame#strip {background:#161e29;border-bottom:1px solid #283341}
QFrame#rail {background:#101620;border-right:1px solid #283341}
QFrame#side, QFrame#config {background:#141b25}
QFrame#crumb {background:#10151e;border-bottom:1px solid #212b39}
QFrame#status {background:#15202b;border-top:1px solid #293747}
QFrame#bar {background:#131a24;border-bottom:1px solid #25303e}
QFrame#card {background:#192432;border:1px solid #2b3a4b;border-radius:6px}
QToolButton {border:0;background:transparent;border-radius:4px;padding:2px}
QToolButton:hover, QPushButton#quiet:hover {background:#263344;color:white}
QToolButton:checked {background:#233a40;color:#5ee5bf}
QToolButton#railButton {border:0;border-left:3px solid transparent;border-radius:0}
QToolButton#railButton:checked {border-left:3px solid #49d9b1;background:#182831}
QToolButton#ghost {padding:3px 7px;color:#acbcd1}
QToolButton#ghost:hover {background:#253446;color:#ecf4ff}
QToolButton#assistant {color:#c8b5ff;padding:2px 7px}
QPushButton {background:#202c3b;border:1px solid #344357;padding:5px 12px;min-height:17px;border-radius:5px}
QPushButton:hover {background:#2b3c50;border-color:#466079;color:white}
QPushButton:pressed {background:#172432}
QPushButton:focus {border:1px solid #55b8ac}
QPushButton#quiet {background:transparent;border:0;padding:4px 8px}
QPushButton#primary {background:#49d9b1;color:#0a2422;border:1px solid #49d9b1;font-weight:600}
QPushButton#primary:hover {background:#79eacb;border-color:#79eacb}
QPushButton#primary:pressed {background:#42b99b}
QPushButton#purple {background:#ad9af9;color:#1c1831;border:1px solid #ad9af9;font-weight:600}
QPushButton#purple:hover {background:#c4b6ff}
QPushButton#danger {color:#ff9aa4;background:#372531;border-color:#65353b}
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QPushButton#primary:disabled, QPushButton#purple:disabled {background:#19232e;border-color:#26313f;color:#587083}
QCheckBox {spacing:7px;background:transparent}
QCheckBox::indicator {width:15px;height:15px}
QCheckBox::indicator:unchecked,QListView::indicator:unchecked {border:1px solid #486178;background:#101721;border-radius:3px;width:13px;height:13px}
QCheckBox::indicator:checked,QListView::indicator:checked {image:url("@CHECK@");border:1px solid #58d8b5;background:#4edbb7;border-radius:3px;width:13px;height:13px}
QLineEdit, QSpinBox, QComboBox {background:#101720;border:1px solid #303d4e;min-height:20px;padding:4px 8px;border-radius:4px}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus,QPlainTextEdit:focus {border-color:#469d95}
QComboBox {padding-right:23px}
QComboBox::drop-down {border:0;width:20px}
QComboBox::down-arrow {image:none}
QComboBox QAbstractItemView {background:#1c2735;border:1px solid #374355;selection-background-color:#254659;outline:0}
QPlainTextEdit, QTextEdit, QTextBrowser {background:#10151e;border:1px solid #2e3c4f;border-radius:4px;padding:5px}
QPlainTextEdit#editor, QPlainTextEdit#console {border:none;padding:0;border-radius:0}
QSplitter::handle {background:#2b3645}
QSplitter::handle:hover, QSplitter::handle:pressed {background:#4dbda6}
QTabWidget::pane {border:0;background:#10151e}
QTabBar {background:#151d28}
QTabBar::tab {background:#151d28;color:#99aabe;border-right:1px solid #263342;border-top:2px solid transparent;padding:0 12px;min-height:35px}
QTabBar::tab:selected {color:#e1ecfa;background:#10151e;border-top:2px solid #49d9b1}
QTabBar::tab:hover:!selected {background:#1d2938;color:#ccd9eb}
QTabBar#panels::tab {border:0;border-bottom:2px solid transparent;padding:0 9px;margin:0 3px;min-height:34px;background:transparent}
QTabBar#panels::tab:selected {color:#5ee0bf;border-bottom:2px solid #49d9b1}
QTabBar#panels::tab:hover:!selected {color:#d1e0f0}
QMenuBar, QMenuBar::item {background:transparent;color:#c4cfdf;padding:5px 8px;border-radius:4px}
QMenuBar::item:selected {background:#283648}
QMenu {background:#1b2634;border:1px solid #364457;padding:5px;border-radius:4px}
QMenu::item {padding:7px 24px 7px 26px;border-radius:3px}
QMenu::separator {height:1px;margin:5px 8px;background:#303e4f}
QMenu::item:selected {background:#254356;color:white}
QMenu::item:disabled {color:#526579}
QTreeWidget, QListWidget, QTreeView, QListView, QTableWidget, QTableView {border:0;background:#141b25;alternate-background-color:#151e29;gridline-color:#24303e;outline:0}
QTreeView::item, QListView::item {min-height:27px;padding:1px 2px;border:0}
QTreeView::item:hover, QListView::item:hover, QTableView::item:hover {background:#1e2b3a}
QTreeView::item:selected, QListView::item:selected, QTableView::item:selected {background:#20394a;color:#e6f4ff}
QTreeView::branch:selected {background:#20394a}
QTreeView::branch:open, QTreeView::branch:closed {border:0}
QHeaderView::section {background:#192330;color:#97a9bf;border:0;border-right:1px solid #263443;padding:5px 7px}
QTableCornerButton::section {background:#1c2939;border:0}
QScrollBar {background:transparent;border:0}
QScrollBar:vertical {width:10px;margin:0}
QScrollBar:horizontal {height:10px;margin:0}
QScrollBar::handle {background:#334356;border-radius:4px;min-height:22px;min-width:22px}
QScrollBar::handle:hover {background:#546c84}
QScrollBar::add-line,QScrollBar::sub-line {height:0;width:0;border:0;background:none}
QScrollBar::add-page,QScrollBar::sub-page {background:transparent}
QToolTip {background:#253246;color:#edf4ff;border:1px solid #435269;padding:5px}
QGroupBox {border:1px solid #2e3b4e;margin-top:12px;padding-top:12px;border-radius:5px}
QGroupBox::title {subcontrol-origin:margin;left:12px;padding:0 5px}
QDialogButtonBox QPushButton {min-width:68px}
"""
