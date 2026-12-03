"""Main window: document tabs, a ribbon per tab, the File menu, the AI translator panel."""
from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QGuiApplication, QIcon, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QDockWidget, QFileDialog,
                               QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
                               QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME, COPYRIGHT, SOURCE_URL, VERSION, paths, settings
from ..core.backends import DJVU_EXT, IMAGE_EXT, PDF_EXT
from ..core.jobs import run_with_progress
from . import icons, theme
from .base_tab import BaseTab
from .dialogs import SettingsDialog, save_file_dialog
from .ribbon import refresh_icons
from .start_page import StartPage
from .translate_panel import TranslatePanel

WORD_EXT = {".docx", ".md", ".markdown", ".html", ".htm", ".txt"}
SHEET_EXT = {".xlsx", ".xlsm", ".csv", ".tsv"}
DIAGRAM_EXT = {".vsdx"}
LEGACY = {".doc": "Word 97-2003 (.doc)", ".xls": "Excel 97-2003 (.xls)", ".vsd": "Visio 2003-2010 (.vsd)",
          ".ppt": "PowerPoint 97-2003 (.ppt)", ".pptx": "PowerPoint (.pptx)"}
KIND_ICONS = {"pdf": "pdf", "djvu": "djvu", "word": "word", "sheet": "excel", "diagram": "visio"}


def _pattern(exts) -> str:
    return " ".join("*" + e for e in sorted(exts))


OPEN_FILTER = ";;".join([
    f"All supported files ({_pattern(PDF_EXT | DJVU_EXT | IMAGE_EXT | WORD_EXT | SHEET_EXT | DIAGRAM_EXT)})",
    f"PDF and e-books ({_pattern(PDF_EXT)})",
    f"DjVu ({_pattern(DJVU_EXT)})",
    f"Documents ({_pattern(WORD_EXT)})",
    f"Spreadsheets ({_pattern(SHEET_EXT)})",
    f"Visio drawings ({_pattern(DIAGRAM_EXT)})",
    f"Images ({_pattern(IMAGE_EXT)})",
    "All files (*.*)",
])


class FileListDialog(QDialog):
    """Pick and order files (merge PDFs, images to PDF)."""

    def __init__(self, title: str, caption: str, file_filter: str, files: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(520, 380)
        self.file_filter = file_filter
        lay = QVBoxLayout(self)
        lbl = QLabel(caption)
        lbl.setObjectName("muted")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        row = QHBoxLayout()
        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        row.addWidget(self.list, 1)
        side = QVBoxLayout()
        for text, ic, fn in (("Add…", "plus", self._add), ("Remove", "trash", self._remove),
                             ("Up", "up", lambda: self._move(-1)), ("Down", "down", lambda: self._move(1)),
                             ("Sort by name", "sortasc", self.list.sortItems)):
            b = QPushButton(icons.icon(ic), text)
            b.clicked.connect(fn)
            side.addWidget(b)
        side.addStretch(1)
        row.addLayout(side)
        lay.addLayout(row, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Create PDF")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._add_files(files)

    def _add_files(self, files):
        for f in files:
            it = QListWidgetItem(os.path.basename(f))
            it.setData(Qt.ItemDataRole.UserRole, f)
            it.setToolTip(f)
            self.list.addItem(it)
        self.ok.setEnabled(self.list.count() > 0)

    def _add(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Add files", "", self.file_filter)
        self._add_files(files)

    def _remove(self):
        for it in self.list.selectedItems():
            self.list.takeItem(self.list.row(it))
        self.ok.setEnabled(self.list.count() > 0)

    def _move(self, d):
        r = self.list.currentRow()
        if r < 0 or not 0 <= r + d < self.list.count():
            return
        it = self.list.takeItem(r)
        self.list.insertItem(r + d, it)
        self.list.setCurrentRow(r + d)

    def files(self) -> list[str]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]


class MainWindow(QMainWindow):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self.setWindowTitle(APP_NAME)
        self.setAcceptDrops(True)
        self.resize(1360, 860)
        self.setDockOptions(QMainWindow.DockOption.AnimatedDocks | QMainWindow.DockOption.AllowTabbedDocks)

        central = QWidget()
        col = QVBoxLayout(central)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.setCentralWidget(central)

        # -- top bar: File button, document tabs, quick buttons
        top = QWidget()
        top.setObjectName("topBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(6, 4, 6, 0)
        tl.setSpacing(4)
        self.file_btn = QToolButton()
        self.file_btn.setObjectName("fileButton")
        self.file_btn.setText("File")
        self.file_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tl.addWidget(self.file_btn)
        self.tabbar = QTabBar()
        self.tabbar.setObjectName("docTabs")
        self.tabbar.setTabsClosable(True)
        self.tabbar.setMovable(True)
        self.tabbar.setDocumentMode(True)
        self.tabbar.setExpanding(False)
        self.tabbar.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.tabbar.setUsesScrollButtons(True)
        self.tabbar.setIconSize(QSize(16, 16))
        self.tabbar.currentChanged.connect(self._on_current)
        self.tabbar.tabCloseRequested.connect(self.close_tab)
        self.tabbar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabbar.customContextMenuRequested.connect(self._tab_menu)
        self.tabbar.installEventFilter(self)
        tl.addWidget(self.tabbar, 1)
        self.quick = {}
        for key, ic, tip, fn in (("translator", "translate", "AI translator panel (Ctrl+Shift+T)", self.toggle_translator),
                                 ("theme", "moon" if theme.current == "light" else "sun", "Switch light / dark theme",
                                  self.toggle_theme),
                                 ("settings", "settings", "Settings", self.show_settings)):
            b = QToolButton()
            b.setIcon(icons.icon(ic))
            b.setProperty("iconName", ic)
            b.setToolTip(tip)
            b.setAutoRaise(True)
            b.clicked.connect(fn)
            tl.addWidget(b)
            self.quick[key] = b
        self.quick["translator"].setCheckable(True)
        col.addWidget(top)

        # -- ribbon host (only the current tab's ribbon is visible)
        self.ribbon_host = QWidget()
        self.ribbon_lay = QVBoxLayout(self.ribbon_host)
        self.ribbon_lay.setContentsMargins(0, 0, 0, 0)
        self.ribbon_lay.setSpacing(0)
        col.addWidget(self.ribbon_host)

        self.stack = QStackedWidget()
        col.addWidget(self.stack, 1)

        self.start = StartPage()
        self.start.action.connect(self._start_action)
        self.start.openRequested.connect(self.open_path)
        self.stack.addWidget(self.start)
        i = self.tabbar.addTab(icons.icon("home"), "Home")
        self.tabbar.setTabData(i, self.start)
        self.tabbar.setTabButton(i, QTabBar.ButtonPosition.RightSide, None)
        self.tabbar.setTabToolTip(i, "Start page")

        # -- translator dock
        self.translator = TranslatePanel()
        self.dock = QDockWidget("AI translator", self)
        self.dock.setObjectName("translatorDock")
        self.dock.setWidget(self.translator)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable |
                              QDockWidget.DockWidgetFeature.DockWidgetMovable |
                              QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.dock.setMinimumWidth(300)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.dock.hide()
        self.dock.visibilityChanged.connect(lambda v: self.quick["translator"].setChecked(v))
        self.translator.insertRequested.connect(lambda t: self._tab_call("insert_text", t))
        self.translator.noteRequested.connect(lambda t: self._tab_call("add_note", t))
        self.translator.documentRequested.connect(lambda: self._tab_call("translate_document"))
        self.translator.selectionRequested.connect(self._use_selection)

        self.status = self.statusBar()
        self.status.setSizeGripEnabled(True)

        self._build_actions()
        self._restore_geometry()
        self._on_current(0)

    # ------------------------------------------------------------------ actions
    def _act(self, text, icon_name=None, slot=None, shortcut=None, menu=None):
        a = QAction(text, self)
        if icon_name:
            a.setIcon(icons.icon(icon_name))
            a.setProperty("iconName", icon_name)
        if shortcut:
            if isinstance(shortcut, QKeySequence.StandardKey):
                a.setShortcuts(shortcut)   # every platform binding, e.g. Ctrl+W and Ctrl+F4
            elif isinstance(shortcut, (list, tuple)):
                a.setShortcuts([QKeySequence(s) for s in shortcut])
            else:
                a.setShortcut(QKeySequence(shortcut))
            self.addAction(a)
        if slot:
            a.triggered.connect(slot)
        if menu is not None:
            menu.addAction(a)
        return a

    def _build_actions(self):
        m = QMenu(self)
        new = m.addMenu(icons.icon("plus"), "New")
        self._act("Document", "word", lambda: self.new_tab("word"), "Ctrl+N", new)
        self._act("Spreadsheet", "excel", lambda: self.new_tab("sheet"), None, new)
        self._act("Diagram", "visio", lambda: self.new_tab("diagram"), None, new)
        self._act("Open…", "open", self.open_dialog, QKeySequence.StandardKey.Open, m)
        self.recent_menu = m.addMenu(icons.icon("list"), "Open recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        self.a_save = self._act("Save", "save", lambda: self._save(False), QKeySequence.StandardKey.Save, m)
        self.a_save_as = self._act("Save as…", "saveas", lambda: self._save(True), "Ctrl+Shift+S", m)
        self._act("Save all", None, self.save_all, None, m)
        self.a_print = self._act("Print…", "print", lambda: self._tab_call("print_document"),
                                 QKeySequence.StandardKey.Print, m)
        m.addSeparator()
        tools = m.addMenu(icons.icon("settings"), "Tools")
        self._act("Merge PDFs…", "merge", self.merge_pdfs, None, tools)
        self._act("Images to PDF…", "image", self.images_to_pdf, None, tools)
        m.addSeparator()
        self.a_close = self._act("Close tab", "close", lambda: self.close_tab(self.tabbar.currentIndex()),
                                 QKeySequence.StandardKey.Close, m)
        self._act("Settings…", "settings", self.show_settings, None, m)
        self._act(f"About {APP_NAME}", "info", self.about, None, m)
        m.addSeparator()
        self._act("Exit", None, self.close, "Ctrl+Q", m)
        self.file_btn.setMenu(m)
        # window-wide shortcuts (tabs register their own formatting keys)
        self._act("Undo", None, lambda: self._tab_call("undo"), QKeySequence.StandardKey.Undo)
        self._act("Redo", None, lambda: self._tab_call("redo"), ["Ctrl+Y", "Ctrl+Shift+Z"])
        self._act("Find", None, lambda: self._tab_call("show_find"), QKeySequence.StandardKey.Find)
        self._act("Next tab", None, lambda: self._cycle(1), ["Ctrl+Tab", "Ctrl+PgDown"])
        self._act("Previous tab", None, lambda: self._cycle(-1), ["Ctrl+Shift+Tab", "Ctrl+PgUp"])
        self._act("Translator", None, self.toggle_translator, "Ctrl+Shift+T")
        self._act("Full screen", None, self.toggle_fullscreen, "F11")

    def _fill_recent(self):
        self.recent_menu.clear()
        files = settings.recent_files()
        for p in files:
            a = self.recent_menu.addAction(os.path.basename(p), lambda p=p: self.open_path(p))
            a.setToolTip(p)
            a.setEnabled(os.path.exists(p))
        if not files:
            self.recent_menu.addAction("(empty)").setEnabled(False)

    # -------------------------------------------------------------------- tabs
    def current_tab(self) -> BaseTab | None:
        w = self.tabbar.tabData(self.tabbar.currentIndex()) if self.tabbar.currentIndex() >= 0 else None
        return w if isinstance(w, BaseTab) else None

    def tabs(self) -> list[BaseTab]:
        return [w for w in (self.tabbar.tabData(i) for i in range(self.tabbar.count())) if isinstance(w, BaseTab)]

    def _tab_call(self, name: str, *args):
        t = self.current_tab()
        if t is not None:
            getattr(t, name)(*args)
        elif name == "show_find":
            self.status.showMessage("Open a document to search it.", 3000)

    def _index_of(self, w) -> int:
        for i in range(self.tabbar.count()):
            if self.tabbar.tabData(i) is w:
                return i
        return -1

    def add_tab(self, tab: BaseTab, activate: bool = True):
        tab.titleChanged.connect(lambda t=tab: self._update_tab(t))
        tab.modifiedChanged.connect(lambda _m, t=tab: self._update_tab(t))
        tab.statusMessage.connect(lambda msg, t=tab: t is self.current_tab() and self.status.showMessage(msg, 6000))
        tab.openRequested.connect(self.open_path)
        tab.tabRequested.connect(self.add_tab)
        tab.selectionTextChanged.connect(self._on_selection_text)
        tab.translatorRequested.connect(self.show_translator)
        if hasattr(tab, "pdfDerived"):
            tab.pdfDerived.connect(self._open_derived)
        rib = tab.ribbon()
        if rib is not None:
            rib.hide()
            self.ribbon_lay.addWidget(rib)
        self.stack.addWidget(tab)
        i = self.tabbar.addTab(icons.icon(KIND_ICONS.get(tab.kind, "page")), tab.title())
        self.tabbar.setTabData(i, tab)
        close = QToolButton()
        close.setObjectName("tabClose")
        close.setIcon(icons.icon("close"))
        close.setProperty("iconName", "close")
        close.setIconSize(QSize(12, 12))
        close.setAutoRaise(True)
        close.setToolTip("Close (Ctrl+W)")
        close.clicked.connect(lambda _=False, t=tab: self.close_tab(self._index_of(t)))
        self.tabbar.setTabButton(i, QTabBar.ButtonPosition.RightSide, close)
        self._update_tab(tab)
        if activate:
            self.tabbar.setCurrentIndex(i)
        return tab

    def _update_tab(self, tab: BaseTab):
        i = self._index_of(tab)
        if i < 0:
            return
        self.tabbar.setTabText(i, tab.title() + ("  •" if tab.is_modified() else ""))
        self.tabbar.setTabToolTip(i, tab.tooltip())
        if tab is self.current_tab():
            self._update_title()

    def _update_title(self):
        t = self.current_tab()
        if t is None:
            self.setWindowTitle(APP_NAME)
        else:
            self.setWindowTitle(f"{t.title()}{' •' if t.is_modified() else ''} — {APP_NAME}")

    def _on_current(self, i: int):
        w = self.tabbar.tabData(i) if i >= 0 else None
        if w is None:
            return
        self.stack.setCurrentWidget(w)
        self.status.clearMessage()
        for j in range(self.ribbon_lay.count()):
            rw = self.ribbon_lay.itemAt(j).widget()
            if rw is not None:
                rw.setVisible(isinstance(w, BaseTab) and rw is w.ribbon())
        is_tab = isinstance(w, BaseTab)
        self.ribbon_host.setVisible(is_tab and w.ribbon() is not None)
        for a in (self.a_save, self.a_save_as, self.a_print, self.a_close):
            a.setEnabled(is_tab)
        if is_tab:
            self.a_save.setEnabled(w.can_save())
            w.activated()
        else:
            self.start.refresh()
        self._update_title()

    def _cycle(self, d: int):
        n = self.tabbar.count()
        if n > 1:
            self.tabbar.setCurrentIndex((self.tabbar.currentIndex() + d) % n)

    def close_tab(self, i: int) -> bool:
        w = self.tabbar.tabData(i) if i >= 0 else None
        if not isinstance(w, BaseTab):
            return True
        self.tabbar.setCurrentIndex(i)
        if not w.close_request():
            return False
        w.shutdown()
        w.blockSignals(True)   # nothing may reach the window while the tab is torn down
        self.tabbar.removeTab(self._index_of(w))
        rib = w.ribbon()
        if rib is not None:
            self.ribbon_lay.removeWidget(rib)
            rib.deleteLater()
        self.stack.removeWidget(w)
        w.deleteLater()
        return True

    def _tab_menu(self, pos):
        i = self.tabbar.tabAt(pos)
        w = self.tabbar.tabData(i) if i >= 0 else None
        if not isinstance(w, BaseTab):
            return
        m = QMenu(self)
        m.addAction(icons.icon("close"), "Close", lambda: self.close_tab(self._index_of(w)))
        m.addAction("Close others", lambda: self._close_others(w))
        if w.path:
            m.addSeparator()
            m.addAction(icons.icon("copy"), "Copy path", lambda: QGuiApplication.clipboard().setText(w.path))
            m.addAction(icons.icon("open"), "Open containing folder",
                        lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(w.path))))
        m.exec(self.tabbar.mapToGlobal(pos))

    def _close_others(self, keep):
        for t in [t for t in self.tabs() if t is not keep]:
            if not self.close_tab(self._index_of(t)):
                break

    def eventFilter(self, obj, e):
        if obj is self.tabbar and e.type() == QEvent.Type.MouseButtonRelease and \
                e.button() == Qt.MouseButton.MiddleButton:
            i = self.tabbar.tabAt(e.position().toPoint())
            if i >= 0:
                self.close_tab(i)
                return True
        return super().eventFilter(obj, e)

    # ------------------------------------------------------------- open / new
    def new_tab(self, kind: str):
        from ..editors.diagram_editor import DiagramEditor
        from ..editors.sheet_editor import SheetEditor
        from ..editors.word_editor import WordEditor
        n = sum(1 for t in self.tabs() if t.kind == kind and not t.path) + 1
        cls, name = {"word": (WordEditor, f"Document {n}.docx"), "sheet": (SheetEditor, f"Book {n}.xlsx"),
                     "diagram": (DiagramEditor, f"Drawing {n}.vsdx")}[kind]
        self.add_tab(cls(suggested_name=name))

    def open_dialog(self):
        t = self.current_tab()
        start = os.path.dirname(t.path) if t and t.path else settings.get("last_dir", "")
        files, _ = QFileDialog.getOpenFileNames(self, "Open", start, OPEN_FILTER)
        if files:
            settings.set("last_dir", os.path.dirname(files[0]))
            self.open_paths(files)

    def open_paths(self, files):
        for f in files:
            self.open_path(f)

    def open_path(self, path: str):
        if not path:
            return
        path = os.path.abspath(path)
        for t in self.tabs():
            if t.path and os.path.normcase(os.path.abspath(t.path)) == os.path.normcase(path):
                self.tabbar.setCurrentIndex(self._index_of(t))
                return t
        if not os.path.isfile(path):
            QMessageBox.warning(self, "Open", f"The file was not found:\n{path}")
            settings.remove_recent(path)
            self.start.refresh()
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext in LEGACY:
            QMessageBox.information(self, "Open", f"{LEGACY[ext]} files are not supported. Save the file in the newer "
                                                  "format (.docx, .xlsx or .vsdx) or as PDF, then open it here.")
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        tab = None
        try:
            if ext in PDF_EXT or ext in DJVU_EXT or ext in IMAGE_EXT:
                from .doc_tab import DocTab
                QApplication.restoreOverrideCursor()   # a password prompt may appear
                tab = DocTab.open_file(self.service, path, self)
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            elif ext in WORD_EXT:
                from ..editors.word_editor import WordEditor
                tab = WordEditor(path)
            elif ext in SHEET_EXT:
                from ..editors.sheet_editor import SheetEditor
                tab = SheetEditor(path)
            elif ext in DIAGRAM_EXT:
                from ..editors.diagram_editor import DiagramEditor
                tab = DiagramEditor(path)
            else:
                QApplication.restoreOverrideCursor()
                QMessageBox.information(self, "Open", f"“{os.path.basename(path)}” is not a file type "
                                                      f"{APP_NAME} can open.")
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        except Exception as e:  # noqa: BLE001 - any parser error is reported, not fatal
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Open", f"“{os.path.basename(path)}” could not be opened.\n\n{e}")
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            tab = None
        finally:
            QApplication.restoreOverrideCursor()
        if tab is None:
            return None
        self.add_tab(tab)
        settings.add_recent(path)
        return tab

    def _open_derived(self, pdf_path: str, name: str):
        from .doc_tab import DocTab
        self.add_tab(DocTab.open_untitled(self.service, pdf_path, name))

    def _start_action(self, key: str):
        if key == "open":
            self.open_dialog()
        elif key == "new_word":
            self.new_tab("word")
        elif key == "new_sheet":
            self.new_tab("sheet")
        elif key == "new_diagram":
            self.new_tab("diagram")
        elif key == "merge":
            self.merge_pdfs()
        elif key == "images":
            self.images_to_pdf()

    # ------------------------------------------------------------------- save
    def _save(self, as_new: bool):
        t = self.current_tab()
        if t is None:
            return
        if (t.save_as() if as_new else t.save()) and t.path:
            settings.add_recent(t.path)
            self._update_tab(t)

    def save_all(self):
        for t in self.tabs():
            if t.is_modified():
                self.tabbar.setCurrentIndex(self._index_of(t))
                if not t.save():
                    return
                if t.path:
                    settings.add_recent(t.path)

    # ------------------------------------------------------------------ tools
    def _tool(self, title, caption, file_filter, job, out_name, key):
        files, _ = QFileDialog.getOpenFileNames(self, title, settings.get("last_dir", ""), file_filter)
        if not files:
            return
        settings.set("last_dir", os.path.dirname(files[0]))
        dlg = FileListDialog(title, caption, file_filter, files, self)
        if not dlg.exec() or not dlg.files():
            return
        files = dlg.files()
        out = save_file_dialog(self, "Save PDF as", os.path.join(os.path.dirname(files[0]), out_name),
                               "PDF document (*.pdf)")
        if not out:
            return
        if os.path.normcase(os.path.abspath(out)) in {os.path.normcase(os.path.abspath(f)) for f in files}:
            QMessageBox.warning(self, title, "Choose a new file name: the result cannot replace one of its sources.")
            return
        for t in self.tabs():  # the target may be open here
            if t.path and os.path.normcase(t.path) == os.path.normcase(out):
                if not self.close_tab(self._index_of(t)):
                    return
        run_with_progress(self, title, job, {key: files, "out_path": out}, lambda _r: self.open_path(out))

    def merge_pdfs(self):
        self._tool("Merge PDFs", "Drag to change the order. The files are joined from top to bottom.",
                   f"PDF and e-books ({_pattern(PDF_EXT)});;All files (*.*)", "merge_pdfs", "Merged.pdf", "paths")

    def images_to_pdf(self):
        self._tool("Images to PDF", "Each image becomes one page, in this order.",
                   f"Images ({_pattern(IMAGE_EXT)})", "images_to_pdf", "Images.pdf", "paths")

    # ------------------------------------------------------------- translator
    def show_translator(self):
        self.dock.show()
        self.dock.raise_()
        t = self.current_tab()
        if t is not None and t.selected_text():
            self.translator.set_source_text(t.selected_text())

    def toggle_translator(self):
        if self.dock.isVisible():
            self.dock.hide()
        else:
            self.show_translator()

    def _on_selection_text(self, text: str):
        if self.dock.isVisible() and self.sender() is self.current_tab():
            self.translator.set_source_text(text)

    def _use_selection(self):
        t = self.current_tab()
        text = t.selected_text() if t else ""
        if text:
            self.translator.set_source_text(text, auto=False)
            self.translator.translate()
        else:
            self.status.showMessage("Select some text in the document first.", 4000)

    # ------------------------------------------------------------ appearance
    def toggle_theme(self):
        self.apply_theme("light" if theme.current == "dark" else "dark")

    def apply_theme(self, name: str):
        theme.apply(QApplication.instance(), name)
        settings.set("theme", theme.current)
        b = self.quick["theme"]
        b.setProperty("iconName", "moon" if theme.current == "light" else "sun")
        refresh_icons(self)
        self.tabbar.setTabIcon(0, icons.icon("home"))
        for t in self.tabs():
            self.tabbar.setTabIcon(self._index_of(t), icons.icon(KIND_ICONS.get(t.kind, "page")))
            for w in t.findChildren(QWidget):
                w.update()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized() if settings.get_bool("window/maximized", False) else self.showNormal()
        else:
            settings.set("window/maximized", self.isMaximized())
            self.showFullScreen()

    def show_settings(self):
        old = (settings.get("render/workers", 0), settings.get("render/cache_mb", 512))
        dlg = SettingsDialog(self)
        if dlg.exec():
            if settings.get("theme", "dark") != theme.current:
                self.apply_theme(settings.get("theme", "dark"))
            if (settings.get("render/workers", 0), settings.get("render/cache_mb", 512)) != old:
                self.status.showMessage("Rendering settings take effect the next time the app starts.", 6000)

    def about(self):
        QMessageBox.about(self, f"About {APP_NAME}", f"""
<h3>{APP_NAME} {VERSION}</h3>
<p>Portable PDF and DjVu viewer and editor with Word, Excel and Visio tools, conversion to
DOCX, XLSX and VSDX, offline text recognition (OCR) and an online AI translator.</p>
<p>Named after Ibn al-Haytham (Alhazen, c. 965–1040), author of the <i>Book of Optics</i>.</p>
<p>{COPYRIGHT}<br>Free software under the
<a href="https://www.gnu.org/licenses/agpl-3.0.html">GNU Affero General Public License v3.0</a>.
It comes with ABSOLUTELY NO WARRANTY.<br>Source code: <a href="{SOURCE_URL}">{SOURCE_URL}</a></p>
<p style="color:gray">Built with Qt (LGPL), PyMuPDF / MuPDF (AGPL), DjVuLibre (GPL), python-docx, openpyxl and PyWinRT (MIT).</p>
<p style="color:gray">Settings: {settings.store().fileName()}</p>""")

    # ------------------------------------------------------- drag and drop
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        e.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.open_paths([f for f in files if os.path.isfile(f)]))

    # ------------------------------------------------------- session / close
    def _restore_geometry(self):
        geo = settings.get("window/geometry")
        if geo is not None:
            try:
                self.restoreGeometry(geo)
            except TypeError:
                pass

    def restore_session(self):
        if settings.get_bool("restore_session", False):
            files = [f for f in settings.get_json("session/files", []) if os.path.isfile(f)]
            self.open_paths(files)

    def closeEvent(self, e):
        for t in list(self.tabs()):
            if t.is_modified():
                self.tabbar.setCurrentIndex(self._index_of(t))
                if not t.close_request():
                    e.ignore()
                    return
        settings.set_json("session/files", [t.path for t in self.tabs() if t.path])
        settings.set("window/geometry", self.saveGeometry())
        for t in self.tabs():
            try:
                t.shutdown()
            except Exception:  # noqa: BLE001 - closing must not fail
                pass
            t.blockSignals(True)
        settings.store().sync()
        e.accept()


def app_icon() -> QIcon:
    return QIcon(paths.asset("icon.ico"))
