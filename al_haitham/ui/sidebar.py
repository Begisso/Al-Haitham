"""Document sidebar: thumbnails, outline, annotations, search results, form fields and attachments."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QListWidgetItem, QMenu, QStyle, QStyledItemDelegate, QTabWidget, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..core.render_service import RenderService, RenderSource
from . import icons, theme

THUMB_W = 118
ROLE_PAGE = Qt.ItemDataRole.UserRole + 1


class _ThumbDelegate(QStyledItemDelegate):
    def __init__(self, panel: "ThumbnailPanel"):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, option, index):
        p = index.data(ROLE_PAGE)
        src = self.panel.src
        if src is None or p is None or p >= len(src.sizes):
            return QSize(THUMB_W + 24, 160)
        w, h = src.sizes[p]
        th = int(THUMB_W * h / max(w, 1))
        return QSize(THUMB_W + 24, th + 30)

    def paint(self, painter: QPainter, option, index):
        c = theme.colors()
        p = index.data(ROLE_PAGE)
        src = self.panel.src
        if src is None or p is None or p >= len(src.sizes):
            return
        r = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        w, h = src.sizes[p]
        th = THUMB_W * h / max(w, 1)
        x = r.x() + (r.width() - THUMB_W) / 2
        y = r.y() + 6
        target = QRectF(x, y, THUMB_W, th)
        if selected:
            painter.fillRect(target.adjusted(-5, -5, 5, 5), QColor(c["accent_soft"]))
        painter.fillRect(target.adjusted(1, 2, 2, 3), QColor(0, 0, 0, 50))
        painter.fillRect(target, QColor("white"))
        dpr = self.panel.devicePixelRatioF()
        scale = THUMB_W / max(w, 1) * dpr
        svc = self.panel.service
        key = svc.make_key(src, p, round(scale, 3), 0, None)
        img = svc.cache.get(key)
        if img is None:
            fb, _ = svc.cache.best(src.page_id(p), 0, scale)
            if fb is not None:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(target, fb)
            self.panel.want(p, scale)
        else:
            painter.drawImage(target, img)
        if selected:
            painter.setPen(QPen(QColor(c["accent"]), 2))
            painter.drawRect(target.adjusted(-1, -1, 1, 1))
        painter.setPen(QColor(c["text"] if selected else c["muted"]))
        painter.drawText(QRectF(r.x(), y + th + 3, r.width(), 18), Qt.AlignmentFlag.AlignCenter, str(p + 1))


class ThumbnailPanel(QListWidget):
    pageActivated = Signal(int)
    reordered = Signal(list)
    pageAction = Signal(str, list)

    def __init__(self, service: RenderService, parent=None):
        super().__init__(parent)
        self.service = service
        self.src: RenderSource | None = None
        self.editable = False
        self.setItemDelegate(_ThumbDelegate(self))
        self.setUniformItemSizes(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(24)
        self.setSpacing(2)
        self.itemClicked.connect(lambda it: self.pageActivated.emit(it.data(ROLE_PAGE)))
        self.model().rowsMoved.connect(self._moved)
        service.imageReady.connect(self._on_image)
        self._wanted: set = set()
        self._flush = QTimer(self)
        self._flush.setSingleShot(True)
        self._flush.setInterval(30)
        self._flush.timeout.connect(self._request)
        self._repaint = QTimer(self)
        self._repaint.setSingleShot(True)
        self._repaint.setInterval(40)
        self._repaint.timeout.connect(self.viewport().update)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def set_source(self, src: RenderSource | None, editable: bool) -> None:
        self.src = src
        self.editable = editable
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove if editable
                             else QAbstractItemView.DragDropMode.NoDragDrop)
        self.rebuild()

    def rebuild(self) -> None:
        cur = self.currentRow()
        self.blockSignals(True)
        self.clear()
        if self.src:
            for i in range(self.src.page_count):
                it = QListWidgetItem()
                it.setData(ROLE_PAGE, i)
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsDragEnabled)
                self.addItem(it)
        self.blockSignals(False)
        if 0 <= cur < self.count():
            self.setCurrentRow(cur)

    def set_current(self, page: int) -> None:
        if 0 <= page < self.count() and self.currentRow() != page:
            self.blockSignals(True)
            self.setCurrentRow(page)
            self.blockSignals(False)
            self.scrollToItem(self.item(page), QAbstractItemView.ScrollHint.EnsureVisible)

    def want(self, page: int, scale: float) -> None:
        self._wanted.add((page, scale))
        if not self._flush.isActive():
            self._flush.start()

    def _request(self) -> None:
        if not self.src:
            return
        keys = set()
        for page, scale in self._wanted:
            keys.add(self.service.request(self.src, page, scale, 0, None, 20.0 + page * 1e-4, owner="thumb"))
        self._wanted.clear()
        self.service.retain(self.src.id, "thumb", lambda k: k in keys)

    def _on_image(self, key) -> None:
        if self.src and key[0] == self.src.id and self.isVisible() and not self._repaint.isActive():
            self._repaint.start()

    def _moved(self, *_):
        order = [self.item(i).data(ROLE_PAGE) for i in range(self.count())]
        if order != sorted(order):
            QTimer.singleShot(0, lambda: self.reordered.emit(order))

    def selected_pages(self) -> list[int]:
        return sorted(it.data(ROLE_PAGE) for it in self.selectedItems())

    def _menu(self, pos):
        pages = self.selected_pages()
        if not pages:
            it = self.itemAt(pos)
            if it is None:
                return
            pages = [it.data(ROLE_PAGE)]
        m = QMenu(self)
        if self.editable:
            for key, label, ic in (("rotl", "Rotate left", "rotccw"), ("rotr", "Rotate right", "rotcw"),
                                   (None, None, None), ("delete", "Delete pages", "trash"),
                                   ("duplicate", "Duplicate", "duplicate"), ("blank", "Insert blank page after", "pageadd"),
                                   ("insertfile", "Insert pages from file…", "open"), (None, None, None),
                                   ("extract", "Extract to new PDF…", "extract")):
                if key is None:
                    m.addSeparator()
                    continue
                a = m.addAction(icons.icon(ic), label)
                a.triggered.connect(lambda _=False, k=key: self.pageAction.emit(k, pages))
        a = m.addAction(icons.icon("image"), "Export as image…")
        a.triggered.connect(lambda: self.pageAction.emit("image", pages))
        m.exec(self.viewport().mapToGlobal(pos))


class OutlinePanel(QTreeWidget):
    pageActivated = Signal(int)
    tocEdited = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.itemClicked.connect(lambda it: self.pageActivated.emit(it.data(0, ROLE_PAGE)))
        self.editable = False
        self.current_page_fn = None
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def set_toc(self, toc, editable=False) -> None:
        self.editable = editable
        self.clear()
        stack: list = []
        for level, title, page in toc:
            it = QTreeWidgetItem([title])
            it.setData(0, ROLE_PAGE, max(0, page - 1))
            it.setData(0, ROLE_PAGE + 1, level)
            it.setToolTip(0, f"{title}  (page {page})")
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1].addChild(it)
            else:
                self.addTopLevelItem(it)
            stack.append((level, it))
        if self.topLevelItemCount() <= 12:
            self.expandAll()

    def toc(self) -> list:
        out = []

        def walk(item, level):
            out.append([level, item.text(0), item.data(0, ROLE_PAGE) + 1])
            for i in range(item.childCount()):
                walk(item.child(i), level + 1)
        for i in range(self.topLevelItemCount()):
            walk(self.topLevelItem(i), 1)
        return out

    def _menu(self, pos):
        if not self.editable:
            return
        m = QMenu(self)
        it = self.itemAt(pos)
        add = m.addAction(icons.icon("bookmark"), "Add bookmark for current page")
        add.triggered.connect(self._add)
        if it is not None:
            m.addAction(icons.icon("edittext"), "Rename", lambda: self._rename(it))
            m.addAction(icons.icon("trash"), "Delete", lambda: self._delete(it))
        m.exec(self.viewport().mapToGlobal(pos))

    def _add(self):
        page = self.current_page_fn() if self.current_page_fn else 0
        title, ok = QInputDialog.getText(self, "Add bookmark", "Title", text=f"Page {page + 1}")
        if ok and title:
            toc = self.toc()
            toc.append([1, title, page + 1])
            toc.sort(key=lambda t: t[2]) if all(t[0] == 1 for t in toc) else None
            self.tocEdited.emit(toc)

    def _rename(self, it):
        title, ok = QInputDialog.getText(self, "Rename bookmark", "Title", text=it.text(0))
        if ok and title:
            it.setText(0, title)
            self.tocEdited.emit(self.toc())

    def _delete(self, it):
        parent = it.parent()
        (parent.removeChild(it) if parent else self.takeTopLevelItem(self.indexOfTopLevelItem(it)))
        self.tocEdited.emit(self.toc())


class ListPanel(QWidget):
    """A list with a small caption (used for annotations and search results)."""
    activated = Signal(object)
    deleteRequested = Signal(object)

    def __init__(self, caption: str, deletable=False, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.setContentsMargins(8, 6, 6, 2)
        self.caption = QLabel(caption)
        self.caption.setObjectName("sectionTitle")
        head.addWidget(self.caption)
        head.addStretch(1)
        self.del_btn = QToolButton()
        self.del_btn.setIcon(icons.icon("trash"))
        self.del_btn.setToolTip("Delete selected")
        self.del_btn.setVisible(deletable)
        self.del_btn.clicked.connect(self._delete)
        head.addWidget(self.del_btn)
        lay.addLayout(head)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemClicked.connect(lambda it: self.activated.emit(it.data(ROLE_PAGE)))
        lay.addWidget(self.list)

    def set_items(self, items: list[tuple[str, object]], caption: str | None = None):
        self.list.clear()
        for text, data in items:
            it = QListWidgetItem(text)
            it.setData(ROLE_PAGE, data)
            self.list.addItem(it)
        if caption is not None:
            self.caption.setText(caption)

    def add_items(self, items):
        for text, data in items:
            it = QListWidgetItem(text)
            it.setData(ROLE_PAGE, data)
            self.list.addItem(it)

    def _delete(self):
        it = self.list.currentItem()
        if it is not None:
            self.deleteRequested.emit(it.data(ROLE_PAGE))


class FormPanel(QTreeWidget):
    fieldActivated = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(2)
        self.setHeaderLabels(["Field", "Value"])
        self.itemDoubleClicked.connect(lambda it, _c: self.fieldActivated.emit(it.data(0, ROLE_PAGE)))

    def set_fields(self, fields: list[dict]):
        self.clear()
        for f in fields:
            it = QTreeWidgetItem([f["name"], str(f["value"])])
            it.setData(0, ROLE_PAGE, f)
            it.setToolTip(0, f"{f['type']} on page {f['page'] + 1} - double-click to edit")
            self.addTopLevelItem(it)
        self.resizeColumnToContents(0)


class AttachmentPanel(QWidget):
    """Files embedded in the PDF: add, open, save and delete."""
    addRequested = Signal()
    openRequested = Signal(object)
    saveRequested = Signal(object)
    deleteRequested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.setContentsMargins(8, 6, 6, 2)
        self.caption = QLabel("ATTACHMENTS")
        self.caption.setObjectName("sectionTitle")
        head.addWidget(self.caption)
        head.addStretch(1)
        self.buttons = []
        for name, tip, sig in (("plus", "Attach a file", None), ("open", "Open", self.openRequested),
                               ("save", "Save as…", self.saveRequested), ("trash", "Delete", self.deleteRequested)):
            b = QToolButton()
            b.setIcon(icons.icon(name))
            b.setProperty("iconName", name)
            b.setToolTip(tip)
            if sig is None:
                b.clicked.connect(self.addRequested.emit)
            else:
                b.clicked.connect(lambda _=False, s=sig: self._emit(s))
            head.addWidget(b)
            self.buttons.append(b)
        lay.addLayout(head)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemDoubleClicked.connect(lambda it: self.openRequested.emit(it.data(ROLE_PAGE)))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.list)
        self.empty = QLabel("No files are attached.\nUse + to attach one.")
        self.empty.setObjectName("muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.empty)

    def set_editable(self, editable: bool) -> None:
        self.buttons[0].setEnabled(editable)
        self.buttons[3].setEnabled(editable)

    def _emit(self, sig):
        it = self.list.currentItem()
        if it is not None:
            sig.emit(it.data(ROLE_PAGE))

    def _menu(self, pos):
        it = self.list.itemAt(pos)
        m = QMenu(self)
        if it is not None:
            data = it.data(ROLE_PAGE)
            m.addAction(icons.icon("open"), "Open", lambda: self.openRequested.emit(data))
            m.addAction(icons.icon("save"), "Save as…", lambda: self.saveRequested.emit(data))
            if self.buttons[3].isEnabled():
                m.addAction(icons.icon("trash"), "Delete", lambda: self.deleteRequested.emit(data))
            m.addSeparator()
        if self.buttons[0].isEnabled():
            m.addAction(icons.icon("plus"), "Attach a file…", self.addRequested.emit)
        if not m.isEmpty():
            m.exec(self.list.viewport().mapToGlobal(pos))

    def set_items(self, items: list[tuple[str, str, object]]) -> None:
        """items: (title, tooltip, data)"""
        self.list.clear()
        for text, tip, data in items:
            it = QListWidgetItem(icons.icon("attach"), text)
            it.setToolTip(tip)
            it.setData(ROLE_PAGE, data)
            self.list.addItem(it)
        self.caption.setText(f"ATTACHMENTS ({len(items)})")
        self.empty.setVisible(not items)
        self.list.setVisible(bool(items))


class Sidebar(QTabWidget):
    def __init__(self, service: RenderService, parent=None):
        super().__init__(parent)
        self.setObjectName("sidePanel")
        self.setTabPosition(QTabWidget.TabPosition.West)
        self.setDocumentMode(True)
        self.setIconSize(QSize(18, 18))
        self.thumbs = ThumbnailPanel(service)
        self.outline = OutlinePanel()
        self.annots = ListPanel("ANNOTATIONS", deletable=True)
        self.results = ListPanel("SEARCH RESULTS")
        self.forms = FormPanel()
        self.attachments = AttachmentPanel()
        self.addTab(self.thumbs, icons.icon("thumbs"), "")
        self.setTabToolTip(0, "Pages")
        self.addTab(self.outline, icons.icon("bookmark"), "")
        self.setTabToolTip(1, "Bookmarks")
        self.addTab(self.annots, icons.icon("comment"), "")
        self.setTabToolTip(2, "Annotations")
        self.addTab(self.results, icons.icon("search"), "")
        self.setTabToolTip(3, "Search results")
        self.addTab(self.forms, icons.icon("form"), "")
        self.setTabToolTip(4, "Form fields")
        self.addTab(self.attachments, icons.icon("attach"), "")
        self.setTabToolTip(5, "Attachments")
        self.setMinimumWidth(170)
