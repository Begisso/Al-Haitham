"""A compact Office-style ribbon: tabs of grouped tool buttons."""
from __future__ import annotations

from PySide6.QtCore import QObject, QSize, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QSizePolicy, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from . import icons

RIBBON_H = 118


def make_action(parent: QObject, text: str, icon_name: str | None = None, slot=None, shortcut=None,
                checkable: bool = False, tip: str | None = None, data=None) -> QAction:
    a = QAction(text, parent)
    if icon_name:
        a.setIcon(icons.icon(icon_name))
        a.setProperty("iconName", icon_name)
    if shortcut:
        if isinstance(shortcut, (list, tuple)):
            a.setShortcuts([QKeySequence(s) for s in shortcut])
        else:
            a.setShortcut(QKeySequence(shortcut))
        a.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    a.setCheckable(checkable)
    tt = tip or text.replace("&", "").replace("…", "")
    if a.shortcut().toString():
        tt += f"  ({a.shortcut().toString(QKeySequence.SequenceFormat.NativeText)})"
    a.setToolTip(tt)
    if data is not None:
        a.setData(data)
    if slot is not None:
        a.triggered.connect(slot)
    return a


def refresh_icons(root: QObject) -> None:
    """Re-tint every action/button icon after a theme change."""
    for a in root.findChildren(QAction):
        name = a.property("iconName")
        if name:
            a.setIcon(icons.icon(name))
    for b in root.findChildren(QToolButton):
        name = b.property("iconName")
        if name:
            b.setIcon(icons.icon(name))


class RibbonGroup(QFrame):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("ribbonGroup")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 2, 6, 1)
        outer.setSpacing(0)
        self.row = QHBoxLayout()
        self.row.setSpacing(1)
        self.row.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self.row, 1)
        cap = QLabel(title)
        cap.setObjectName("ribbonCaption")
        cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(cap)
        self._grid: QGridLayout | None = None
        self._grid_n = 0

    def big(self, action: QAction, menu: QMenu | None = None, split: bool = True) -> QToolButton:
        b = QToolButton()
        b.setDefaultAction(action)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        b.setIconSize(QSize(24, 24))
        b.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        b.setMinimumWidth(54)
        b.setObjectName("ribbonBig")
        if menu is not None:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup if split
                           else QToolButton.ToolButtonPopupMode.InstantPopup)
        self._grid = None
        self.row.addWidget(b)
        return b

    def small(self, action: QAction, text: bool = True, menu: QMenu | None = None) -> QToolButton:
        b = QToolButton()
        b.setDefaultAction(action)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text else
                             Qt.ToolButtonStyle.ToolButtonIconOnly)
        b.setIconSize(QSize(16, 16))
        b.setAutoRaise(True)
        b.setObjectName("ribbonSmall")
        if menu is not None:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._add_small(b)
        return b

    def widget(self, w: QWidget, small: bool = True) -> QWidget:
        if small:
            self._add_small(w)
        else:
            self._grid = None
            self.row.addWidget(w)
        return w

    def _add_small(self, w: QWidget) -> None:
        if self._grid is None or self._grid_n >= 3:
            self._grid = QGridLayout()
            self._grid.setSpacing(1)
            self._grid.setContentsMargins(2, 0, 2, 0)
            self.row.addLayout(self._grid)
            self._grid_n = 0
        self._grid.addWidget(w, self._grid_n, 0, Qt.AlignmentFlag.AlignLeft)
        self._grid_n += 1

    def column(self) -> None:
        """Start a new column of small buttons."""
        self._grid = None


class RibbonPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(4, 3, 4, 2)
        self.lay.setSpacing(2)
        self.lay.addStretch(1)

    def group(self, title: str) -> RibbonGroup:
        g = RibbonGroup(title)
        self.lay.insertWidget(self.lay.count() - 1, g)
        return g


class Ribbon(QTabWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ribbon")
        self.setDocumentMode(True)
        self.setFixedHeight(RIBBON_H)
        self.tabBar().setObjectName("ribbonTabs")
        self.tabBarDoubleClicked.connect(self.toggle_collapsed)
        self._collapsed = False

    def page(self, title: str) -> RibbonPage:
        p = RibbonPage()
        self.addTab(p, title)
        return p

    def toggle_collapsed(self, *_):
        self._collapsed = not self._collapsed
        self.setFixedHeight(self.tabBar().sizeHint().height() + 2 if self._collapsed else RIBBON_H)
