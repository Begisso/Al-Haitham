"""Start page: open / create documents, quick tools and recent files."""
from __future__ import annotations

import os

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .. import APP_NAME, VERSION, paths, settings
from . import icons

KIND_ICON = {".pdf": "pdf", ".djvu": "djvu", ".djv": "djvu", ".docx": "word", ".odt": "word", ".md": "word",
             ".html": "word", ".htm": "word", ".txt": "word", ".xlsx": "excel", ".csv": "excel", ".tsv": "excel",
             ".vsdx": "visio"}

TILES = [
    ("open", "open", "Open…", "PDF, DjVu, Word, Excel, Visio, images, XPS, EPUB"),
    ("new_word", "word", "New document", "Write and format a Word document"),
    ("new_sheet", "excel", "New spreadsheet", "Formulas, formats, sorting, sheets"),
    ("new_diagram", "visio", "New diagram", "Flowcharts and drawings, saved as .vsdx"),
    ("merge", "merge", "Merge PDFs", "Combine several files into one PDF"),
    ("images", "image", "Images to PDF", "Turn scans and photos into a PDF"),
]


def _ago(path: str) -> str:
    try:
        import time
        d = time.time() - os.path.getmtime(path)
    except OSError:
        return "missing"
    if d < 3600:
        return f"{max(1, int(d // 60))} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    if d < 86400 * 30:
        return f"{int(d // 86400)} days ago"
    import datetime
    return datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()


class StartPage(QWidget):
    action = Signal(str)          # one of the TILES keys
    openRequested = Signal(str)   # a recent file

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("startPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("startPage")
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        scroll.setWidget(body)
        col = QVBoxLayout(body)
        col.setContentsMargins(48, 36, 48, 36)
        col.setSpacing(18)
        center = QHBoxLayout()
        center.addStretch(1)
        main = QVBoxLayout()
        main.setSpacing(18)
        center.addLayout(main, 12)
        center.addStretch(1)
        col.addLayout(center)
        col.addStretch(1)

        hero = QHBoxLayout()
        hero.setSpacing(18)
        logo = QLabel()
        pm = QPixmap(paths.asset("icon.png"))
        if not pm.isNull():
            dpr = self.devicePixelRatioF() or 1.0
            pm = pm.scaled(QSize(int(84 * dpr), int(84 * dpr)), Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            logo.setPixmap(pm)
        hero.addWidget(logo)
        txt = QVBoxLayout()
        txt.setSpacing(2)
        title = QLabel(APP_NAME)
        title.setObjectName("heroTitle")
        sub = QLabel("Read, annotate and edit PDF and DjVu; write documents, spreadsheets and diagrams; "
                     "convert to Word, Excel and Visio; translate with AI.")
        sub.setObjectName("heroSub")
        sub.setWordWrap(True)
        txt.addStretch(1)
        txt.addWidget(title)
        txt.addWidget(sub)
        txt.addStretch(1)
        hero.addLayout(txt, 1)
        ver = QLabel(f"v{VERSION}")
        ver.setObjectName("badge")
        hero.addWidget(ver, 0, Qt.AlignmentFlag.AlignTop)
        main.addLayout(hero)

        cap = QLabel("START")
        cap.setObjectName("sectionTitle")
        main.addWidget(cap)
        grid = QGridLayout()
        grid.setSpacing(12)
        for i, (key, ic, label, desc) in enumerate(TILES):
            b = QPushButton(f"{label}\n{desc}")
            b.setObjectName("tile")
            b.setIcon(icons.icon(ic))
            b.setProperty("iconName", ic)
            b.setIconSize(QSize(30, 30))
            b.setMinimumHeight(74)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.action.emit(k))
            grid.addWidget(b, i // 3, i % 3)
        main.addLayout(grid)

        head = QHBoxLayout()
        cap2 = QLabel("RECENT")
        cap2.setObjectName("sectionTitle")
        head.addWidget(cap2)
        head.addStretch(1)
        self.clear_btn = QPushButton("Clear list")
        self.clear_btn.setObjectName("recent")
        self.clear_btn.clicked.connect(self._clear)
        head.addWidget(self.clear_btn)
        main.addLayout(head)
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(1)
        main.addLayout(self.recent_box)
        hint = QLabel("Tip: drop files anywhere in the window to open them. Ctrl+O opens, Ctrl+Tab switches documents.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        main.addSpacing(8)
        main.addWidget(hint)
        self.refresh()

    def refresh(self):
        while self.recent_box.count():
            it = self.recent_box.takeAt(0)
            if it.widget():
                it.widget().hide()   # deleteLater runs later; never leave it painted meanwhile
                it.widget().deleteLater()
        files = settings.recent_files()[:12]
        self.clear_btn.setVisible(bool(files))
        if not files:
            lbl = QLabel("No recent files yet.")
            lbl.setObjectName("muted")
            self.recent_box.addWidget(lbl)
            return
        for path in files:
            ext = os.path.splitext(path)[1].lower()
            ic = KIND_ICON.get(ext, "image" if ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp") else "page")
            exists = os.path.exists(path)
            b = QPushButton(f"{os.path.basename(path)}     —  {os.path.dirname(path)}   ·   {_ago(path)}")
            b.setObjectName("recent")
            b.setIcon(icons.icon(ic))
            b.setProperty("iconName", ic)
            b.setIconSize(QSize(18, 18))
            b.setToolTip(path if exists else f"{path}\n(not found)")
            b.setEnabled(exists)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, p=path: self.openRequested.emit(p))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda pos, p=path, w=b: self._menu(p, w.mapToGlobal(pos)))
            self.recent_box.addWidget(b)

    def _menu(self, path, gpos):
        m = QMenu(self)
        m.addAction(icons.icon("open"), "Open", lambda: self.openRequested.emit(path))
        m.addAction(icons.icon("copy"), "Copy path", lambda: QGuiApplication.clipboard().setText(path))
        m.addAction(icons.icon("trash"), "Remove from list", lambda: (settings.remove_recent(path), self.refresh()))
        m.exec(gpos)

    def _clear(self):
        settings.set_json("recent", [])
        self.refresh()
