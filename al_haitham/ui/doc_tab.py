"""PDF / DjVu document tab: viewer, annotator and editor.

Viewing is served by the RenderService (worker processes). Edits are made with
PyMuPDF on the document held in this process; every edit takes a snapshot for
undo, re-renders only the pages it touched, and after a short pause the
document is written to a temporary file so the workers can render it again.
"""
from __future__ import annotations

import base64
import getpass
import html
import math
import os
import shutil
import traceback

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QProgressDialog, QSpinBox,
                               QSplitter, QToolButton, QVBoxLayout, QWidget)

from .. import settings
from ..core.backends import DjvuBackend, PdfBackend, kind_for_path
from ..core.jobs import run_with_progress
from ..core.render_service import RenderService, RenderSource, to_qimage
from ..paths import temp_dir
from . import icons
from .base_tab import BaseTab
from .dialogs import (AnnotPropsDialog, ColorButton, ConvertDialog, SignatureDialog,
                      TextInputDialog, engine_config, parse_ranges, save_file_dialog)
from .doc_view import MARKUP_TOOLS, PageCanvas
from .pdf_tools import PdfToolsMixin
from .ribbon import Ribbon, make_action
from .sidebar import Sidebar

MARKUP_TYPES = {"Highlight", "Underline", "StrikeOut", "Squiggly"}
VERTEX_TYPES = {"Line", "Ink", "PolyLine", "Polygon"}
ONE_SHOT_TOOLS = {"note", "text", "textbox", "image", "signature", "redact", "area", "callout", "stamp", "attach",
                  "link", "crop"}
VIEW_TOOLS = {"select", "hand", "zoomrect", "area", "loupe"}
UNDO_LIMIT_BYTES = 400 * 1024 * 1024
SYNC_LIMIT_BYTES = 150 * 1024 * 1024

TOOL_COLORS = {"highlight": "#ffd400", "underline": "#1e88e5", "strike": "#e5484d", "squiggly": "#43a047",
               "ink": "#e5484d", "rect": "#e5484d", "ellipse": "#e5484d", "line": "#e5484d", "arrow": "#e5484d",
               "textbox": "#000000", "note": "#ffb300", "text": "#000000", "polygon": "#e5484d",
               "polyline": "#e5484d", "cloud": "#e5484d", "cloudrect": "#e5484d", "callout": "#000000",
               "distance": "#1e6fd9", "perimeter": "#1e6fd9", "areameasure": "#1e6fd9", "attach": "#1e6fd9"}

TOOL_HINTS = {
    "select": "Select text. Drag an annotation to move it, double-click it to edit.",
    "hand": "Drag to scroll the page.", "zoomrect": "Drag a rectangle to zoom into it.",
    "highlight": "Select text to highlight it.", "underline": "Select text to underline it.",
    "strike": "Select text to strike it out.", "squiggly": "Select text to add a squiggly underline.",
    "note": "Click where the note should go.", "text": "Click where the new text should start.",
    "textbox": "Drag a box (or click) for the text box.", "ink": "Draw with the mouse.",
    "rect": "Drag to draw a rectangle.", "ellipse": "Drag to draw an ellipse.", "line": "Drag to draw a line.",
    "arrow": "Drag to draw an arrow.",
    "edittext": "Click a paragraph to edit its text, also text inside scans and pictures.",
    "eraser": "Click an annotation to delete it.", "image": "Drag the area for the picture.",
    "signature": "Drag the area for your signature.", "whiteout": "Drag over content to cover it with white.",
    "redact": "Drag over content to remove it permanently.",
    "area": "Drag to select an area to copy as an image or text.",
    "loupe": "Move over the page to magnify it. Shift+wheel changes the magnification.",
    "polygon": "Click each corner; double-click or Enter to finish, Backspace removes the last corner.",
    "polyline": "Click each point; double-click or Enter to finish, Backspace removes the last point.",
    "cloud": "Click each corner of the cloud; double-click or Enter to finish.",
    "cloudrect": "Drag to draw a cloud rectangle.",
    "callout": "Drag from the spot you point at to where the text box should go.",
    "stamp": "Click or drag to place the stamp.", "attach": "Click where the file attachment should go.",
    "link": "Drag the area that should become a link.", "crop": "Drag the part of the page to keep.",
    "distance": "Drag to measure a distance.",
    "perimeter": "Click points along the path; double-click or Enter to finish.",
    "areameasure": "Click the corners of the area; double-click or Enter to finish.",
}


def fz():
    import pymupdf
    return pymupdf


def rgb(hexcolor: str | None):
    if not hexcolor:
        return None
    h = hexcolor.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def to_hex(c) -> str | None:
    if not c:
        return None
    try:
        return "#%02x%02x%02x" % tuple(int(round(v * 255)) for v in c[:3])
    except Exception:
        return None


def is_rtl(text: str) -> bool:
    for ch in text:
        o = ord(ch)
        if 0x0590 <= o <= 0x08FF or 0xFB1D <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF:
            return True
        if ch.isalpha():
            return False
    return False


def font_family(fontname: str) -> str:
    f = (fontname or "").lower()
    if any(k in f for k in ("courier", "mono", "consol", "lucidacon")):
        return "monospace"
    if any(k in f for k in ("times", "serif", "roman", "georgia", "cambria", "garamond", "minion", "book",
                            "palatino", "baskerville")) and "sans" not in f:
        return "serif"
    return "sans-serif"


def insert_text_box(page, rect, text: str, size: float, color: str, bold: bool = False,
                    family: str = "sans-serif", shrink: bool = True, rotate: int = 0, line_height: float = 1.15):
    """Typeset text (any script) into rect (unrotated page space) on the page's content.
    rotate = the page's /Rotate keeps the text upright as the page is shown."""
    rtl = is_rtl(text)
    css = (f"* {{font-family: {family}; font-size: {size:.1f}pt; color: {color}; line-height: {line_height:.3f};"
           f"{' font-weight: bold;' if bold else ''}{' direction: rtl; text-align: right;' if rtl else ''}}}")
    body = html.escape(text).replace("\n", "<br>")
    return page.insert_htmlbox(rect, body, css=css, scale_low=0 if shrink else 1, rotate=rotate)


class FindBar(QFrame):
    searchChanged = Signal(str)
    nextRequested = Signal()
    prevRequested = Signal()
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("findBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        ic = QLabel()
        ic.setPixmap(icons.pixmap("search", 16))
        lay.addWidget(ic)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Find in document")
        self.edit.setClearButtonEnabled(True)
        self.edit.setMaximumWidth(340)
        self.edit.textChanged.connect(self._changed)
        self.edit.returnPressed.connect(self._enter)
        lay.addWidget(self.edit)
        for name, sig, tip in (("up", self.prevRequested, "Previous (Shift+Enter)"),
                               ("down", self.nextRequested, "Next (Enter)")):
            b = QToolButton()
            b.setIcon(icons.icon(name))
            b.setProperty("iconName", name)
            b.setToolTip(tip)
            b.clicked.connect(sig.emit)
            lay.addWidget(b)
        self.count = QLabel("")
        self.count.setObjectName("muted")
        lay.addWidget(self.count)
        lay.addStretch(1)
        close = QToolButton()
        close.setIcon(icons.icon("close"))
        close.setProperty("iconName", "close")
        close.clicked.connect(self.closed.emit)
        lay.addWidget(close)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(280)
        self._timer.timeout.connect(lambda: self.searchChanged.emit(self.edit.text().strip()))

    def _changed(self, _t):
        self._timer.start()

    def _enter(self):
        if self._timer.isActive():
            self._timer.stop()
            self.searchChanged.emit(self.edit.text().strip())
            return
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.prevRequested.emit()
        else:
            self.nextRequested.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.closed.emit()
            return
        super().keyPressEvent(e)


class DocTab(PdfToolsMixin, BaseTab):
    pdfDerived = Signal(str, str)   # temp pdf path, suggested name: open as an untitled document

    file_filter = "PDF document (*.pdf)"
    default_ext = ".pdf"

    # ------------------------------------------------------------ creation
    @classmethod
    def open_file(cls, service: RenderService, path: str, parent=None) -> "DocTab | None":
        kind = kind_for_path(path)
        if kind == "djvu":
            from ..core import djvu
            if not djvu.available():
                QMessageBox.warning(parent, "DjVu", "The DjVu library could not be loaded.")
                return None
            return cls(service, DjvuBackend(path), path=path)
        fitz = fz()
        doc = fitz.open(path)
        password = None
        if doc.needs_pass:
            name = os.path.basename(path)
            for _ in range(3):
                pw, ok = QInputDialog.getText(parent, "Password", f"“{name}” is password protected.\n\nPassword:",
                                              QLineEdit.EchoMode.Password)
                if not ok:
                    doc.close()
                    return None
                if doc.authenticate(pw):
                    password = pw
                    break
            else:
                doc.close()
                QMessageBox.warning(parent, "Password", "Wrong password.")
                return None
        return cls(service, PdfBackend(doc=doc), path=path, password=password)

    @classmethod
    def open_untitled(cls, service: RenderService, pdf_path: str, suggested_name: str) -> "DocTab":
        return cls(service, PdfBackend(path=pdf_path), path=None, worker_path=pdf_path,
                   suggested_name=suggested_name, modified=True)

    def __init__(self, service: RenderService, backend, path: str | None, password: str | None = None,
                 worker_path: str | None = None, suggested_name: str | None = None, modified: bool = False,
                 parent=None):
        super().__init__(parent)
        self.service = service
        self.backend = backend
        self.kind = backend.kind
        self.path = path
        self.password = password
        self.suggested_name = suggested_name or (os.path.basename(path) if path else "Untitled.pdf")
        self._doc_from_file = bool(path) and self.kind == "pdf" and backend.doc.is_pdf
        self.src = RenderSource(self.kind, worker_path or path, backend, password)
        self._undo: list = []
        self._redo: list = []
        self._wcache: dict = {}
        self._acache: dict = {}
        self._lcache: dict = {}
        self._widget_cache: dict = {}
        self._sync_files: list[str] = []
        self._sync_n = 0
        self._snap_size = 0
        self._search_token = 0
        self._hits: dict[int, list] = {}
        self._hit_order: list = []
        self._hit_cur: tuple[int, int] | None = None
        self._annots_dirty = True
        self._forms_dirty = True
        self._area = None   # (page, rect) of the last area selection
        self._rcache: dict = {}      # page -> (page id, (rotation matrix, derotation matrix) | None)
        self._ocr_cache: dict = {}   # page -> (page id, OCR lines)
        self._attach_dirty = True
        self._security = None        # pending password change, applied on save
        self._stamp = ("std", 0)
        self._stamp_name = "Approved"
        self._hinted: set = set()
        self.author = settings.get("annot/author", "") or getpass.getuser()
        self._fill = None
        self._width = float(settings.get("annot/width", 1.5) or 1.5)
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(1500)
        self._sync_timer.timeout.connect(self._sync_now)
        self._list_timer = QTimer(self)
        self._list_timer.setSingleShot(True)
        self._list_timer.setInterval(200)
        self._list_timer.timeout.connect(self._refresh_lists)
        self._results_timer = QTimer(self)
        self._results_timer.setSingleShot(True)
        self._results_timer.setInterval(150)
        self._results_timer.timeout.connect(self._fill_results)
        self._build_ui()
        self._build_ribbon()
        self._apply_open_zoom()
        self.canvas.set_source(self.src)
        self.sidebar.thumbs.set_source(self.src, self.editable)
        self._reload_toc()
        self._update_page_label()
        self._update_undo_actions()
        if modified:
            self.set_modified(True)

    def _apply_open_zoom(self) -> None:
        """How a newly opened document is shown: the whole first page by default."""
        mode = settings.get("view/open_zoom", "page") or "page"
        if mode in ("page", "width"):
            self.canvas.fit = mode
        else:
            self.canvas.fit = None
            try:
                self.canvas.zoom = max(0.1, min(16.0, float(mode) / 100.0))
            except ValueError:
                self.canvas.fit = "page"

    # ---------------------------------------------------------- properties
    @property
    def doc(self):
        return self.backend.doc

    @property
    def editable(self) -> bool:
        return self.kind == "pdf"

    @property
    def page_count(self) -> int:
        return self.src.page_count

    def can_save(self) -> bool:
        return self.kind == "pdf"

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.find_bar = FindBar()
        self.find_bar.hide()
        self.find_bar.searchChanged.connect(self._search)
        self.find_bar.nextRequested.connect(lambda: self._step_hit(1))
        self.find_bar.prevRequested.connect(lambda: self._step_hit(-1))
        self.find_bar.closed.connect(self.hide_find)
        lay.addWidget(self.find_bar)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.sidebar = Sidebar(self.service)
        self.canvas = PageCanvas(self.service)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(self.canvas)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([210, 1000])
        lay.addWidget(self.splitter, 1)
        lay.addWidget(self._build_bottom_bar())
        self.sidebar.setVisible(settings.get_bool("view/sidebar", True))

        c = self.canvas
        c.words_provider = self._words
        c.annot_hit_provider = self._annot_hit if self.kind == "pdf" else None
        c.links_provider = self._links if self.kind == "pdf" else None
        c.pageChanged.connect(self._on_page_changed)
        c.zoomChanged.connect(self._on_zoom_changed)
        c.selectionChanged.connect(self._on_selection)
        c.shapeDrawn.connect(self._on_shape)
        c.inkDrawn.connect(self._on_ink)
        c.markupRequested.connect(self._on_markup)
        c.clicked.connect(self._on_click)
        c.annotSelected.connect(self._on_annot_selected)
        c.annotMoved.connect(self._on_annot_moved)
        c.annotActivated.connect(self._on_annot_activated)
        c.contextMenu.connect(self._on_context_menu)
        c.linkActivated.connect(self._on_link)
        c.polyDrawn.connect(self._on_poly)
        c.historyChanged.connect(self._history_changed)
        c.measure_label = self._measure_label
        c.loupe_provider = self._loupe_image

        sb = self.sidebar
        sb.thumbs.pageActivated.connect(lambda p: self.canvas.go_to_page(p))
        sb.thumbs.reordered.connect(self._reorder)
        sb.thumbs.pageAction.connect(self._page_action)
        sb.outline.pageActivated.connect(lambda p: self.canvas.go_to_page(p))
        sb.outline.tocEdited.connect(self._toc_edited)
        sb.outline.current_page_fn = lambda: self.canvas.current_page
        sb.annots.activated.connect(self._goto_annot)
        sb.annots.deleteRequested.connect(lambda d: d and self._delete_annot(*d))
        sb.results.activated.connect(lambda d: d and self._go_hit(*d))
        sb.forms.fieldActivated.connect(self._edit_field)
        sb.attachments.addRequested.connect(self._attach_add)
        sb.attachments.openRequested.connect(self._attach_open)
        sb.attachments.saveRequested.connect(self._attach_save)
        sb.attachments.deleteRequested.connect(self._attach_delete)
        sb.currentChanged.connect(lambda _i: self._list_timer.start())

        esc = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        esc.activated.connect(self._escape)
        for seq, step in (("F3", 1), ("Shift+F3", -1)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda s=step: self._step_hit(s))

    def _build_bottom_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("panel")
        h = QHBoxLayout(bar)
        h.setContentsMargins(6, 2, 6, 2)
        h.setSpacing(2)

        def tb(name, tip, slot):
            b = QToolButton()
            b.setIcon(icons.icon(name))
            b.setProperty("iconName", name)
            b.setToolTip(tip)
            b.setIconSize(QSize(16, 16))
            b.clicked.connect(slot)
            return b
        h.addWidget(tb("sidebar", "Show or hide the sidebar", self.toggle_sidebar))
        h.addStretch(1)
        self.b_back = tb("navback", "Back to the previous view (Alt+Left)", lambda: self.canvas.go_back())
        self.b_fwd = tb("navfwd", "Forward (Alt+Right)", lambda: self.canvas.go_forward())
        self.b_back.setEnabled(False)
        self.b_fwd.setEnabled(False)
        h.addWidget(self.b_back)
        h.addWidget(self.b_fwd)
        h.addSpacing(10)
        h.addWidget(tb("first", "First page", lambda: self.canvas.go_to_page(0)))
        h.addWidget(tb("prev", "Previous page", lambda: self.canvas.go_to_page(self.canvas.current_page - 1)))
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, max(1, self.page_count))
        self.page_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.page_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_spin.setFixedWidth(56)
        self.page_spin.setKeyboardTracking(False)
        self.page_spin.valueChanged.connect(lambda v: self.canvas.go_to_page(v - 1))
        h.addWidget(self.page_spin)
        self.page_total = QLabel("/ 0")
        self.page_total.setObjectName("pageLabel")
        h.addWidget(self.page_total)
        h.addWidget(tb("next", "Next page", lambda: self.canvas.go_to_page(self.canvas.current_page + 1)))
        h.addWidget(tb("last", "Last page", lambda: self.canvas.go_to_page(self.page_count - 1)))
        h.addSpacing(14)
        h.addWidget(tb("zoomout", "Zoom out (Ctrl+wheel)", lambda: self.canvas.zoom_by(1 / 1.2)))
        self.zoom_combo = QComboBox()
        self.zoom_combo.setEditable(True)
        self.zoom_combo.setFixedWidth(104)
        for z in ("Fit width", "Fit page", "50%", "75%", "100%", "125%", "150%", "200%", "300%", "400%", "800%"):
            self.zoom_combo.addItem(z)
        self.zoom_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zoom_combo.textActivated.connect(self._zoom_text)
        self.zoom_combo.lineEdit().returnPressed.connect(lambda: self._zoom_text(self.zoom_combo.currentText()))
        h.addWidget(self.zoom_combo)
        h.addWidget(tb("zoomin", "Zoom in (Ctrl+wheel)", lambda: self.canvas.zoom_by(1.2)))
        h.addWidget(tb("fitwidth", "Fit width", lambda: self.canvas.set_fit("width")))
        h.addWidget(tb("fitpage", "Fit page", lambda: self.canvas.set_fit("page")))
        return bar

    # ---------------------------------------------------------------- ribbon
    def _act(self, text, icon_name=None, slot=None, shortcut=None, checkable=False, tip=None, data=None):
        a = make_action(self, text, icon_name, slot, shortcut, checkable, tip, data)
        if shortcut:
            self.addAction(a)
        return a

    def _tool_action(self, text, icon_name, tool, shortcut=None):
        a = self._act(text, icon_name, None, shortcut, True, TOOL_HINTS.get(tool, text), tool)
        a.triggered.connect(lambda _=False, t=tool: self.set_tool(t))
        self._tools.addAction(a)
        self._tool_actions[tool] = a
        return a

    def _build_ribbon(self):
        r = Ribbon()
        self.ribbon_widget = r
        self._tools = QActionGroup(self)
        self._tools.setExclusive(True)
        self._tool_actions: dict[str, QAction] = {}

        # ---- Home
        home = r.page("Home")
        g = home.group("Tools")
        g.big(self._tool_action("Select", "select", "select", "V"))
        g.big(self._tool_action("Hand", "hand", "hand", "H"))
        g.small(self._tool_action("Zoom area", "zoomin", "zoomrect", "Z"))
        g.small(self._tool_action("Select area", "rect", "area", "A"))
        g.small(self._tool_action("Loupe", "loupe", "loupe", "L"))
        g.small(self._act("Copy", "copy", self.copy))
        g = home.group("Go")
        self.a_back = self._act("Back", "navback", lambda: self.canvas.go_back(), "Alt+Left",
                                tip="Back to the previous view")
        self.a_fwd = self._act("Forward", "navfwd", lambda: self.canvas.go_forward(), "Alt+Right",
                               tip="Forward to the next view")
        self.a_back.setEnabled(False)
        self.a_fwd.setEnabled(False)
        g.big(self.a_back)
        g.big(self.a_fwd)
        g = home.group("View")
        g.small(self._act("Fit width", "fitwidth", lambda: self.canvas.set_fit("width")))
        g.small(self._act("Fit page", "fitpage", lambda: self.canvas.set_fit("page")))
        g.small(self._act("Actual size", "page", lambda: self.canvas.set_zoom(1.0)))
        self.a_two = self._act("Two pages", "twopage", self._toggle_two, checkable=True)
        g.small(self.a_two)
        g.small(self._act("Rotate view left", "rotccw", lambda: self.canvas.set_rotation((self.canvas.rotation - 90) % 360)))
        g.small(self._act("Rotate view right", "rotcw", lambda: self.canvas.set_rotation((self.canvas.rotation + 90) % 360)))
        self.a_night = self._act("Night mode", "moon", self._toggle_night, checkable=True,
                                 tip="Invert page colours for reading in the dark")
        g.small(self.a_night)
        g.small(self._act("Sidebar", "sidebar", self.toggle_sidebar, "F4"))
        g.small(self._act("Find", "search", self.show_find))
        g = home.group("Document")
        g.big(self._act("Print", "print", self.print_document))
        g.small(self._act("Properties", "info", self.edit_properties))
        g.small(self._act("Open folder", "open", self._open_folder))

        if self.kind == "pdf":
            self._build_pdf_ribbon(r)
        else:
            ed = r.page("Edit")
            g = ed.group("DjVu")
            g.big(self._act("Edit as PDF", "pdf", self.edit_as_pdf,
                            tip="Convert to a PDF with a searchable text layer that you can annotate and edit"))
            lbl = QLabel("DjVu files are read-only.\nConvert to PDF to annotate, edit text or rearrange pages.")
            lbl.setObjectName("muted")
            g.widget(lbl, small=False)

        # ---- Convert
        cv = r.page("Convert")
        g = cv.group("Convert to")
        g.big(self._act("Word", "word", lambda: self.convert("docx"), tip="Convert to a Word document (.docx)"))
        g.big(self._act("Excel", "excel", lambda: self.convert("xlsx"), tip="Convert tables to an Excel workbook (.xlsx)"))
        g.big(self._act("Visio", "visio", lambda: self.convert("vsdx"), tip="Convert to a Visio drawing (.vsdx)"))
        g.big(self._act("Images", "image", lambda: self.convert("png"), tip="Export pages as PNG or JPG images"))
        g.big(self._act("Text", "text", lambda: self.convert("txt"), tip="Export the text (.txt)"))
        if self.kind == "djvu":
            g.big(self._act("PDF", "pdf", lambda: self.convert("pdf"), tip="Convert to a searchable PDF"))
        else:
            g = cv.group("Optimize")
            g.big(self._act("Compress", "compress", self.compress, tip="Make the file smaller"))
            g.big(self._act("Split", "split", self.split, tip="Split into several PDF files"))

        # ---- Translate
        tr = r.page("Translate")
        g = tr.group("AI translator (online)")
        g.big(self._act("Translate document", "translate", self.translate_document,
                        tip="Translate the whole document, keeping the layout"))
        g.big(self._act("Translator panel", "globe", self.translatorRequested.emit,
                        tip="Translate selected text in the side panel"))
        g.big(self._act("Translate selection", "comment", self._translate_selection,
                        tip="Send the selected text to the translator"))

        self._tool_actions["select"].setChecked(True)
        if self.kind == "pdf":
            r.setCurrentIndex(0)

    def _build_pdf_ribbon(self, r: Ribbon):
        an = r.page("Annotate")
        g = an.group("Text markup")
        g.big(self._tool_action("Highlight", "highlight", "highlight", "Ctrl+Shift+H"))
        g.small(self._tool_action("Underline", "underline", "underline"))
        g.small(self._tool_action("Strike out", "strike", "strike"))
        g.small(self._tool_action("Squiggly", "sline", "squiggly"))
        g = an.group("Comment")
        g.big(self._tool_action("Note", "note", "note", "Ctrl+Shift+N"))
        g.big(self._tool_action("Text box", "textbox", "textbox"))
        g.small(self._tool_action("Callout", "callout", "callout"))
        stamp_action = self._tool_action("Stamp", "stamp", "stamp")
        g.small(stamp_action, menu=self._stamp_menu())
        g.small(self._tool_action("Attach file", "attach", "attach"))
        g = an.group("Draw")
        g.big(self._tool_action("Pen", "pen", "ink", "P"))
        g.small(self._tool_action("Rectangle", "rect", "rect"))
        g.small(self._tool_action("Ellipse", "ellipse", "ellipse"))
        g.small(self._tool_action("Line", "line", "line"))
        g.small(self._tool_action("Arrow", "arrow", "arrow"))
        g.small(self._tool_action("Polygon", "polygon", "polygon"))
        g.small(self._tool_action("Polyline", "polyline", "polyline"))
        g.small(self._tool_action("Cloud", "cloud", "cloud"))
        g.small(self._tool_action("Cloud box", "cloudrect", "cloudrect"))
        g.small(self._tool_action("Eraser", "eraser", "eraser", "E"))
        g = an.group("Measure")
        g.small(self._tool_action("Distance", "ruler", "distance"))
        g.small(self._tool_action("Perimeter", "perimeter", "perimeter"))
        g.small(self._tool_action("Area", "measurearea", "areameasure"))
        g.column()
        g.small(self._act("Scale…", "settings", self.measure_settings, tip="Units and drawing scale for measuring"))
        g = an.group("Style")
        self.color_btn = ColorButton(TOOL_COLORS["highlight"])
        self.color_btn.setToolTip("Colour of the current tool")
        self.color_btn.colorChanged.connect(self._color_changed)
        self.fill_btn = ColorButton(None, allow_none=True)
        self.fill_btn.setToolTip("Fill colour for shapes and text boxes")
        self.fill_btn.colorChanged.connect(lambda c: setattr(self, "_fill", c.name() if c.isValid() else None))
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.25, 20)
        self.width_spin.setSingleStep(0.5)
        self.width_spin.setValue(self._width)
        self.width_spin.setSuffix(" pt")
        self.width_spin.setToolTip("Line width")
        self.width_spin.valueChanged.connect(self._width_changed)
        for label, w in (("Colour", self.color_btn), ("Fill", self.fill_btn), ("Width", self.width_spin)):
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            lab = QLabel(label)
            lab.setFixedWidth(42)
            hl.addWidget(lab)
            hl.addWidget(w)
            g.widget(row)

        ed = r.page("Edit")
        g = ed.group("Text")
        g.big(self._tool_action("Edit text", "edittext", "edittext", "T"))
        g.big(self._tool_action("Add text", "text", "text"))
        g.big(self._act("Recognize text", "ocr", self.ocr_document,
                        tip="OCR: find the text in scanned pages and pictures so it can be searched, copied and edited"))
        g = ed.group("Insert")
        g.big(self._tool_action("Picture", "image", "image"))
        g.small(self._tool_action("Link", "link", "link"))
        sig_menu = QMenu(self)
        sig_menu.addAction(icons.icon("pen"), "Draw a new signature…", self._new_signature)
        sig_menu.addAction(icons.icon("trash"), "Forget the saved signature", lambda: settings.set("signature/png", ""))
        g.big(self._tool_action("Signature", "signature", "signature"), sig_menu)
        g = ed.group("Cover / remove")
        g.big(self._tool_action("White-out", "whiteout", "whiteout"))
        g.big(self._tool_action("Redact", "redact", "redact"))
        g = ed.group("History")
        self.a_undo = self._act("Undo", "undo", self.undo)
        self.a_redo = self._act("Redo", "redo", self.redo)
        g.big(self.a_undo)
        g.big(self.a_redo)
        g = ed.group("Forms")
        g.big(self._act("Fill form", "form", self._show_forms, tip="List the form fields to fill them in"))

        pg = r.page("Pages")
        g = pg.group("Rotate")
        g.big(self._act("Left", "rotccw", lambda: self._page_action("rotl", self._target_pages())))
        g.big(self._act("Right", "rotcw", lambda: self._page_action("rotr", self._target_pages())))
        g = pg.group("Organize")
        g.big(self._act("Delete", "trash", lambda: self._page_action("delete", self._target_pages())))
        g.small(self._act("Duplicate", "duplicate", lambda: self._page_action("duplicate", self._target_pages())))
        g.small(self._act("Blank page", "pageadd", lambda: self._page_action("blank", self._target_pages())))
        g.small(self._act("Move up", "up", lambda: self._move_pages(-1)))
        g.column()
        g.small(self._act("Insert file…", "open", lambda: self._page_action("insertfile", self._target_pages())))
        g.small(self._act("Extract…", "extract", lambda: self._page_action("extract", self._target_pages())))
        g.small(self._act("Move down", "down", lambda: self._move_pages(1)))
        g = pg.group("Page design")
        g.big(self._act("Header && footer", "headerfooter", self.header_footer,
                        tip="Add headers and footers: page numbers, dates, Bates numbers"))
        g.big(self._act("Watermark", "watermark", self.watermark, tip="Add a text or picture watermark"))
        g.small(self._tool_action("Crop", "crop", "crop"))
        g.small(self._act("Crop margins…", "crop", self.crop_pages, tip="Crop pages by margins"))
        g.small(self._act("Remove crop", "fitpage", self.remove_crop, tip="Show the whole page again"))
        g = pg.group("Bookmarks")
        g.big(self._act("Add bookmark", "bookmark", self._add_bookmark))
        lbl = QLabel("Select pages in the\nPages panel, or drag\nthumbnails to reorder.")
        lbl.setObjectName("muted")
        g.widget(lbl, small=False)

        dc = r.page("Document")
        g = dc.group("Protect")
        g.big(self._act("Password security", "shield", self.security,
                        tip="Require a password to open the file, or restrict printing, copying and editing"))
        g = dc.group("Content")
        g.big(self._act("Flatten", "flatten", self.flatten,
                        tip="Make comments and form fields part of the page so they cannot be changed"))
        g.big(self._act("Attachments", "attach", self.show_attachments, tip="Files embedded in this PDF"))
        g.big(self._act("Properties", "info", self.edit_properties, tip="Title, author, subject and keywords"))
        g = dc.group("Scans")
        g.big(self._act("Recognize text", "ocr", self.ocr_document,
                        tip="OCR: find the text in scanned pages and pictures so it can be searched, copied and edited"))

    # ------------------------------------------------------------- toolbar state
    def set_tool(self, tool: str) -> None:
        if tool not in VIEW_TOOLS and not self.editable:
            tool = "select"
        a = self._tool_actions.get(tool)
        if a and not a.isChecked():
            a.setChecked(True)
        self.canvas.set_tool(tool)
        if tool in TOOL_COLORS and hasattr(self, "color_btn"):
            self.color_btn.blockSignals(True)
            self.color_btn.set_color(self._tool_color(tool))
            self.color_btn.blockSignals(False)
        self.statusMessage.emit(TOOL_HINTS.get(tool, ""))
        self.canvas.setFocus()

    def _tool_done(self, tool: str) -> None:
        if tool in ONE_SHOT_TOOLS:
            self.set_tool("select")

    def _tool_color(self, tool: str) -> str:
        return settings.get(f"annot/color/{tool}", TOOL_COLORS.get(tool, "#e5484d")) or TOOL_COLORS.get(tool, "#e5484d")

    def _color_changed(self, c):
        tool = self.canvas.tool
        if c.isValid() and tool in TOOL_COLORS:
            settings.set(f"annot/color/{tool}", c.name())

    def _width_changed(self, v):
        self._width = v
        settings.set("annot/width", v)

    def _toggle_two(self, on):
        self.canvas.set_two_page(on)

    def _toggle_night(self, on):
        self.canvas.night = on
        self.canvas.viewport().update()

    def toggle_sidebar(self):
        vis = not self.sidebar.isVisible()
        self.sidebar.setVisible(vis)
        settings.set("view/sidebar", vis)

    def _escape(self):
        if self.find_bar.isVisible() and self.find_bar.edit.hasFocus():
            self.hide_find()
            return
        self.canvas.clear_selection()
        if self.canvas.selected_annot:
            self.canvas.selected_annot = None
            self.canvas.viewport().update()
        if self.canvas.tool != "select":
            self.set_tool("select")

    def _on_page_changed(self, page: int):
        self._update_page_label()
        self.sidebar.thumbs.set_current(page)
        self._scan_hint(page)

    def _scan_hint(self, page: int) -> None:
        """Point out OCR once for a page that is a picture without any text."""
        if self.kind != "pdf" or page in self._hinted:
            return
        self._hinted.add(page)
        try:
            if not self._words(page) and self.doc[page].get_images():
                self.statusMessage.emit("This page is a picture without text. Edit → Recognize text (OCR) makes it "
                                        "searchable, and Edit text changes the words in it.")
        except Exception:
            pass

    def _update_page_label(self):
        n = self.page_count
        self.page_spin.blockSignals(True)
        self.page_spin.setRange(1, max(1, n))
        self.page_spin.setValue(self.canvas.current_page + 1)
        self.page_spin.blockSignals(False)
        self.page_total.setText(f"/ {n}")

    def _on_zoom_changed(self, z: float):
        if not self.zoom_combo.lineEdit().hasFocus():
            self.zoom_combo.setEditText(f"{round(z * 100)}%")

    def _zoom_text(self, text: str):
        t = text.strip().lower()
        if t.startswith("fit w"):
            self.canvas.set_fit("width")
        elif t.startswith("fit p"):
            self.canvas.set_fit("page")
        else:
            try:
                self.canvas.set_zoom(float(t.rstrip("%").strip()) / 100.0)
            except ValueError:
                pass
        self.canvas.setFocus()

    def _update_undo_actions(self):
        if hasattr(self, "a_undo"):
            self.a_undo.setEnabled(bool(self._undo))
            self.a_redo.setEnabled(bool(self._redo))

    # ------------------------------------------------------------ providers
    def _words(self, page: int):
        if self.kind != "pdf":
            return self.backend.words(page)
        pid = self.src.page_id(page)
        hit = self._wcache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        words = self.backend.words(page)
        if self._rot(page):
            words = [(*self._disp_rect(page, w), *w[4:]) for w in words]
        self._wcache[page] = (pid, words)
        if len(self._wcache) > 64:
            self._wcache.pop(next(iter(self._wcache)))
        return words

    def _annots_on(self, page: int) -> list:
        pid = self.src.page_id(page)
        hit = self._acache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        out = []
        try:
            for a in self.doc[page].annots():
                t = a.type[1]
                if t in ("Popup", "Link"):
                    continue
                out.append((a.xref, self._disp_rect(page, a.rect), t))
        except Exception:
            pass
        self._acache[page] = (pid, out)
        return out

    def _widgets_on(self, page: int) -> list:
        if not self.doc.is_form_pdf:
            return []
        pid = self.src.page_id(page)
        hit = self._widget_cache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        out = []
        try:
            for w in self.doc[page].widgets():
                out.append((w.xref, self._disp_rect(page, w.rect)))
        except Exception:
            pass
        self._widget_cache[page] = (pid, out)
        return out

    def _annot_hit(self, page, x, y, include_markup=False):
        for xref, r, t in reversed(self._annots_on(page)):
            if t in MARKUP_TYPES and not include_markup:
                continue
            if r[0] - 2 <= x <= r[2] + 2 and r[1] - 2 <= y <= r[3] + 2:
                return xref, r
        if not include_markup:
            for xref, r in self._widgets_on(page):
                if r[0] <= x <= r[2] and r[1] <= y <= r[3]:
                    return xref, r
        return None

    def _links(self, page: int):
        pid = self.src.page_id(page)
        hit = self._lcache.get(page)
        if hit and hit[0] == pid:
            return hit[1]
        out = []
        try:
            for ln in self.doc[page].get_links():
                d = {"from": self._disp_rect(page, ln["from"]), "kind": ln.get("kind"), "page": ln.get("page", -1),
                     "uri": ln.get("uri"), "file": ln.get("file")}
                to = ln.get("to")
                d["y"] = to.y if to is not None and hasattr(to, "y") else None
                out.append(d)
        except Exception:
            pass
        self._lcache[page] = (pid, out)
        return out

    # ------------------------------------------------------------ editing core
    def _ensure_editable(self) -> bool:
        if self.kind != "pdf":
            r = QMessageBox.question(self, "DjVu is read-only",
                                     "DjVu files cannot be edited directly.\n\nConvert this document to a PDF "
                                     "(with a searchable text layer) and open it in a new tab?")
            if r == QMessageBox.StandardButton.Yes:
                self.edit_as_pdf()
            return False
        if not self.doc.is_pdf:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                fitz = fz()
                old = self.doc
                new = fitz.open("pdf", old.convert_to_pdf())
                try:
                    toc = old.get_toc()
                    if toc:
                        new.set_toc(toc)
                except Exception:
                    pass
                self._swap_doc(new)
                self.suggested_name = os.path.splitext(os.path.basename(self.path or "Untitled"))[0] + ".pdf"
                self.path = None
                self._doc_from_file = False
                self.src.touch_layout()
                self.canvas.refresh()
                self.sidebar.thumbs.rebuild()
                self.titleChanged.emit()
            finally:
                QApplication.restoreOverrideCursor()
        return True

    def _snapshot(self) -> bytes:
        data = self.doc.tobytes(encryption=fz().PDF_ENCRYPT_KEEP)
        self._snap_size = len(data)
        return data

    def _open_bytes(self, data: bytes):
        new = fz().open("pdf", data)
        if new.needs_pass and self.password:
            new.authenticate(self.password)
        return new

    def _swap_doc(self, new) -> None:
        old = self.backend.doc
        self.backend.doc = new
        self.backend.drop_cache()
        self._acache.clear()
        self._lcache.clear()
        self._widget_cache.clear()
        self._rcache.clear()
        if old is not new:
            try:
                old.close()
            except Exception:
                pass

    def _edit(self, fn, pages=(), layout=False):
        """Run fn(doc) as one undoable edit. pages: touched page numbers (or a callable of the result)."""
        if not self._ensure_editable():
            return None
        try:
            snap = self._snapshot()
        except Exception as e:
            QMessageBox.warning(self, "Edit", f"The document cannot be edited: {e}")
            return None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = fn(self.doc)
        except Exception as e:
            traceback.print_exc()
            QApplication.restoreOverrideCursor()
            try:
                self._swap_doc(self._open_bytes(snap))
                self.src.touch_layout()
                self.canvas.refresh()
            except Exception:
                pass
            QMessageBox.warning(self, "Edit failed", str(e) or e.__class__.__name__)
            return None
        QApplication.restoreOverrideCursor()
        touched = list(pages(result) if callable(pages) else pages)
        self._undo.append((snap, touched, layout))
        total = 0
        for i in range(len(self._undo) - 1, -1, -1):
            total += len(self._undo[i][0])
            if total > UNDO_LIMIT_BYTES or len(self._undo) - i > 60:
                del self._undo[:i]
                break
        self._redo.clear()
        self._after_edit(touched, layout)
        return result

    def _after_edit(self, pages, layout) -> None:
        if layout:
            self.src.touch_layout()
            self._wcache.clear()
            self._acache.clear()
            self._lcache.clear()
            self._widget_cache.clear()
            self._rcache.clear()
            self.sidebar.thumbs.rebuild()
            self._reload_toc()
            self._hits.clear()
            self._hit_order = []
            self._hit_cur = None
            self.canvas.set_search_hits({})
        else:
            for p in pages:
                if 0 <= p < self.page_count:
                    self.src.touch_page(p)
        self.canvas.refresh()
        self.sidebar.thumbs.viewport().update()
        self._annots_dirty = self._forms_dirty = self._attach_dirty = True
        self._list_timer.start()
        self.set_modified(True)
        self._sync_timer.start()
        self._update_undo_actions()
        self._update_page_label()

    def undo(self) -> None:
        if not self._undo:
            return
        data, pages, layout = self._undo.pop()
        try:
            self._redo.append((self._snapshot(), pages, layout))
            self._swap_doc(self._open_bytes(data))
        except Exception as e:
            QMessageBox.warning(self, "Undo", str(e))
            return
        self._doc_from_file = False
        self._after_edit(pages, layout)
        self.statusMessage.emit("Undone")

    def redo(self) -> None:
        if not self._redo:
            return
        data, pages, layout = self._redo.pop()
        try:
            self._undo.append((self._snapshot(), pages, layout))
            self._swap_doc(self._open_bytes(data))
        except Exception as e:
            QMessageBox.warning(self, "Redo", str(e))
            return
        self._doc_from_file = False
        self._after_edit(pages, layout)
        self.statusMessage.emit("Redone")

    def _sync_now(self) -> None:
        """Write the edited document to a temp file so the render workers can use it."""
        if self.kind != "pdf" or not self.src.dirty or not self.doc.is_pdf:
            return
        if self._snap_size > SYNC_LIMIT_BYTES:
            return  # too big to rewrite often: edited pages keep rendering in this process
        path = os.path.join(temp_dir(), f"sync-{os.getpid()}-{self.src.id}-{self._sync_n}.pdf")
        self._sync_n += 1
        try:
            self.doc.save(path, garbage=0, encryption=fz().PDF_ENCRYPT_KEEP)
        except Exception:
            traceback.print_exc()
            return
        self.src.mark_synced(path)
        self._sync_files.append(path)
        while len(self._sync_files) > 3:
            old = self._sync_files.pop(0)
            try:
                os.remove(old)
            except OSError:
                pass  # still open in a worker; removed when the app exits

    # ------------------------------------------------------------------ save
    def save_as(self) -> bool:
        if self.kind == "djvu":
            path = save_file_dialog(self, "Save a copy", self.path or "document.djvu", "DjVu document (*.djvu)")
            if path and os.path.abspath(path) != os.path.abspath(self.path):
                shutil.copyfile(self.path, path)
                self.statusMessage.emit(f"Saved a copy to {path}")
            return bool(path)
        return super().save_as()

    def save(self) -> bool:
        if self.kind == "djvu":
            return True
        if not self.path or not self.doc.is_pdf or not self.path.lower().endswith(".pdf"):
            return self.save_as()
        return self.save_to(self.path)

    def save_to(self, path: str) -> bool:
        if self.kind != "pdf":
            return False
        if not self._ensure_editable():
            return False
        fitz = fz()
        enc = self._encryption_kw()
        keep = {"encryption": fitz.PDF_ENCRYPT_KEEP} if enc is None else enc
        same = bool(self.path) and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(self.path))
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if same and enc is None and self._doc_from_file and self.doc.can_save_incrementally():
                self.doc.save(path, incremental=True, encryption=fitz.PDF_ENCRYPT_KEEP)
            elif same:
                tmp = path + ".alh-tmp"
                self.doc.save(tmp, garbage=3, deflate=True, **keep)
                self.doc.close()
                try:
                    try:
                        os.replace(tmp, path)
                    except PermissionError:
                        self.service.restart_pool()  # workers may hold the old file open
                        os.replace(tmp, path)
                except Exception:
                    self._security_saved()
                    self.backend.doc = fitz.open(tmp)  # keep working from the written copy
                    if self.backend.doc.needs_pass and self.password:
                        self.backend.doc.authenticate(self.password)
                    self.backend.drop_cache()
                    raise
                self._security_saved()
                self._reopen(path)
            else:
                self.doc.save(path, garbage=3, deflate=True, **keep)
                self._security_saved()
                self._reopen(path)
            self.src.mark_synced(path)
        except Exception as e:
            QApplication.restoreOverrideCursor()
            traceback.print_exc()
            QMessageBox.critical(self, "Save", f"Could not save the file:\n{e}")
            return False
        QApplication.restoreOverrideCursor()
        self.path = path
        self.suggested_name = os.path.basename(path)
        self.set_modified(False)
        self.titleChanged.emit()
        self.statusMessage.emit(f"Saved {os.path.basename(path)}")
        return True

    def _reopen(self, path: str) -> None:
        fitz = fz()
        new = fitz.open(path)
        if self.password and (new.needs_pass or new.is_encrypted or (new.metadata or {}).get("encryption")):
            new.authenticate(self.password)   # the owner password also lifts the restrictions
        old = self.backend.doc
        self.backend.doc = new
        self.backend.drop_cache()
        self._acache.clear()
        self._lcache.clear()
        self._widget_cache.clear()
        self._rcache.clear()
        try:
            if not old.is_closed:
                old.close()
        except Exception:
            pass
        self._doc_from_file = True

    # ------------------------------------------------------------- annotations
    def _style(self, annot, tool: str, fill: bool = False) -> None:
        col = rgb(self._tool_color(tool))
        try:
            if fill and self._fill:
                annot.set_colors(stroke=col, fill=rgb(self._fill))
            else:
                annot.set_colors(stroke=col)
        except Exception:
            pass
        if tool not in MARKUP_TOOLS and tool not in ("note",):
            try:
                annot.set_border(width=self._width)
            except Exception:
                pass
        annot.set_info(title=self.author)
        annot.update()

    def _on_shape(self, tool: str, page: int, geom) -> None:
        """geom arrives in display space (the page as shown)."""
        fitz = fz()
        if tool == "area":
            self._area_menu(page, geom)
            return
        if tool == "callout":
            self._add_callout(page, *geom)
            return self._tool_done(tool)
        if tool == "distance":
            self._add_distance(page, *geom)
            return
        if tool == "crop":
            self._crop_from_rect(page, geom)
            return self._tool_done(tool)
        if tool == "link":
            self._add_link(page, geom)
            return self._tool_done(tool)
        if tool == "stamp":
            self._place_stamp(page, geom)
            return self._tool_done(tool)
        if tool in ("line", "arrow"):
            p1, p2 = (self._unrot_pt(page, *pt) for pt in geom)

            def fn(d):
                a = d[page].add_line_annot(p1, p2)
                if tool == "arrow":
                    a.set_line_ends(fitz.PDF_ANNOT_LE_NONE, fitz.PDF_ANNOT_LE_CLOSED_ARROW)
                    c = rgb(self._tool_color(tool))
                    a.set_colors(stroke=c, fill=c)
                    a.set_border(width=self._width)
                    a.set_info(title=self.author)
                    a.update()
                else:
                    self._style(a, tool)
            self._edit(fn, [page])
            return
        D = fitz.Rect(*geom)
        R = self._unrot_rect(page, D)
        rot = self._page_rot(page)
        if tool in ("rect", "ellipse", "cloudrect"):
            def fn(d):
                pg = d[page]
                a = pg.add_circle_annot(R) if tool == "ellipse" else pg.add_rect_annot(R)
                self._style(a, tool, fill=True)
                if tool == "cloudrect":
                    a.set_border(width=self._width, clouds=1)
                    a.update()
            self._edit(fn, [page])
        elif tool == "textbox":
            dlg = TextInputDialog("Text box", "", float(settings.get("annot/font_size", 12) or 12),
                                  self._tool_color("textbox"), True, self)
            if not dlg.exec():
                return self._tool_done(tool)
            text, size, color, bold = dlg.values()
            if not text.strip():
                return self._tool_done(tool)
            settings.set("annot/font_size", size)
            width = max(D.width, 40)
            cpl = max(1, int(width / (size * 0.5)))
            lines = sum(max(1, math.ceil(len(t) / cpl)) for t in text.split("\n"))
            D.y1 = max(D.y1, D.y0 + lines * size * 1.35 + 8)
            R = self._unrot_rect(page, D)

            def fn(d):
                a = d[page].add_freetext_annot(R, text, fontsize=size, text_color=rgb(color),
                                               fill_color=rgb(self._fill) if self._fill else None,
                                               fontname="Helvetica-Bold" if bold else "Helvetica",
                                               align=2 if is_rtl(text) else 0, rotate=rot)
                a.set_info(title=self.author)
                a.update()
            self._edit(fn, [page])
        elif tool == "image":
            path, _ = QFileDialog.getOpenFileName(self, "Insert picture", "",
                                                  "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp)")
            if path:
                self._edit(lambda d: d[page].insert_image(R, filename=path, keep_proportion=True, rotate=rot), [page])
        elif tool == "signature":
            png = self._signature_png()
            if png:
                self._edit(lambda d: d[page].insert_image(R, stream=png, keep_proportion=True, rotate=rot), [page])
        elif tool == "whiteout":
            self._edit(lambda d: d[page].draw_rect(R, color=None, fill=(1, 1, 1), width=0, overlay=True), [page])
        elif tool == "redact":
            r = QMessageBox.question(self, "Redact", "Permanently remove the text, pictures and drawings in this "
                                     "area?\n(You can still undo before saving.)")
            if r == QMessageBox.StandardButton.Yes:
                def fn(d):
                    pg = d[page]
                    pg.add_redact_annot(R, fill=(0, 0, 0))
                    pg.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
                self._edit(fn, [page])
        self._tool_done(tool)

    def _on_ink(self, page: int, strokes) -> None:
        strokes = [[self._unrot_pt(page, *pt) for pt in stroke] for stroke in strokes]
        self._edit(lambda d: self._style(d[page].add_ink_annot(strokes), "ink"), [page])

    def _on_markup(self, tool: str, page: int, rects) -> None:
        if not rects:
            return
        quads = [self._unrot_rect(page, r) for r in rects]

        def fn(d):
            pg = d[page]
            add = {"highlight": pg.add_highlight_annot, "underline": pg.add_underline_annot,
                   "strike": pg.add_strikeout_annot, "squiggly": pg.add_squiggly_annot}[tool]
            self._style(add(quads=quads), tool)
        self._edit(fn, [page])

    def _on_click(self, tool: str, page: int, x: float, y: float) -> None:
        if tool == "note":
            dlg = TextInputDialog("Note", "", show_style=False, parent=self)
            if dlg.exec():
                text = dlg.values()[0]
                if text.strip():
                    pt = self._unrot_pt(page, x, y)

                    def fn(d):
                        a = d[page].add_text_annot(pt, text, icon="Comment")
                        a.set_colors(stroke=rgb(self._tool_color("note")))
                        a.set_info(title=self.author)
                        a.update()
                    self._edit(fn, [page])
        elif tool == "text":
            self._add_text_at(page, x, y)
        elif tool == "edittext":
            self._edit_text_at(page, x, y)
        elif tool == "attach":
            self._attach_file_annot(page, x, y)
        elif tool == "eraser":
            hit = self._annot_hit(page, x, y, include_markup=True)
            if hit:
                self._delete_annot(page, hit[0])
            else:
                self.statusMessage.emit("No annotation here.")
        self._tool_done(tool)

    def _add_text_at(self, page, x, y, initial: str = "") -> None:
        dlg = TextInputDialog("Add text", initial, float(settings.get("annot/text_size", 12) or 12),
                              self._tool_color("text"), True, self)
        if not dlg.exec():
            return
        text, size, color, bold = dlg.values()
        if not text.strip():
            return
        settings.set("annot/text_size", size)
        settings.set("annot/color/text", color)
        fitz = fz()
        W, H = self.src.sizes[page]

        rect = self._unrot_rect(page, fitz.Rect(x, y - size * 0.25, max(x + 40, W - 24), H - 8))
        rot = self._page_rot(page)

        def fn(d):
            insert_text_box(d[page], rect, text, size, color, bold, shrink=False, rotate=rot)
        self._edit(fn, [page])

    def _text_block_at(self, page, x, y):
        """The text block at (x, y) in unrotated page space."""
        fitz = fz()
        d = self.doc[page].get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
        best, best_area = None, None
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            x0, y0, x1, y1 = b["bbox"]
            if x0 - 2 <= x <= x1 + 2 and y0 - 2 <= y <= y1 + 2:
                area = (x1 - x0) * (y1 - y0)
                if best_area is None or area < best_area:
                    best, best_area = b, area
        return best

    def _edit_text_at(self, page, x, y) -> None:
        from ..core.pdf_translate import _block_style, _block_text
        block = self._text_block_at(page, *self._unrot_pt(page, x, y))
        if block is None or self._block_hidden(block):
            self._edit_scanned_text(page, x, y, block)   # text inside a picture or behind a scan
            return
        old_text = _block_text(block)
        size, color, bold = _block_style(block)
        fontname = ""
        for ln in block["lines"]:
            for s in ln["spans"]:
                if s["text"].strip():
                    fontname = s.get("font", "")
                    break
            if fontname:
                break
        family = font_family(fontname)
        dlg = TextInputDialog("Edit text", old_text, round(size, 1), color, True, self, bold, family=family)
        if not dlg.exec():
            return
        text, new_size, new_color, new_bold = dlg.values()
        new_family = dlg.family(family)
        if (text == old_text and new_size == round(size, 1) and new_color == color and new_bold == bold
                and new_family == family):
            return
        family = new_family
        fitz = fz()
        bbox = fitz.Rect(block["bbox"])
        disp = fitz.Rect(self._disp_rect(page, bbox))
        W_, H_ = self.src.sizes[page]

        def fn(d):
            pg = d[page]
            rot = pg.rotation
            pg.add_redact_annot(bbox + (0.3, 0.3, -0.3, -0.3), fill=False)
            kw = {}
            if hasattr(fitz, "PDF_REDACT_IMAGE_NONE"):
                kw["images"] = fitz.PDF_REDACT_IMAGE_NONE
            if hasattr(fitz, "PDF_REDACT_LINE_ART_NONE"):
                kw["graphics"] = fitz.PDF_REDACT_LINE_ART_NONE
            pg.apply_redactions(**kw)
            if text.strip():
                target = fitz.Rect(disp.x0, disp.y0, max(disp.x1, disp.x0 + 20), disp.y1)
                spare, _scale = insert_text_box(pg, self._unrot_rect(page, target), text, new_size, new_color,
                                                new_bold, family, shrink=False, rotate=rot)
                if spare < 0:  # longer text: allow growing downwards, then shrink if still needed
                    grow = fitz.Rect(target.x0, target.y0, target.x1, min(H_ - 8, target.y1 + (target.height + 20) * 2))
                    insert_text_box(pg, self._unrot_rect(page, grow), text, new_size, new_color, new_bold, family,
                                    shrink=True, rotate=rot)
        self._edit(fn, [page])

    def _annot_info(self, page, xref) -> dict | None:
        try:
            pg = self.doc[page]   # the page must outlive the annotation object
            a = pg.load_annot(xref)
        except Exception:
            return None
        if a is None:
            return None
        colors = a.colors or {}
        info = a.info or {}
        border = a.border or {}
        op = a.opacity
        return {"type": a.type[1], "stroke": to_hex(colors.get("stroke")), "fill": to_hex(colors.get("fill")),
                "width": float(border.get("width") or 1.0) if (border.get("width") or 0) >= 0 else 1.0,
                "opacity": op if op is not None and 0 <= op <= 1 else 1.0,
                "content": info.get("content", ""), "author": info.get("title", "")}

    def _on_annot_selected(self, sel) -> None:
        if not sel:
            return
        page, xref = sel
        if any(w[0] == xref for w in self._widgets_on(page)):
            self.canvas._annot_drag = None
            self.canvas.selected_annot = None
            self.canvas.viewport().update()
            QTimer.singleShot(0, lambda: self._edit_field({"page": page, "xref": xref}))
            return
        info = self._annot_info(page, xref)
        if info:
            txt = f"{info['type']}"
            if info["author"]:
                txt += f" by {info['author']}"
            if info["content"]:
                txt += f": {info['content'][:80]}"
            self.statusMessage.emit(txt + "   (Delete to remove, double-click to edit)")

    def _on_annot_moved(self, page, xref, dx, dy) -> None:
        if any(w[0] == xref for w in self._widgets_on(page)):
            return
        fitz = fz()
        dx, dy = self._unrot_vec(page, dx, dy)

        def shift(pg, a):
            t = a.type[1]
            if t in MARKUP_TYPES:
                return a.xref, tuple(a.rect)
            if t in VERTEX_TYPES:
                return self._recreate_shifted(pg, a, dx, dy)
            if t == "FreeText":
                try:
                    cl = pg.parent.xref_get_key(a.xref, "CL")
                    if cl[0] == "array":
                        nums = [float(v) for v in cl[1].strip("[]").split()]
                        # the callout line is stored in PDF space, where y grows upwards
                        moved = [v + (dx if i % 2 == 0 else -dy) for i, v in enumerate(nums)]
                        pg.parent.xref_set_key(a.xref, "CL", "[" + " ".join(f"{v:g}" for v in moved) + "]")
                except Exception:
                    pass
            r = a.rect
            a.set_rect(fitz.Rect(r.x0 + dx, r.y0 + dy, r.x1 + dx, r.y1 + dy))
            if t in ("FreeText", "Square", "Circle", "Stamp"):
                a.update()
            return a.xref, tuple(a.rect)

        def fn(d):
            pg = d[page]
            children = self._group_children(d, pg, xref)
            moved_children = []
            for cx in children:   # detach first: deleting the parent (vertex shapes) would take them along
                d.xref_set_key(cx, "IRT", "null")
            res = shift(pg, pg.load_annot(xref))
            for cx in children:
                c = pg.load_annot(cx)
                nx, _r = shift(pg, c)
                d.xref_set_key(nx, "IRT", f"{res[0]} 0 R")
                moved_children.append(nx)
            if moved_children:
                self._raise_annots(d, pg, moved_children)   # labels stay above a re-created shape
            return res
        res = self._edit(fn, [page])
        if res:
            self.canvas.selected_annot = (page, res[0], self._disp_rect(page, res[1]))
            self.canvas.viewport().update()

    @staticmethod
    def _recreate_shifted(pg, a, dx, dy):
        t = a.type[1]
        info, colors, border, opacity = a.info, a.colors or {}, a.border or {}, a.opacity
        try:
            ends = a.line_ends
        except Exception:
            ends = None
        verts = a.vertices

        def sh(p):
            return (p[0] + dx, p[1] + dy)
        pg.delete_annot(a)
        if t == "Line":
            n = pg.add_line_annot(sh(verts[0]), sh(verts[1]))
        elif t == "Ink":
            n = pg.add_ink_annot([[sh(p) for p in stroke] for stroke in verts])
        elif t == "PolyLine":
            n = pg.add_polyline_annot([sh(p) for p in verts])
        else:
            n = pg.add_polygon_annot([sh(p) for p in verts])
        try:
            n.set_colors(stroke=colors.get("stroke") or None, fill=colors.get("fill") or None)
        except Exception:
            n.set_colors(stroke=colors.get("stroke") or None)
        if border.get("width") is not None and border.get("width") >= 0:
            n.set_border(width=border["width"], dashes=border.get("dashes") or None)
        if ends and any(ends):
            n.set_line_ends(*ends)
        if opacity is not None and 0 <= opacity < 1:
            n.set_opacity(opacity)
        if info:
            n.set_info(info)
        n.update()
        return n.xref, tuple(n.rect)

    def _on_annot_activated(self, page, xref) -> None:
        if any(w[0] == xref for w in self._widgets_on(page)):
            return
        if self._file_annot_activated(page, xref):
            return
        info = self._annot_info(page, xref)
        if not info:
            return
        if info["type"] == "FreeText":
            dlg = TextInputDialog("Edit text box", info["content"], 12, info["stroke"] or "#000000", False, self)
            if dlg.exec():
                text = dlg.values()[0]

                def fn(d):
                    pg = d[page]
                    an = pg.load_annot(xref)
                    an.set_info(content=text)
                    an.update()
                self._edit(fn, [page])
            return
        dlg = AnnotPropsDialog(info, self)
        if not dlg.exec():
            return
        v = dlg.values()

        def fn(d):
            pg = d[page]
            an = pg.load_annot(xref)
            try:
                an.set_colors(stroke=rgb(v["stroke"]), fill=rgb(v["fill"]))
            except Exception:
                an.set_colors(stroke=rgb(v["stroke"]))
            try:
                an.set_border(width=v["width"])
            except Exception:
                pass
            an.set_opacity(v["opacity"])
            an.set_info(content=v["content"], title=v["author"])
            an.update()
        self._edit(fn, [page])

    def _delete_annot(self, page, xref) -> None:
        def fn(d):
            pg = d[page]
            for cx in self._group_children(d, pg, xref):
                pg.delete_annot(pg.load_annot(cx))
            pg.delete_annot(pg.load_annot(xref))
        self._edit(fn, [page])
        if self.canvas.selected_annot and self.canvas.selected_annot[1] == xref:
            self.canvas.selected_annot = None
            self.canvas.viewport().update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.editable:
            if self.sidebar.thumbs.hasFocus():
                pages = self.sidebar.thumbs.selected_pages()
                if pages:
                    self._page_action("delete", pages)
                    return
            if self.canvas.selected_annot:
                page, xref, _r = self.canvas.selected_annot
                self._delete_annot(page, xref)
                return
        super().keyPressEvent(e)

    # ------------------------------------------------------------- signatures
    def _signature_png(self) -> bytes | None:
        saved = settings.get("signature/png", "")
        if saved:
            try:
                return base64.b64decode(saved)
            except Exception:
                pass
        return self._new_signature(insert=False)

    def _new_signature(self, insert: bool = True):
        dlg = SignatureDialog(self)
        if not dlg.exec():
            return None
        png = dlg.png()
        if png and dlg.remember.isChecked():
            settings.set("signature/png", base64.b64encode(png).decode())
        if insert and png:
            self.set_tool("signature")
        return png

    # ------------------------------------------------------------- context menu
    def _on_context_menu(self, gpos, hit) -> None:
        m = QMenu(self)
        sel = self.canvas.selected_text()
        if sel:
            m.addAction(icons.icon("copy"), "Copy", self.copy)
            m.addAction(icons.icon("translate"), "Translate", self._translate_selection)
            if self.editable:
                page, rects = self.canvas._sel_page, self.canvas.selection_rects()
                sub = m.addMenu(icons.icon("highlight"), "Mark up")
                for tool, label, ic in (("highlight", "Highlight", "highlight"), ("underline", "Underline", "underline"),
                                        ("strike", "Strike out", "strike"), ("squiggly", "Squiggly", "sline")):
                    sub.addAction(icons.icon(ic), label,
                                  lambda t=tool, p=page, r=rects: (self.canvas.clear_selection(), self._on_markup(t, p, r)))
            m.addSeparator()
        m.addAction(icons.icon("select"), "Select all on page", self.canvas.select_all_on_page)
        if hit:
            page, x, y = hit
            if self.editable:
                ah = self._annot_hit(page, x, y, include_markup=True)
                if ah:
                    m.addSeparator()
                    m.addAction(icons.icon("settings"), "Annotation properties…",
                                lambda: self._on_annot_activated(page, ah[0]))
                    m.addAction(icons.icon("trash"), "Delete annotation", lambda: self._delete_annot(page, ah[0]))
                m.addSeparator()
                m.addAction(icons.icon("note"), "Add note here", lambda: self._on_click("note", page, x, y))
                m.addAction(icons.icon("text"), "Add text here", lambda: self._add_text_at(page, x, y))
                m.addAction(icons.icon("edittext"), "Edit text here", lambda: self._edit_text_at(page, x, y))
                if not self._words(page):
                    m.addAction(icons.icon("ocr"), "Recognize text (OCR)…", self.ocr_document)
            m.addSeparator()
            m.addAction(icons.icon("image"), "Copy page as image", lambda: self._copy_page_image(page))
            if self.editable:
                m.addAction(icons.icon("rotcw"), "Rotate page", lambda: self._page_action("rotr", [page]))
                m.addAction(icons.icon("trash"), "Delete page", lambda: self._page_action("delete", [page]))
        m.exec(gpos)

    def _copy_page_image(self, page: int) -> None:
        img = self.service.render_now(self.src, page, 2.0)
        QGuiApplication.clipboard().setImage(img)
        self.statusMessage.emit(f"Page {page + 1} copied as an image")

    def _area_menu(self, page: int, rect) -> None:
        self._area = (page, tuple(rect))
        words = [w for w in self._words(page) if w[0] < rect[2] and w[2] > rect[0] and w[1] < rect[3] and w[3] > rect[1]
                 and (w[0] + w[2]) / 2 >= rect[0] and (w[0] + w[2]) / 2 <= rect[2]]
        text = self._words_text(words)
        m = QMenu(self)
        m.addAction(icons.icon("image"), "Copy as image", lambda: self._area_image(page, rect, copy=True))
        m.addAction(icons.icon("save"), "Save as image…", lambda: self._area_image(page, rect, copy=False))
        a = m.addAction(icons.icon("copy"), "Copy text", lambda: QGuiApplication.clipboard().setText(text))
        a.setEnabled(bool(text))
        a = m.addAction(icons.icon("translate"), "Translate text",
                        lambda: (self.selectionTextChanged.emit(text), self.translatorRequested.emit()))
        a.setEnabled(bool(text))
        if self.editable:
            m.addSeparator()
            m.addAction(icons.icon("whiteout"), "White-out area",
                        lambda: self._on_shape("whiteout", page, rect))
            m.addAction(icons.icon("redact"), "Redact area", lambda: self._on_shape("redact", page, rect))
        self._tool_done("area")
        from PySide6.QtGui import QCursor
        m.exec(QCursor.pos())

    @staticmethod
    def _words_text(words) -> str:
        out, last = [], None
        for w in words:
            key = (w[5], w[6]) if len(w) > 6 else None
            if last is not None:
                out.append(" " if key == last else "\n")
            out.append(w[4])
            last = key
        return "".join(out)

    def _area_image(self, page, rect, copy=True) -> None:
        zoom = 3.0
        clip = (rect[0] * zoom, rect[1] * zoom, rect[2] * zoom, rect[3] * zoom)
        try:
            w, h, stride, data = self.backend.render(page, zoom, 0, clip)
            img = to_qimage(w, h, stride, data)
        except Exception as e:
            QMessageBox.warning(self, "Image", str(e))
            return
        if copy:
            QGuiApplication.clipboard().setImage(img)
            self.statusMessage.emit("Area copied as an image")
            return
        path = save_file_dialog(self, "Save image", os.path.splitext(self.title())[0] + f"_p{page + 1}.png",
                                "PNG image (*.png);;JPEG image (*.jpg)")
        if path:
            img.save(path)

    def _on_link(self, ln: dict) -> None:
        fitz = fz()
        kind = ln.get("kind")
        if kind in (fitz.LINK_GOTO, fitz.LINK_NAMED) and ln.get("page", -1) >= 0:
            self.canvas.go_to_page(ln["page"], y_pt=ln.get("y"))
        elif kind == fitz.LINK_URI and ln.get("uri"):
            uri = ln["uri"]
            if uri.lower().startswith(("http://", "https://", "mailto:")):
                QDesktopServices.openUrl(QUrl(uri))
            else:
                r = QMessageBox.question(self, "Open link", f"Open this link?\n\n{uri}")
                if r == QMessageBox.StandardButton.Yes:
                    QDesktopServices.openUrl(QUrl(uri))
        elif kind in (fitz.LINK_GOTOR, fitz.LINK_LAUNCH) and ln.get("file"):
            f = ln["file"]
            if not os.path.isabs(f) and self.path:
                f = os.path.join(os.path.dirname(self.path), f)
            if os.path.exists(f) and kind_for_path(f):
                self.openRequested.emit(f)
            else:
                QMessageBox.information(self, "Link", f"This link points to a file:\n{f}")

    # ---------------------------------------------------------------- pages
    def _target_pages(self) -> list[int]:
        sel = self.sidebar.thumbs.selected_pages() if self.sidebar.isVisible() else []
        return sel or [self.canvas.current_page]

    def _page_action(self, key: str, pages: list[int]) -> None:
        if not pages:
            return
        fitz = fz()
        if key == "image":
            self.convert("png", pages)
            return
        if key == "extract":
            self._extract(pages)
            return
        if not self.editable:
            self._ensure_editable()
            return
        if key in ("rotl", "rotr"):
            delta = -90 if key == "rotl" else 90

            def fn(d):
                for p in pages:
                    pg = d[p]
                    pg.set_rotation((pg.rotation + delta) % 360)
            self._edit(fn, pages)
        elif key == "delete":
            if len(pages) >= self.page_count:
                QMessageBox.information(self, "Delete pages", "A document needs at least one page.")
                return
            if len(pages) > 1:
                r = QMessageBox.question(self, "Delete pages", f"Delete {len(pages)} pages?")
                if r != QMessageBox.StandardButton.Yes:
                    return
            self._edit(lambda d: d.delete_pages(sorted(pages)), layout=True)
        elif key == "duplicate":
            def fn(d):
                for p in sorted(pages, reverse=True):
                    d.fullcopy_page(p, p + 1)
            self._edit(fn, layout=True)
        elif key == "blank":
            after = max(pages)
            w, h = self.src.sizes[after]
            self._edit(lambda d: d.new_page(after + 1, width=w, height=h), layout=True)
            self.canvas.go_to_page(after + 1)
        elif key == "insertfile":
            path, _ = QFileDialog.getOpenFileName(self, "Insert pages from", "",
                                                  "Documents (*.pdf *.xps *.epub *.png *.jpg *.jpeg *.tif *.tiff *.bmp);;All files (*.*)")
            if not path:
                return
            after = max(pages)

            def fn(d):
                other = fitz.open(path)
                if other.needs_pass:
                    raise ValueError("That file is password protected.")
                if not other.is_pdf:
                    other = fitz.open("pdf", other.convert_to_pdf())
                d.insert_pdf(other, start_at=after + 1)
                other.close()
            self._edit(fn, layout=True)

    def _extract(self, pages: list[int]) -> None:
        path = save_file_dialog(self, "Extract pages", os.path.splitext(self.title())[0] + "_extract.pdf",
                                self.file_filter)
        if not path:
            return
        if self.kind == "djvu":
            run_with_progress(self, "Extracting pages", "djvu_to_pdf",
                              {"src": self.path, "out_path": path, "dpi": 200, "pages": pages},
                              lambda _r: self.openRequested.emit(path))
            return
        fitz = fz()
        try:
            out = fitz.open()
            for p in sorted(pages):
                out.insert_pdf(self.doc, from_page=p, to_page=p)
            out.save(path, garbage=3, deflate=True)
            out.close()
        except Exception as e:
            QMessageBox.warning(self, "Extract pages", str(e))
            return
        if QMessageBox.question(self, "Extract pages", "Pages extracted. Open the new file?") == QMessageBox.StandardButton.Yes:
            self.openRequested.emit(path)

    def _reorder(self, order: list[int]) -> None:
        if not self.editable:
            self.sidebar.thumbs.rebuild()
            return
        res = self._edit(lambda d: d.select(order) or True, layout=True)
        if res is None:
            self.sidebar.thumbs.rebuild()

    def _move_pages(self, delta: int) -> None:
        pages = self._target_pages()
        n = self.page_count
        order = list(range(n))
        sel = set(pages)
        rng = range(n) if delta < 0 else range(n - 1, -1, -1)
        for i in rng:
            j = i + delta
            if order[i] in sel and 0 <= j < n and order[j] not in sel:
                order[i], order[j] = order[j], order[i]
        if order != list(range(n)):
            self._reorder(order)
            new = [order.index(p) for p in pages]
            self.sidebar.thumbs.clearSelection()
            for p in new:
                it = self.sidebar.thumbs.item(p)
                if it:
                    it.setSelected(True)
            self.canvas.go_to_page(new[0])

    # ------------------------------------------------------------ bookmarks
    def _reload_toc(self) -> None:
        try:
            toc = self.backend.toc()
        except Exception:
            toc = []
        self.sidebar.outline.set_toc(toc, editable=self.editable)

    def _toc_edited(self, toc) -> None:
        self._edit(lambda d: d.set_toc(toc), [])
        self._reload_toc()

    def _add_bookmark(self) -> None:
        self.sidebar.setVisible(True)
        self.sidebar.setCurrentIndex(1)
        self.sidebar.outline._add()

    # ------------------------------------------------------------ side lists
    def _refresh_lists(self) -> None:
        if not self.sidebar.isVisible():
            return
        cur = self.sidebar.currentWidget()
        if cur is self.sidebar.annots and self._annots_dirty:
            self._annots_dirty = False
            self._fill_annots()
        elif cur is self.sidebar.forms and self._forms_dirty:
            self._forms_dirty = False
            self.sidebar.forms.set_fields(self._collect_fields())
        elif cur is self.sidebar.attachments and self._attach_dirty:
            self._attach_dirty = False
            self._fill_attachments()

    def _fill_annots(self) -> None:
        items = []
        if self.kind == "pdf":
            for p in range(self.page_count):
                for xref, rect, t in self._annots_on(p):
                    info = self._annot_info(p, xref) or {}
                    label = f"p.{p + 1}  {t}"
                    if info.get("content"):
                        label += f": {info['content'][:60]}"
                    elif t in MARKUP_TYPES:
                        words = [w[4] for w in self._words(p) if w[0] < rect[2] and w[2] > rect[0]
                                 and w[1] < rect[3] and w[3] > rect[1]]
                        if words:
                            label += ": " + " ".join(words)[:60]
                    if info.get("author"):
                        label += f"  — {info['author']}"
                    items.append((label, (p, xref)))
        self.sidebar.annots.set_items(items, f"ANNOTATIONS ({len(items)})")

    def _goto_annot(self, data) -> None:
        if not data:
            return
        page, xref = data
        for x, rect, _t in self._annots_on(page):
            if x == xref:
                self.canvas.go_to_page(page, y_pt=rect[1])
                self.canvas.selected_annot = (page, xref, rect)
                self.canvas.viewport().update()
                return

    def _collect_fields(self) -> list[dict]:
        if self.kind != "pdf" or not self.doc.is_form_pdf:
            return []
        out = []
        for p in range(self.page_count):
            try:
                for w in self.doc[p].widgets():
                    out.append({"name": w.field_name or "(unnamed)", "type": w.field_type_string,
                                "value": w.field_value if w.field_value is not None else "", "page": p, "xref": w.xref})
            except Exception:
                continue
        return out

    def _show_forms(self) -> None:
        self.sidebar.setVisible(True)
        self.sidebar.setCurrentIndex(4)
        self._forms_dirty = True
        self._refresh_lists()
        if not self.doc.is_form_pdf:
            self.statusMessage.emit("This document has no form fields.")

    def _edit_field(self, f: dict) -> None:
        if not f or not self._ensure_editable():
            return
        fitz = fz()
        page, xref = f["page"], f["xref"]
        widget = next((w for w in self.doc[page].widgets() if w.xref == xref), None)
        if widget is None:
            return
        t = widget.field_type
        name = widget.field_name or "Field"
        if t == fitz.PDF_WIDGET_TYPE_TEXT:
            val, ok = QInputDialog.getMultiLineText(self, "Fill in", name, str(widget.field_value or ""))
            if not ok:
                return
        elif t in (fitz.PDF_WIDGET_TYPE_CHECKBOX, fitz.PDF_WIDGET_TYPE_RADIOBUTTON):
            on = widget.on_state()
            if t == fitz.PDF_WIDGET_TYPE_RADIOBUTTON:
                val = on
            else:
                val = "Off" if widget.field_value not in (None, "", "Off", False) else on
        elif t in (fitz.PDF_WIDGET_TYPE_COMBOBOX, fitz.PDF_WIDGET_TYPE_LISTBOX):
            choices = [c[1] if isinstance(c, (list, tuple)) else c for c in (widget.choice_values or [])]
            if not choices:
                return
            cur = choices.index(widget.field_value) if widget.field_value in choices else 0
            val, ok = QInputDialog.getItem(self, "Fill in", name, choices, cur, False)
            if not ok:
                return
        else:
            QMessageBox.information(self, "Form field", f"“{name}” ({widget.field_type_string}) cannot be filled here.")
            return

        def fn(d):
            w = next((w for w in d[page].widgets() if w.xref == xref), None)
            if w is not None:
                w.field_value = val
                w.update()
        self._edit(fn, [page])

    # ------------------------------------------------------------------ find
    def show_find(self) -> None:
        self.find_bar.show()
        sel = self.canvas.selected_text()
        if sel and "\n" not in sel and len(sel) < 80:
            self.find_bar.edit.setText(sel)
        self.find_bar.edit.setFocus()
        self.find_bar.edit.selectAll()

    def hide_find(self) -> None:
        self.find_bar.hide()
        self.service.cancel_search(self._search_token)
        self._hits = {}
        self._hit_order = []
        self._hit_cur = None
        self.canvas.set_search_hits({})
        self.canvas.setFocus()

    def _search(self, text: str) -> None:
        self.service.cancel_search(self._search_token)
        self._hits = {}
        self._hit_order = []
        self._hit_cur = None
        self.canvas.set_search_hits({})
        self.sidebar.results.set_items([], "SEARCH RESULTS")
        if not text:
            self.find_bar.count.setText("")
            return
        self.find_bar.count.setText("Searching…")
        try:
            self.service.searchHits.disconnect(self._on_hits)
            self.service.searchDone.disconnect(self._on_search_done)
        except (RuntimeError, TypeError):
            pass
        self.service.searchHits.connect(self._on_hits)
        self.service.searchDone.connect(self._on_search_done)
        self._search_token = self.service.search(self.src, text)

    def _on_hits(self, token, hits) -> None:
        if token != self._search_token:
            return
        for page, rects in hits:
            self._hits[page] = [self._disp_rect(page, r) for r in rects]
        self._hit_order = [(p, i) for p in sorted(self._hits) for i in range(len(self._hits[p]))]
        if self._hit_cur is None and self._hit_order:
            cur = self.canvas.current_page
            first = next((h for h in self._hit_order if h[0] >= cur), self._hit_order[0])
            self._go_hit(*first)
        else:
            self.canvas.set_search_hits(self._hits, self._hit_cur)
        self.find_bar.count.setText(f"{len(self._hit_order)} found…")
        self._results_timer.start()

    def _on_search_done(self, token) -> None:
        if token != self._search_token:
            return
        n = len(self._hit_order)
        self.find_bar.count.setText(f"{n} match{'es' if n != 1 else ''}" if n else "No matches")
        self._fill_results()

    def _fill_results(self) -> None:
        items = [(f"Page {p + 1}  ·  {len(r)} match{'es' if len(r) != 1 else ''}", (p, 0))
                 for p, r in sorted(self._hits.items())]
        self.sidebar.results.set_items(items, f"SEARCH RESULTS ({len(self._hit_order)})")

    def _go_hit(self, page: int, idx: int) -> None:
        rects = self._hits.get(page)
        if not rects:
            return
        idx = max(0, min(idx, len(rects) - 1))
        self._hit_cur = (page, idx)
        self.canvas.set_search_hits(self._hits, self._hit_cur)
        if page not in self.canvas.visible_pages():
            self.canvas.go_to_page(page, y_pt=rects[idx][1])
        self.canvas.ensure_visible(page, rects[idx])
        if self._hit_cur in self._hit_order:
            self.find_bar.count.setText(f"{self._hit_order.index(self._hit_cur) + 1} of {len(self._hit_order)}")

    def _step_hit(self, step: int) -> None:
        if not self._hit_order:
            if self.find_bar.edit.text().strip() and not self.find_bar.isVisible():
                self.show_find()
            return
        if self._hit_cur in self._hit_order:
            i = (self._hit_order.index(self._hit_cur) + step) % len(self._hit_order)
        else:
            i = 0
        self._go_hit(*self._hit_order[i])

    # ------------------------------------------------------------- selection
    def _on_selection(self, text: str) -> None:
        if text:
            self.selectionTextChanged.emit(text)

    def selected_text(self) -> str:
        return self.canvas.selected_text()

    def copy(self) -> None:
        if not self.canvas.copy_selection():
            self.statusMessage.emit("Select some text first.")

    def _translate_selection(self) -> None:
        t = self.canvas.selected_text()
        self.translatorRequested.emit()
        if t:
            self.selectionTextChanged.emit(t)

    def _selection_anchor(self):
        page = self.canvas._sel_page
        rects = self.canvas.selection_rects()
        if page >= 0 and rects:
            x0 = min(r[0] for r in rects)
            y0 = min(r[1] for r in rects)
            x1 = max(r[2] for r in rects)
            y1 = max(r[3] for r in rects)
            return page, (x0, y0, x1, y1)
        page = self.canvas.current_page
        w, h = self.src.sizes[page]
        return page, (w * 0.15, h * 0.3, w * 0.85, h * 0.3)

    def insert_text(self, text: str) -> None:
        """Place translated text next to the selection as a text box annotation."""
        if not text or not self._ensure_editable():
            return
        fitz = fz()
        page, (x0, y0, x1, y1) = self._selection_anchor()
        W, H = self.src.sizes[page]
        width = max(160.0, x1 - x0)
        x0 = min(x0, W - width - 8)
        size = 10.0
        cpl = max(1, int(width / (size * 0.5)))
        lines = sum(max(1, math.ceil(len(t) / cpl)) for t in text.split("\n"))
        height = lines * size * 1.35 + 8
        top = y1 + 4 if y1 + 4 + height < H else max(4, y0 - 4 - height)
        rect = self._unrot_rect(page, fitz.Rect(x0, top, x0 + width, min(H - 4, top + height)))
        rot = self._page_rot(page)

        def fn(d):
            a = d[page].add_freetext_annot(rect, text, fontsize=size, text_color=(0, 0, 0),
                                           fill_color=(1, 1, 0.85), align=2 if is_rtl(text) else 0, rotate=rot)
            a.set_border(width=0.5)
            a.set_info(title=self.author, subject="Translation")
            a.update()
        self._edit(fn, [page])

    def add_note(self, text: str) -> None:
        if not text or not self._ensure_editable():
            return
        page, (x0, y0, x1, y1) = self._selection_anchor()
        W, _H = self.src.sizes[page]
        pt = self._unrot_pt(page, min(x1 + 4, W - 24), y0)

        def fn(d):
            a = d[page].add_text_annot(pt, text, icon="Comment")
            a.set_colors(stroke=rgb(self._tool_color("note")))
            a.set_info(title=self.author, subject="Translation")
            a.update()
        self._edit(fn, [page])

    # ------------------------------------------------------ export / convert
    def _export_source(self) -> tuple[str, str | None]:
        """A file on disk with the current state of the document (for job processes)."""
        if self.kind == "djvu":
            return self.path, None
        if self.path and not self.is_modified() and (not self.doc.is_pdf or self.path.lower().endswith(".pdf")):
            return self.path, self.password
        path = os.path.join(temp_dir(), f"export-{os.getpid()}-{self.src.id}.pdf")
        self.doc.save(path, garbage=1, encryption=fz().PDF_ENCRYPT_KEEP)
        return path, self.password

    def _base_name(self) -> str:
        return os.path.splitext(self.title())[0]

    def _default_dir(self) -> str:
        if self.path:
            return os.path.dirname(self.path)
        return os.path.join(os.path.expanduser("~"), "Documents")

    def convert(self, preset: str = "docx", pages: list[int] | None = None) -> None:
        dlg = ConvertDialog(self.page_count, self.kind, preset, self)
        if pages:
            dlg.some_pages.setChecked(True)
            dlg.range.setText(", ".join(str(p + 1) for p in pages))
        if not dlg.exec():
            return
        fmt = dlg.fmt.currentData()
        pages = dlg.pages()
        try:
            src, pw = self._export_source()
        except Exception as e:
            QMessageBox.warning(self, "Convert", str(e))
            return
        base = os.path.join(self._default_dir(), self._base_name())
        if fmt in ("png", "jpg"):
            out_dir = QFileDialog.getExistingDirectory(self, "Folder for the images", self._default_dir())
            if not out_dir:
                return
            kw = {"src": src, "out_dir": out_dir, "fmt": fmt, "dpi": dlg.dpi.value(), "pages": pages, "kind": self.kind}
            if self.kind == "pdf":
                kw["password"] = pw

            def done(res):
                self.statusMessage.emit(f"Saved {len(res)} image(s) to {out_dir}")
                QDesktopServices.openUrl(QUrl.fromLocalFile(out_dir))
            run_with_progress(self, "Exporting images", "pdf_to_images", kw, done)
            return
        filters = {"docx": "Word document (*.docx)", "xlsx": "Excel workbook (*.xlsx)", "vsdx": "Visio drawing (*.vsdx)",
                   "txt": "Text file (*.txt)", "pdf": "PDF document (*.pdf)"}
        out = save_file_dialog(self, "Convert to", f"{base}.{fmt}", filters[fmt])
        if not out:
            return
        if self.kind == "djvu":
            if fmt == "pdf":
                name, kw = "djvu_to_pdf", {"src": src, "out_path": out, "dpi": max(150, dlg.dpi.value()), "pages": pages}
            elif fmt == "txt":
                name, kw = "pdf_to_text", {"src": src, "out_path": out, "pages": pages, "kind": "djvu"}
            else:
                name, kw = "djvu_convert", {"src": src, "out_path": out, "target": fmt, "pages": pages}
        else:
            name = {"docx": "pdf_to_docx", "xlsx": "pdf_to_xlsx", "vsdx": "pdf_to_vsdx", "txt": "pdf_to_text"}[fmt]
            kw = {"src": src, "out_path": out, "pages": pages, "password": pw}
            if fmt == "xlsx":
                kw["one_sheet"] = dlg.one_sheet.isChecked()
        open_after = dlg.open_after.isChecked()

        def done(_res):
            self.statusMessage.emit(f"Saved {os.path.basename(out)}")
            if open_after:
                self.openRequested.emit(out)
        run_with_progress(self, f"Converting to {fmt.upper()}", name, kw, done)

    def compress(self) -> None:
        out = save_file_dialog(self, "Save compressed copy", os.path.join(self._default_dir(), self._base_name() + "_small.pdf"),
                               self.file_filter)
        if not out:
            return
        src, pw = self._export_source()
        before = os.path.getsize(src)

        def done(_r):
            after = os.path.getsize(out)
            QMessageBox.information(self, "Compress", f"{before / 1e6:.1f} MB → {after / 1e6:.1f} MB "
                                    f"({100 - after * 100 / max(1, before):.0f}% smaller)")
        run_with_progress(self, "Compressing", "compress_pdf",
                          {"src": src, "out_path": out, "image_dpi": 150, "quality": 75, "password": pw}, done)

    def split(self) -> None:
        n, ok = QInputDialog.getInt(self, "Split", "Pages per file:", 1, 1, max(1, self.page_count))
        if not ok:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Folder for the parts", self._default_dir())
        if not out_dir:
            return
        src, pw = self._export_source()
        run_with_progress(self, "Splitting", "split_pdf", {"src": src, "out_dir": out_dir, "every": n, "password": pw},
                          lambda _r: QDesktopServices.openUrl(QUrl.fromLocalFile(out_dir)))

    def edit_as_pdf(self) -> None:
        if self.kind != "djvu":
            return
        out = os.path.join(temp_dir(), f"{self._base_name()}-{os.getpid()}-{self.src.id}.pdf")
        name = self._base_name() + ".pdf"
        run_with_progress(self, "Converting DjVu to PDF", "djvu_to_pdf", {"src": self.path, "out_path": out, "dpi": 200},
                          lambda _r: self.pdfDerived.emit(out, name))

    # -------------------------------------------------------------- translate
    def translate_document(self) -> None:
        from ..core.translate import LANG_NAMES, is_online
        from .translate_panel import TranslateDocDialog
        dlg = TranslateDocDialog(self.page_count, self.kind, self)
        if not dlg.exec():
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        online = is_online(3.0)
        QApplication.restoreOverrideCursor()
        if not online:
            QMessageBox.warning(self, "Translate", "The translator needs an internet connection.")
            return
        cfg = engine_config()
        cfg["engine"] = dlg.engine.currentData()
        target, source = dlg.dst.currentData(), dlg.src.currentData()
        settings.set("translate/target", target)
        pages = parse_ranges(dlg.range.text(), self.page_count) if dlg.range.text().strip() else None
        out_kind = dlg.output()
        lang = LANG_NAMES.get(target, target)
        base = os.path.join(self._default_dir(), f"{self._base_name()} ({lang})")
        try:
            src, pw = self._export_source()
        except Exception as e:
            QMessageBox.warning(self, "Translate", str(e))
            return
        if out_kind == "pdf":
            out = save_file_dialog(self, "Save translation", base + ".pdf", self.file_filter)
            if not out:
                return
            kw = {"src": src, "out_path": out, "target": target, "source": source, "engine_cfg": cfg,
                  "pages": pages, "password": pw, "cover": dlg.cover.currentData()}
            run_with_progress(self, "Translating", "translate_pdf", kw, lambda _r: self.openRequested.emit(out))
            return
        ext = ".docx" if out_kind == "docx" else ".txt"
        out = save_file_dialog(self, "Save translation", base + ext,
                               "Word document (*.docx)" if ext == ".docx" else "Text file (*.txt)")
        if not out:
            return
        plist = pages or list(range(self.page_count))
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            texts = [self.backend.text(p) for p in plist]
        finally:
            QApplication.restoreOverrideCursor()
        if not any(t.strip() for t in texts):
            QMessageBox.warning(self, "Translate", "This document has no text layer to translate.")
            return

        def done(result):
            try:
                if ext == ".txt":
                    with open(out, "w", encoding="utf-8") as f:
                        f.write("\n\n\f\n\n".join(result))
                else:
                    from docx import Document
                    from docx.enum.text import WD_BREAK
                    doc = Document()
                    for i, page_text in enumerate(result):
                        for para in page_text.split("\n\n"):
                            if para.strip():
                                doc.add_paragraph(para.strip())
                        if i < len(result) - 1:
                            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
                    doc.save(out)
            except Exception as e:
                QMessageBox.warning(self, "Translate", f"Could not write the file: {e}")
                return
            self.openRequested.emit(out)
        run_with_progress(self, "Translating", "translate_text_document",
                          {"pages_text": texts, "target": target, "source": source, "engine_cfg": cfg}, done)

    # ------------------------------------------------------------------ print
    def print_document(self) -> None:
        from PySide6.QtGui import QPainter
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        n = self.page_count
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setDocName(self.title())
        printer.setFromTo(1, n)
        dlg = QPrintDialog(printer, self)
        dlg.setMinMax(1, n)
        dlg.setOption(QPrintDialog.PrintDialogOption.PrintCurrentPage, True)
        if dlg.exec() != QPrintDialog.DialogCode.Accepted:
            return
        rng = printer.printRange()
        if rng == QPrinter.PrintRange.PageRange:
            pages = list(range(max(0, printer.fromPage() - 1), min(n, printer.toPage())))
        elif rng == QPrinter.PrintRange.CurrentPage:
            pages = [self.canvas.current_page]
        elif rng == QPrinter.PrintRange.Selection:
            pages = self._target_pages()
        else:
            pages = list(range(n))
        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.warning(self, "Print", "The printer could not be started.")
            return
        prog = QProgressDialog("Printing…", "Cancel", 0, len(pages), self)
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setMinimumDuration(300)
        dpi = min(300, printer.resolution())
        try:
            for k, p in enumerate(pages):
                if prog.wasCanceled():
                    printer.abort()
                    break
                if k:
                    printer.newPage()
                vp = painter.viewport()
                w, h = self.src.sizes[p]
                rot = 90 if (w > h) != (vp.width() > vp.height()) else 0
                pw, ph = (h, w) if rot else (w, h)
                scale = min(vp.width() / pw, vp.height() / ph)
                img = self.service.render_now(self.src, p, min(scale, dpi / 72.0), rot)
                tw, th = pw * scale, ph * scale
                painter.drawImage(QRectF((vp.width() - tw) / 2, (vp.height() - th) / 2, tw, th), img)
                prog.setValue(k + 1)
                QApplication.processEvents()
        finally:
            painter.end()
            prog.close()

    # ------------------------------------------------------------- misc
    def show_properties(self) -> None:
        lines = [f"File: {self.path or self.suggested_name}", f"Pages: {self.page_count}"]
        if self.path and os.path.exists(self.path):
            lines.append(f"Size: {os.path.getsize(self.path) / 1e6:.2f} MB")
        if self.kind == "pdf":
            meta = self.doc.metadata or {}
            for key, label in (("title", "Title"), ("author", "Author"), ("subject", "Subject"), ("creator", "Creator"),
                               ("producer", "Producer"), ("creationDate", "Created"), ("modDate", "Modified"),
                               ("format", "Format"), ("encryption", "Encryption")):
                if meta.get(key):
                    lines.append(f"{label}: {meta[key]}")
        else:
            lines.append("Format: DjVu")
        if self.page_count:
            w, h = self.src.sizes[0]
            lines.append(f"Page size: {w / 72 * 25.4:.0f} × {h / 72 * 25.4:.0f} mm")
        QMessageBox.information(self, "Document properties", "\n".join(lines))

    def _open_folder(self) -> None:
        if self.path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(self.path)))

    def activated(self) -> None:
        self.canvas.setFocus()
        QTimer.singleShot(300, self, lambda: self._scan_hint(self.canvas.current_page))

    def shutdown(self) -> None:
        self._sync_timer.stop()
        self.service.cancel_search(self._search_token)
        self.service.forget_source(self.src)
        try:
            self.backend.close()
        except Exception:
            pass
        for f in self._sync_files:
            try:
                os.remove(f)
            except OSError:
                pass
