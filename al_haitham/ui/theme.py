"""Light and dark themes built on Qt's Fusion style, accented with the logo green."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

from . import icons

ACCENT = "#13DFA8"

THEMES = {
    "dark": {
        "window": "#1d2126", "base": "#15181c", "alt": "#20252b", "panel": "#23282f",
        "text": "#e3e7ed", "muted": "#8b94a1", "border": "#323943", "button": "#2a3038",
        "hover": "#323a44", "pressed": "#3a434e", "accent": ACCENT, "accent_text": "#06231a",
        "accent_soft": "#13dfa833", "canvas": "#2b3038", "icon": "#d3d9e2", "icon_disabled": "#5d6672",
        "selection": "#13dfa855", "tooltip": "#0f1215",
    },
    "light": {
        "window": "#f1f3f6", "base": "#ffffff", "alt": "#f7f8fa", "panel": "#ffffff",
        "text": "#1b2129", "muted": "#66707d", "border": "#d6dbe2", "button": "#ffffff",
        "hover": "#e7ebf0", "pressed": "#dbe1e8", "accent": "#0fbf8f", "accent_text": "#ffffff",
        "accent_soft": "#13dfa833", "canvas": "#dfe3e8", "icon": "#36404c", "icon_disabled": "#a8b0ba",
        "selection": "#13dfa866", "tooltip": "#ffffff",
    },
}

current = "dark"


def colors() -> dict:
    return THEMES[current]


def apply(app: QApplication, name: str = "dark") -> None:
    global current
    current = name if name in THEMES else "dark"
    c = THEMES[current]
    app.setStyle(QStyleFactory.create("Fusion"))
    pal = QPalette()
    role = QPalette.ColorRole
    pal.setColor(role.Window, QColor(c["window"]))
    pal.setColor(role.WindowText, QColor(c["text"]))
    pal.setColor(role.Base, QColor(c["base"]))
    pal.setColor(role.AlternateBase, QColor(c["alt"]))
    pal.setColor(role.ToolTipBase, QColor(c["tooltip"]))
    pal.setColor(role.ToolTipText, QColor(c["text"]))
    pal.setColor(role.PlaceholderText, QColor(c["muted"]))
    pal.setColor(role.Text, QColor(c["text"]))
    pal.setColor(role.Button, QColor(c["button"]))
    pal.setColor(role.ButtonText, QColor(c["text"]))
    pal.setColor(role.BrightText, QColor("#ff5c5c"))
    pal.setColor(role.Highlight, QColor(c["accent"]))
    pal.setColor(role.HighlightedText, QColor(c["accent_text"]))
    pal.setColor(role.Link, QColor(c["accent"]))
    pal.setColor(role.Mid, QColor(c["border"]))
    pal.setColor(role.Dark, QColor(c["border"]))
    pal.setColor(role.Light, QColor(c["hover"]))
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, r, QColor(c["muted"]))
    app.setPalette(pal)
    icons.set_icon_colors(QColor(c["icon"]), QColor(c["icon_disabled"]))
    app.setStyleSheet(stylesheet(c))


def stylesheet(c: dict) -> str:
    return f"""
* {{ font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; font-size: 9.5pt; }}
QMainWindow, QDialog {{ background: {c['window']}; }}
QToolTip {{ background: {c['tooltip']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px 6px; border-radius: 4px; }}
QMenuBar {{ background: {c['window']}; border: none; padding: 2px 4px; }}
QMenuBar::item {{ padding: 4px 10px; border-radius: 4px; background: transparent; }}
QMenuBar::item:selected {{ background: {c['hover']}; }}
QMenu {{ background: {c['panel']}; border: 1px solid {c['border']}; padding: 4px; border-radius: 6px; }}
QMenu::item {{ padding: 5px 26px 5px 10px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c['accent_soft']}; color: {c['text']}; }}
QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 6px; }}
QMenu::icon {{ padding-left: 6px; }}
QToolBar {{ background: {c['window']}; border: none; spacing: 2px; padding: 3px 6px; }}
QToolBar::separator {{ background: {c['border']}; width: 1px; margin: 4px 5px; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px; color: {c['text']}; }}
QToolButton:hover {{ background: {c['hover']}; }}
QToolButton:pressed {{ background: {c['pressed']}; }}
QToolButton:checked {{ background: {c['accent_soft']}; border: 1px solid {c['accent']}; }}
QToolButton[popupMode="1"] {{ padding-right: 14px; }}
QToolButton::menu-button {{ border: none; width: 12px; }}
QPushButton {{ background: {c['button']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 6px 14px; }}
QPushButton:hover {{ background: {c['hover']}; }}
QPushButton:pressed {{ background: {c['pressed']}; }}
QPushButton:default, QPushButton[accent="true"] {{ background: {c['accent']}; color: {c['accent_text']}; border: 1px solid {c['accent']}; font-weight: 600; }}
QPushButton:disabled {{ color: {c['muted']}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QDateEdit {{
    background: {c['base']}; border: 1px solid {c['border']}; border-radius: 5px; padding: 3px 6px;
    selection-background-color: {c['selection']}; selection-color: {c['text']}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {{ border: 1px solid {c['accent']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{ background: {c['panel']}; border: 1px solid {c['border']}; selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; }}
QTabWidget::pane {{ border: none; }}
QTabBar {{ background: {c['window']}; }}
QTabBar::tab {{ background: transparent; padding: 6px 12px; margin: 2px 1px 0 1px; border-top-left-radius: 6px; border-top-right-radius: 6px; color: {c['muted']}; }}
QTabBar::tab:selected {{ background: {c['panel']}; color: {c['text']}; border-bottom: 2px solid {c['accent']}; }}
QTabBar::tab:hover:!selected {{ background: {c['hover']}; color: {c['text']}; }}
QTabBar#docTabs::tab {{ min-width: 90px; max-width: 240px; }}
QTabBar::close-button {{ subcontrol-position: right; }}
QStatusBar {{ background: {c['window']}; border-top: 1px solid {c['border']}; }}
QStatusBar::item {{ border: none; }}
QSplitter::handle {{ background: {c['border']}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c['border']}; min-height: 30px; border-radius: 5px; margin: 2px; }}
QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {c['border']}; min-width: 30px; border-radius: 5px; margin: 2px; }}
QScrollBar::handle:horizontal:hover {{ background: {c['muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QListView, QTreeView, QTableView, QListWidget, QTreeWidget {{ background: {c['panel']}; border: none; outline: none;
    selection-background-color: {c['accent_soft']}; selection-color: {c['text']}; }}
QTreeView::item, QListView::item {{ padding: 3px 2px; border-radius: 4px; }}
QTreeView::item:hover, QListView::item:hover {{ background: {c['hover']}; }}
QTreeView::item:selected, QListView::item:selected {{ background: {c['accent_soft']}; color: {c['text']}; }}
QHeaderView::section {{ background: {c['alt']}; color: {c['muted']}; border: none; border-right: 1px solid {c['border']}; border-bottom: 1px solid {c['border']}; padding: 3px 6px; }}
QTableView {{ gridline-color: {c['border']}; }}
QTableView QTableCornerButton::section {{ background: {c['alt']}; border: none; }}
QGroupBox {{ border: 1px solid {c['border']}; border-radius: 6px; margin-top: 12px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c['muted']}; }}
QProgressBar {{ background: {c['base']}; border: 1px solid {c['border']}; border-radius: 5px; text-align: center; height: 14px; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}
QSlider::groove:horizontal {{ height: 4px; background: {c['border']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {c['accent']}; width: 12px; height: 12px; margin: -5px 0; border-radius: 6px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 15px; height: 15px; }}
QDockWidget {{ titlebar-close-icon: none; }}
QDockWidget::title {{ background: {c['window']}; padding: 6px 8px; text-align: left; }}
#sidePanel, #panel {{ background: {c['panel']}; }}
#startPage {{ background: {c['window']}; }}
#heroTitle {{ font-size: 24pt; font-weight: 600; }}
#heroSub {{ color: {c['muted']}; font-size: 10.5pt; }}
#sectionTitle {{ color: {c['muted']}; font-size: 9pt; font-weight: 600; letter-spacing: 1px; }}
QPushButton#tile {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 10px; padding: 14px; text-align: left; font-size: 10pt; }}
QPushButton#tile:hover {{ border: 1px solid {c['accent']}; background: {c['hover']}; }}
QPushButton#recent {{ background: transparent; border: none; text-align: left; padding: 6px 8px; border-radius: 6px; }}
QPushButton#recent:hover {{ background: {c['hover']}; }}
QFrame#findBar {{ background: {c['panel']}; border-bottom: 1px solid {c['border']}; }}
QFrame#formulaBar {{ background: {c['panel']}; border-bottom: 1px solid {c['border']}; }}
QTabWidget#ribbon::pane {{ background: {c['panel']}; border: none; border-bottom: 1px solid {c['border']}; }}
QTabWidget#ribbon > QTabBar::tab {{ padding: 5px 14px; margin-top: 2px; }}
QFrame#ribbonGroup {{ background: transparent; border: none; border-right: 1px solid {c['border']}; }}
QLabel#ribbonCaption {{ color: {c['muted']}; font-size: 8pt; padding: 0; }}
QToolButton#ribbonBig {{ padding: 3px 4px; font-size: 8.5pt; }}
QToolButton#ribbonSmall {{ padding: 1px 4px; }}
QLabel#pageLabel {{ color: {c['muted']}; padding: 0 4px; }}
QLabel#muted {{ color: {c['muted']}; }}
#topBar {{ background: {c['window']}; }}
QToolButton#fileButton {{ background: {c['accent']}; color: {c['accent_text']}; font-weight: 600; padding: 4px 16px; border-radius: 6px; margin-bottom: 2px; }}
QToolButton#fileButton:hover {{ border: 1px solid {c['text']}; }}
QToolButton#fileButton::menu-indicator {{ image: none; width: 0; }}
QToolButton#tabClose {{ padding: 1px; border-radius: 4px; }}
QToolButton#tabClose:hover {{ background: {c['pressed']}; }}
QLabel#badge {{ background: {c['accent_soft']}; border: 1px solid {c['accent']}; border-radius: 9px; padding: 1px 8px; }}
"""
