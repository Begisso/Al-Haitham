"""Word processor tab: edits .docx (and HTML, Markdown, plain text) in a page-like view."""
from __future__ import annotations

import os

from PySide6.QtCore import QDateTime, QEvent, QMarginsF, QSizeF, Qt, QTimer, QUrl
from PySide6.QtGui import (QBrush, QColor, QFont, QImage, QPageLayout, QPageSize, QPainter, QPalette,
                           QPen, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextDocumentWriter,
                           QTextFormat, QTextFrameFormat, QTextImageFormat, QTextLength, QTextListFormat,
                           QTextTableFormat)
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFontComboBox, QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMenu, QMessageBox, QPushButton, QSpinBox, QTextEdit, QVBoxLayout)

from .. import settings
from ..core.jobs import run_with_progress
from ..ui import icons
from ..ui.base_tab import BaseTab
from ..ui.dialogs import engine_config
from ..ui.ribbon import Ribbon, make_action
from .docx_io import HEADING_SIZES, PageSetup, load_docx, save_docx

PAGE_SIZES = {"A4": (210, 297), "Letter": (215.9, 279.4), "Legal": (215.9, 355.6), "A5": (148, 210), "A3": (297, 420)}
MARGIN_PRESETS = {"Normal": (25.4, 25.4, 25.4, 25.4), "Narrow": (12.7, 12.7, 12.7, 12.7),
                  "Moderate": (19.1, 25.4, 19.1, 25.4), "Wide": (50.8, 25.4, 50.8, 25.4)}
MM_TO_PX = 96 / 25.4
TEXT_FORMATS = {".docx", ".txt", ".md", ".markdown", ".html", ".htm", ".text", ".log", ".csv"}
HEADING_COLOR = "#1f3864"


def read_text_file(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1251", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


class PageEdit(QTextEdit):
    """QTextEdit drawn as a white page of fixed width on a grey desk."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.page = PageSetup()
        self.setAcceptRichText(True)
        self.setFrameShape(QTextEdit.Shape.NoFrame)
        self.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.Base, QColor("white"))
        pal.setColor(QPalette.ColorRole.Text, QColor("black"))
        pal.setColor(QPalette.ColorRole.Window, QColor("#7d8590"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#b5f2df"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("black"))
        self.setPalette(pal)
        self.setObjectName("pageEdit")
        self.setStyleSheet("#pageEdit { background: white; border: none; color: black; "
                           "selection-background-color: #b5f2df; selection-color: black; }")
        self.apply_page()

    def page_px(self) -> int:
        return int(self.page.width_mm * MM_TO_PX)

    def apply_page(self) -> None:
        doc = self.document()
        ff = doc.rootFrame().frameFormat()
        ml, mt, mr, mb = self.page.margins_mm
        ff.setLeftMargin(ml * MM_TO_PX)
        ff.setRightMargin(mr * MM_TO_PX)
        ff.setTopMargin(mt * MM_TO_PX)
        ff.setBottomMargin(mb * MM_TO_PX)
        doc.rootFrame().setFrameFormat(ff)
        self.setLineWrapColumnOrWidth(self.page_px())
        self._update_margins()

    def _update_margins(self) -> None:
        sb = self.verticalScrollBar().sizeHint().width() if self.verticalScrollBar().isVisible() else 0
        extra = max(12, int((self.width() - sb - self.page_px()) / 2))
        self.setViewportMargins(extra, 14, extra, 14)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_margins()

    def event(self, e):
        # The area around the page (outside the viewport) is the grey desk.
        if e.type() == QEvent.Type.Paint:
            from ..ui import theme
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(theme.colors()["canvas"]))
            g = self.viewport().geometry()
            p.fillRect(g.adjusted(-1, -1, 1, 1), QColor(0, 0, 0, 40))
            p.fillRect(g.adjusted(1, 2, 3, 4), QColor(0, 0, 0, 30))
            p.fillRect(g, QColor("white"))
            p.end()
            return True
        return super().event(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        # dashed line where a page break starts a new page
        doc = self.document()
        lay = doc.documentLayout()
        top = self.cursorForPosition(self.viewport().rect().topLeft()).block()
        bottom = self.cursorForPosition(self.viewport().rect().bottomRight()).block().blockNumber()
        p = None
        b = top
        off = self.verticalScrollBar().value()
        while b.isValid() and b.blockNumber() <= bottom + 1:
            if b.blockFormat().pageBreakPolicy() & QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore:
                if p is None:
                    p = QPainter(self.viewport())
                    p.setPen(QPen(QColor("#9aa3ad"), 1, Qt.PenStyle.DashLine))
                y = lay.blockBoundingRect(b).top() - off - 2
                p.drawLine(0, int(y), self.viewport().width(), int(y))
                p.drawText(6, int(y) - 3, "Page break")
            b = b.next()
        if p is not None:
            p.end()

    def insertFromMimeData(self, source):
        if source.hasImage():
            img = QImage(source.imageData())
            if not img.isNull():
                insert_image(self, img)
                return
        super().insertFromMimeData(source)


_img_counter = [0]


def insert_image(edit: QTextEdit, img: QImage, name: str | None = None) -> None:
    _img_counter[0] += 1
    name = name or f"pasted-image-{_img_counter[0]}"
    edit.document().addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name), img)
    fmt = QTextImageFormat()
    fmt.setName(name)
    page = getattr(edit, "page", PageSetup())
    max_w = (page.width_mm - page.margins_mm[0] - page.margins_mm[2]) * MM_TO_PX
    w = min(float(img.width()), max_w)
    fmt.setWidth(w)
    fmt.setHeight(img.height() * w / max(1, img.width()))
    edit.textCursor().insertImage(fmt)


class FindReplaceDialog(QDialog):
    def __init__(self, edit: QTextEdit, parent=None):
        super().__init__(parent)
        self.edit = edit
        self.setWindowTitle("Find and replace")
        self.setModal(False)
        lay = QGridLayout(self)
        self.find = QLineEdit()
        self.repl = QLineEdit()
        self.case = QCheckBox("Match case")
        self.whole = QCheckBox("Whole words")
        self.info = QLabel("")
        self.info.setObjectName("muted")
        lay.addWidget(QLabel("Find"), 0, 0)
        lay.addWidget(self.find, 0, 1, 1, 3)
        lay.addWidget(QLabel("Replace"), 1, 0)
        lay.addWidget(self.repl, 1, 1, 1, 3)
        lay.addWidget(self.case, 2, 1)
        lay.addWidget(self.whole, 2, 2)
        row = QHBoxLayout()
        for text, slot in (("Previous", lambda: self.find_next(True)), ("Next", self.find_next),
                           ("Replace", self.replace), ("Replace all", self.replace_all)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row, 3, 0, 1, 4)
        lay.addWidget(self.info, 4, 0, 1, 4)
        self.find.returnPressed.connect(self.find_next)

    def _flags(self, back=False):
        f = QTextDocument.FindFlag(0)
        if self.case.isChecked():
            f |= QTextDocument.FindFlag.FindCaseSensitively
        if self.whole.isChecked():
            f |= QTextDocument.FindFlag.FindWholeWords
        if back:
            f |= QTextDocument.FindFlag.FindBackward
        return f

    def find_next(self, back=False) -> bool:
        text = self.find.text()
        if not text:
            return False
        doc = self.edit.document()
        c = doc.find(text, self.edit.textCursor(), self._flags(back))
        if c.isNull():  # wrap around
            start = QTextCursor(doc)
            if back:
                start.movePosition(QTextCursor.MoveOperation.End)
            c = doc.find(text, start, self._flags(back))
        if c.isNull():
            self.info.setText("Not found")
            return False
        self.edit.setTextCursor(c)
        self.info.setText("")
        return True

    def replace(self):
        c = self.edit.textCursor()
        sel = c.selectedText()
        match = sel == self.find.text() if self.case.isChecked() else sel.lower() == self.find.text().lower()
        if c.hasSelection() and match:
            c.insertText(self.repl.text())
        self.find_next()

    def replace_all(self):
        text = self.find.text()
        if not text:
            return
        doc = self.edit.document()
        c = QTextCursor(doc)
        n = 0
        edit_c = QTextCursor(doc)
        edit_c.beginEditBlock()
        while True:
            c = doc.find(text, c, self._flags())
            if c.isNull():
                break
            c.insertText(self.repl.text())
            n += 1
        edit_c.endEditBlock()
        self.info.setText(f"Replaced {n} occurrence(s)")


class TableDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Insert table")
        lay = QFormLayout(self)
        self.rows = QSpinBox()
        self.rows.setRange(1, 500)
        self.rows.setValue(3)
        self.cols = QSpinBox()
        self.cols.setRange(1, 60)
        self.cols.setValue(3)
        self.header = QCheckBox("Header row")
        self.header.setChecked(True)
        lay.addRow("Rows", self.rows)
        lay.addRow("Columns", self.cols)
        lay.addRow("", self.header)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)


class WordEditor(BaseTab):
    kind = "word"
    file_filter = ("Word document (*.docx);;Web page (*.html *.htm);;Markdown (*.md);;Plain text (*.txt);;"
                   "OpenDocument text (*.odt)")
    default_ext = ".docx"

    def __init__(self, path: str | None = None, parent=None, suggested_name: str = "Document.docx"):
        super().__init__(parent)
        self.path = None
        self.suggested_name = suggested_name
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.edit = PageEdit()
        doc = self.edit.document()
        doc.setDefaultFont(QFont("Calibri", 11))
        doc.setIndentWidth(36)
        lay.addWidget(self.edit)
        self._find_dlg = None
        self._build_ribbon()
        doc.modificationChanged.connect(self.set_modified)
        self.edit.currentCharFormatChanged.connect(self._sync_format)
        self.edit.cursorPositionChanged.connect(self._sync_block)
        self.edit.selectionChanged.connect(self._sel_changed)
        self._count_timer = QTimer(self)
        self._count_timer.setSingleShot(True)
        self._count_timer.setInterval(600)
        self._count_timer.timeout.connect(self._emit_count)
        doc.contentsChanged.connect(self._count_timer.start)
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(500)
        self._sel_timer.timeout.connect(lambda: self.selectionTextChanged.emit(self.selected_text()))
        if path:
            self.load(path)
        else:
            self._reset_format()
        doc.setModified(False)

    # ------------------------------------------------------------------ IO
    def load(self, path: str) -> None:
        ext = os.path.splitext(path)[1].lower()
        doc = self.edit.document()
        doc.blockSignals(True)
        try:
            if ext == ".docx":
                self.edit.page = load_docx(path, doc)
            elif ext in (".md", ".markdown"):
                doc.setMarkdown(read_text_file(path))
            elif ext in (".html", ".htm"):
                doc.setHtml(read_text_file(path))
            else:
                doc.setPlainText(read_text_file(path))
        finally:
            doc.blockSignals(False)
        self.edit.apply_page()
        self.edit.moveCursor(QTextCursor.MoveOperation.Start)
        self.path = path if ext in (".docx", ".md", ".markdown", ".html", ".htm", ".txt", ".odt") else None
        if self.path is None:
            self.suggested_name = os.path.splitext(os.path.basename(path))[0] + ".docx"
        doc.setModified(False)
        self.titleChanged.emit()

    def save(self) -> bool:
        if not self.path or os.path.splitext(self.path)[1].lower() not in (".docx", ".md", ".markdown", ".html",
                                                                            ".htm", ".txt", ".odt"):
            return self.save_as()
        return self.save_to(self.path)

    def save_to(self, path: str) -> bool:
        ext = os.path.splitext(path)[1].lower()
        doc = self.edit.document()
        try:
            if ext == ".docx":
                save_docx(doc, path, self.edit.page)
            elif ext in (".html", ".htm"):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(doc.toHtml())
            elif ext in (".md", ".markdown"):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(doc.toMarkdown())
            elif ext == ".odt":
                w = QTextDocumentWriter(path, b"odf")
                if not w.write(doc):
                    raise OSError("could not write the file")
            elif ext == ".pdf":
                self._write_pdf(path)
                return True
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(doc.toPlainText())
        except Exception as e:
            QMessageBox.critical(self, "Save", f"Could not save the file:\n{e}")
            return False
        doc.setModified(False)
        self.statusMessage.emit(f"Saved {os.path.basename(path)}")
        return True

    def _printer_doc(self) -> QTextDocument:
        """A copy laid out on the real page size (so Qt adds no page numbers of its own)."""
        clone = self.edit.document().clone(self)
        ff = clone.rootFrame().frameFormat()
        for setter in (ff.setLeftMargin, ff.setRightMargin, ff.setTopMargin, ff.setBottomMargin):
            setter(0)
        clone.rootFrame().setFrameFormat(ff)
        pg = self.edit.page
        ml, mt, mr, mb = pg.margins_mm
        clone.setPageSize(QSizeF((pg.width_mm - ml - mr) * MM_TO_PX, (pg.height_mm - mt - mb) * MM_TO_PX))
        return clone

    def _setup_printer(self, printer) -> None:
        pg = self.edit.page
        printer.setPageSize(QPageSize(QSizeF(pg.width_mm, pg.height_mm), QPageSize.Unit.Millimeter))
        ml, mt, mr, mb = pg.margins_mm
        printer.setPageMargins(QMarginsF(ml, mt, mr, mb), QPageLayout.Unit.Millimeter)

    def _write_pdf(self, path: str) -> None:
        from PySide6.QtPrintSupport import QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(path)
        self._setup_printer(printer)
        self._printer_doc().print_(printer)

    def export_pdf(self) -> None:
        from ..ui.dialogs import save_file_dialog
        base = os.path.splitext(self.path or os.path.join(os.path.expanduser("~"), "Documents", self.suggested_name))[0]
        path = save_file_dialog(self, "Export as PDF", base + ".pdf", "PDF document (*.pdf)")
        if path:
            self._write_pdf(path)
            if QMessageBox.question(self, "Export as PDF", "Exported. Open the PDF?") == QMessageBox.StandardButton.Yes:
                self.openRequested.emit(path)

    def print_document(self) -> None:
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        self._setup_printer(printer)
        dlg = QPrintDialog(printer, self)
        if dlg.exec() == QPrintDialog.DialogCode.Accepted:
            self._printer_doc().print_(printer)

    # ---------------------------------------------------------------- ribbon
    def _act(self, text, icon_name=None, slot=None, shortcut=None, checkable=False, tip=None):
        a = make_action(self, text, icon_name, slot, shortcut, checkable, tip)
        if shortcut:
            self.addAction(a)
        return a

    def _build_ribbon(self):
        r = Ribbon()
        self.ribbon_widget = r
        e = self.edit
        home = r.page("Home")
        g = home.group("Clipboard")
        g.big(self._act("Paste", "paste", e.paste))
        g.small(self._act("Cut", "cut", e.cut))
        g.small(self._act("Copy", "copy", e.copy))
        g.small(self._act("Select all", "select", e.selectAll))

        g = home.group("Font")
        self.font_box = QFontComboBox()
        self.font_box.setMaximumWidth(170)
        self.font_box.currentFontChanged.connect(lambda f: self._merge(lambda cf: cf.setFontFamilies([f.family()])))
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        self.size_box.setFixedWidth(62)
        for s in (8, 9, 10, 10.5, 11, 12, 14, 16, 18, 20, 22, 24, 28, 32, 36, 48, 72):
            self.size_box.addItem(f"{s:g}")
        self.size_box.textActivated.connect(self._set_size)
        top = QHBoxLayout()
        top.setSpacing(2)
        top.addWidget(self.font_box)
        top.addWidget(self.size_box)
        from PySide6.QtWidgets import QWidget
        row1 = QWidget()
        row1.setLayout(top)
        top.setContentsMargins(0, 0, 0, 0)
        g.widget(row1)
        self.a_bold = self._act("Bold", "bold", lambda on: self._merge(lambda cf: cf.setFontWeight(
            QFont.Weight.Bold if on else QFont.Weight.Normal)), "Ctrl+B", True)
        self.a_italic = self._act("Italic", "italic", lambda on: self._merge(lambda cf: cf.setFontItalic(on)), "Ctrl+I", True)
        self.a_under = self._act("Underline", "uline", lambda on: self._merge(lambda cf: cf.setFontUnderline(on)), "Ctrl+U", True)
        self.a_strike = self._act("Strikethrough", "strike", lambda on: self._merge(lambda cf: cf.setFontStrikeOut(on)),
                                  checkable=True)
        self.a_sup = self._act("Superscript", "up", lambda on: self._valign(on, True), "Ctrl+Shift+=", True)
        self.a_sub = self._act("Subscript", "down", lambda on: self._valign(on, False), "Ctrl+=", True)
        a_color = self._act("Text colour", "color", self._text_color)
        a_hl = self._act("Highlight", "highlight", self._highlight)
        a_clear = self._act("Clear formatting", "eraser", self._clear_format)
        row2 = QWidget()
        h2 = QHBoxLayout(row2)
        h2.setContentsMargins(0, 0, 0, 0)
        h2.setSpacing(0)
        from PySide6.QtWidgets import QToolButton
        for a in (self.a_bold, self.a_italic, self.a_under, self.a_strike, self.a_sup, self.a_sub, a_color, a_hl, a_clear):
            b = QToolButton()
            b.setDefaultAction(a)
            b.setAutoRaise(True)
            h2.addWidget(b)
        h2.addStretch(1)
        g.widget(row2)

        g = home.group("Paragraph")
        self.a_bullets = self._act("Bullets", "bullets", lambda on: self._toggle_list(on, QTextListFormat.Style.ListDisc),
                                   checkable=True)
        self.a_numbers = self._act("Numbering", "numbers",
                                   lambda on: self._toggle_list(on, QTextListFormat.Style.ListDecimal), checkable=True)
        a_out = self._act("Decrease indent", "outdent", lambda: self._indent(-1))
        a_in = self._act("Increase indent", "indent", lambda: self._indent(1))
        self.a_left = self._act("Align left", "alignleft", lambda: self._align(Qt.AlignmentFlag.AlignLeft), "Ctrl+L", True)
        self.a_center = self._act("Center", "aligncenter", lambda: self._align(Qt.AlignmentFlag.AlignHCenter), "Ctrl+E", True)
        self.a_right = self._act("Align right", "alignright", lambda: self._align(Qt.AlignmentFlag.AlignRight), "Ctrl+R", True)
        self.a_just = self._act("Justify", "alignjustify", lambda: self._align(Qt.AlignmentFlag.AlignJustify), "Ctrl+J", True)
        spacing = QMenu(self)
        for v in (1.0, 1.15, 1.5, 2.0, 2.5, 3.0):
            spacing.addAction(f"{v:g}", lambda v=v: self._line_spacing(v))
        a_sp = self._act("Line spacing", "lineweight")
        a_ltr = self._act("Left-to-right", "next", lambda: self._direction(Qt.LayoutDirection.LeftToRight))
        a_rtl = self._act("Right-to-left", "prev", lambda: self._direction(Qt.LayoutDirection.RightToLeft))
        row3 = QWidget()
        h3 = QHBoxLayout(row3)
        h3.setContentsMargins(0, 0, 0, 0)
        h3.setSpacing(0)
        row4 = QWidget()
        h4 = QHBoxLayout(row4)
        h4.setContentsMargins(0, 0, 0, 0)
        h4.setSpacing(0)
        for a in (self.a_bullets, self.a_numbers, a_out, a_in):
            b = QToolButton()
            b.setDefaultAction(a)
            b.setAutoRaise(True)
            h3.addWidget(b)
        sb = QToolButton()
        sb.setDefaultAction(a_sp)
        sb.setMenu(spacing)
        sb.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        sb.setAutoRaise(True)
        h3.addWidget(sb)
        h3.addStretch(1)
        for a in (self.a_left, self.a_center, self.a_right, self.a_just, a_ltr, a_rtl):
            b = QToolButton()
            b.setDefaultAction(a)
            b.setAutoRaise(True)
            h4.addWidget(b)
        h4.addStretch(1)
        g.widget(row3)
        g.widget(row4)

        g = home.group("Styles")
        self.style_box = QComboBox()
        for name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "Heading 4", "Quote", "Code"):
            self.style_box.addItem(name)
        self.style_box.setFixedWidth(120)
        self.style_box.textActivated.connect(self._apply_style)
        g.widget(self.style_box)
        g = home.group("Editing")
        g.big(self._act("Find", "search", self.show_find, "Ctrl+H", tip="Find and replace"))

        ins = r.page("Insert")
        g = ins.group("Tables")
        g.big(self._act("Table", "table", self._insert_table))
        g = ins.group("Illustrations")
        g.big(self._act("Picture", "image", self._insert_picture))
        g = ins.group("Pages")
        g.big(self._act("Page break", "pagebreak", self._page_break, "Ctrl+Return"))
        g.small(self._act("Horizontal line", "minus", lambda: self.edit.textCursor().insertHtml("<hr/>")))
        g.small(self._act("Link", "link", self._insert_link, "Ctrl+K"))
        g.small(self._act("Date and time", "info", lambda: self.edit.textCursor().insertText(
            QDateTime.currentDateTime().toString("d MMMM yyyy, HH:mm"))))

        tb = r.page("Table")
        g = tb.group("Rows and columns")
        g.small(self._act("Insert row above", "rowadd", lambda: self._table_op("row_above")))
        g.small(self._act("Insert row below", "rowadd", lambda: self._table_op("row_below")))
        g.small(self._act("Delete row", "rowdel", lambda: self._table_op("row_del")))
        g.small(self._act("Insert column left", "coladd", lambda: self._table_op("col_left")))
        g.small(self._act("Insert column right", "coladd", lambda: self._table_op("col_right")))
        g.small(self._act("Delete column", "coldel", lambda: self._table_op("col_del")))
        g = tb.group("Merge")
        g.big(self._act("Merge cells", "merge-cells", lambda: self._table_op("merge")))
        g.big(self._act("Split cell", "split", lambda: self._table_op("split")))
        g = tb.group("Style")
        g.big(self._act("Cell colour", "fill", lambda: self._table_op("shade")))
        g.big(self._act("Delete table", "trash", lambda: self._table_op("delete")))

        lay = r.page("Layout")
        g = lay.group("Page setup")
        size_menu = QMenu(self)
        for name, (wmm, hmm) in PAGE_SIZES.items():
            size_menu.addAction(f"{name}  ({wmm:g} × {hmm:g} mm)", lambda w=wmm, h=hmm: self._page_size(w, h))
        g.big(self._act("Size", "page"), size_menu, split=False)
        orient = QMenu(self)
        orient.addAction("Portrait", lambda: self._orientation(False))
        orient.addAction("Landscape", lambda: self._orientation(True))
        g.big(self._act("Orientation", "rotcw"), orient, split=False)
        marg = QMenu(self)
        for name, m in MARGIN_PRESETS.items():
            marg.addAction(name, lambda m=m: self._margins(m))
        g.big(self._act("Margins", "fitpage"), marg, split=False)

        rv = r.page("Review")
        g = rv.group("Proofing")
        g.big(self._act("Word count", "numbers", self._word_count))
        g = rv.group("AI translator (online)")
        g.big(self._act("Translate document", "translate", self.translate_document))
        g.big(self._act("Translator panel", "globe", self.translatorRequested.emit))
        g = rv.group("Export")
        g.big(self._act("PDF", "pdf", self.export_pdf, tip="Export as PDF"))
        self._sync_format(self.edit.currentCharFormat())
        self._sync_block()

    # ----------------------------------------------------------- formatting
    def _merge(self, fn) -> None:
        cf = QTextCharFormat()
        fn(cf)
        self.edit.mergeCurrentCharFormat(cf)
        self.edit.setFocus()

    def _set_size(self, text: str) -> None:
        try:
            v = float(text.replace(",", "."))
        except ValueError:
            return
        if 1 <= v <= 400:
            self._merge(lambda cf: cf.setFontPointSize(v))

    def _valign(self, on: bool, sup: bool) -> None:
        va = QTextCharFormat.VerticalAlignment
        self._merge(lambda cf: cf.setVerticalAlignment((va.AlignSuperScript if sup else va.AlignSubScript) if on
                                                       else va.AlignNormal))

    def _text_color(self) -> None:
        c = QColorDialog.getColor(self.edit.textColor(), self, "Text colour")
        if c.isValid():
            self._merge(lambda cf: cf.setForeground(QBrush(c)))

    def _highlight(self) -> None:
        m = QMenu(self)
        for name, col in (("Yellow", "#ffff00"), ("Green", "#00ff00"), ("Cyan", "#00ffff"), ("Pink", "#ff99cc"),
                          ("Orange", "#ffc000"), ("Grey", "#d9d9d9")):
            m.addAction(icons.color_swatch_icon("highlight", QColor(col)), name,
                        lambda c=col: self._merge(lambda cf: cf.setBackground(QBrush(QColor(c)))))
        m.addSeparator()
        m.addAction("No highlight", self._no_highlight)
        from PySide6.QtGui import QCursor
        m.exec(QCursor.pos())

    def _no_highlight(self) -> None:
        self._merge(lambda cf: cf.setBackground(QBrush(Qt.BrushStyle.NoBrush)))

    def _clear_format(self) -> None:
        cf = QTextCharFormat()
        f = self.edit.document().defaultFont()
        cf.setFontFamilies([f.family()])
        cf.setFontPointSize(f.pointSizeF())
        c = self.edit.textCursor()
        if c.hasSelection():
            c.setCharFormat(cf)
        else:
            self.edit.setCurrentCharFormat(cf)

    def _reset_format(self) -> None:
        self._clear_format()

    def _align(self, al) -> None:
        self.edit.setAlignment(al)
        self._sync_block()

    def _direction(self, d) -> None:
        c = self.edit.textCursor()
        bf = c.blockFormat()
        bf.setLayoutDirection(d)
        bf.setAlignment(Qt.AlignmentFlag.AlignRight if d == Qt.LayoutDirection.RightToLeft else Qt.AlignmentFlag.AlignLeft)
        c.mergeBlockFormat(bf)

    def _line_spacing(self, v: float) -> None:
        c = self.edit.textCursor()
        bf = QTextBlockFormat()
        bf.setLineHeight(v * 100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        c.mergeBlockFormat(bf)

    def _toggle_list(self, on: bool, style) -> None:
        c = self.edit.textCursor()
        c.beginEditBlock()
        lst = c.currentList()
        if not on:
            if lst:
                start, end = c.selectionStart(), c.selectionEnd()
                b = self.edit.document().findBlock(start)
                while b.isValid() and b.position() <= end:
                    if b.textList():
                        b.textList().remove(b)
                    bc = QTextCursor(b)
                    bf = bc.blockFormat()
                    bf.setIndent(0)
                    bc.setBlockFormat(bf)
                    b = b.next()
        elif lst:
            f = lst.format()
            f.setStyle(style)
            lst.setFormat(f)
        else:
            lf = QTextListFormat()
            lf.setStyle(style)
            lf.setIndent(max(1, c.blockFormat().indent() + 1))
            c.createList(lf)
        c.endEditBlock()
        self._sync_block()

    def _indent(self, d: int) -> None:
        c = self.edit.textCursor()
        lst = c.currentList()
        if lst:
            f = lst.format()
            f.setIndent(max(1, f.indent() + d))
            if f.style() not in (QTextListFormat.Style.ListDisc, QTextListFormat.Style.ListCircle,
                                 QTextListFormat.Style.ListSquare):
                f.setStyle([QTextListFormat.Style.ListDecimal, QTextListFormat.Style.ListLowerAlpha,
                            QTextListFormat.Style.ListLowerRoman][(f.indent() - 1) % 3])
            else:
                f.setStyle([QTextListFormat.Style.ListDisc, QTextListFormat.Style.ListCircle,
                            QTextListFormat.Style.ListSquare][(f.indent() - 1) % 3])
            if d > 0 and lst.count() > 1:
                c.createList(f)
            else:
                lst.setFormat(f)
        else:
            bf = c.blockFormat()
            bf.setIndent(max(0, bf.indent() + d))
            c.setBlockFormat(bf)

    def _apply_style(self, name: str) -> None:
        c = self.edit.textCursor()
        c.beginEditBlock()
        bf = c.blockFormat()
        cf = QTextCharFormat()
        dfont = self.edit.document().defaultFont()
        cf.setFontFamilies([dfont.family()])
        cf.setFontWeight(QFont.Weight.Normal)
        cf.setFontItalic(False)
        cf.setForeground(QBrush(QColor("black")))
        cf.clearBackground()
        bf.setHeadingLevel(0)
        bf.setLeftMargin(0)
        bf.clearBackground()
        if name.startswith("Heading"):
            lvl = int(name.split()[-1])
            bf.setHeadingLevel(lvl)
            bf.setTopMargin(12 * 96 / 72)
            bf.setBottomMargin(4 * 96 / 72)
            cf.setFontPointSize(HEADING_SIZES.get(lvl, 12))
            cf.setFontWeight(QFont.Weight.Bold)
            cf.setForeground(QBrush(QColor(HEADING_COLOR)))
        elif name == "Quote":
            bf.setLeftMargin(36)
            cf.setFontItalic(True)
            cf.setFontPointSize(dfont.pointSizeF())
            cf.setForeground(QBrush(QColor("#404040")))
        elif name == "Code":
            cf.setFontFamilies(["Consolas", "Courier New", "monospace"])
            cf.setFontPointSize(max(8, dfont.pointSizeF() - 1))
            bf.setBackground(QBrush(QColor("#f2f2f2")))
        else:
            cf.setFontPointSize(dfont.pointSizeF())
        c.setBlockFormat(bf)
        sc = QTextCursor(self.edit.document())
        sc.setPosition(c.selectionStart())
        sc.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        sc.setPosition(c.selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
        sc.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        sc.mergeCharFormat(cf)
        sc.mergeBlockCharFormat(cf)
        c.endEditBlock()
        self.edit.setFocus()

    def _sync_format(self, cf: QTextCharFormat) -> None:
        for a, v in ((self.a_bold, cf.fontWeight() >= 600), (self.a_italic, cf.fontItalic()),
                     (self.a_under, cf.fontUnderline()), (self.a_strike, cf.fontStrikeOut()),
                     (self.a_sup, cf.verticalAlignment() == QTextCharFormat.VerticalAlignment.AlignSuperScript),
                     (self.a_sub, cf.verticalAlignment() == QTextCharFormat.VerticalAlignment.AlignSubScript)):
            a.blockSignals(True)
            a.setChecked(v)
            a.blockSignals(False)
        fams = cf.fontFamilies()
        fam = (fams[0] if fams else None) or self.edit.document().defaultFont().family()
        self.font_box.blockSignals(True)
        self.font_box.setCurrentFont(QFont(fam))
        self.font_box.blockSignals(False)
        size = cf.fontPointSize() or self.edit.document().defaultFont().pointSizeF()
        self.size_box.setEditText(f"{size:g}")

    def _sync_block(self) -> None:
        c = self.edit.textCursor()
        al = self.edit.alignment()
        just = bool(al & Qt.AlignmentFlag.AlignJustify)
        center = bool(al & Qt.AlignmentFlag.AlignHCenter)
        right = bool(al & Qt.AlignmentFlag.AlignRight) and not just
        for a, v in ((self.a_left, not (just or center or right)), (self.a_center, center), (self.a_right, right),
                     (self.a_just, just)):
            a.blockSignals(True)
            a.setChecked(v)
            a.blockSignals(False)
        lst = c.currentList()
        bullet = bool(lst) and lst.format().style() in (QTextListFormat.Style.ListDisc, QTextListFormat.Style.ListCircle,
                                                        QTextListFormat.Style.ListSquare)
        for a, v in ((self.a_bullets, bullet), (self.a_numbers, bool(lst) and not bullet)):
            a.blockSignals(True)
            a.setChecked(v)
            a.blockSignals(False)
        lvl = c.blockFormat().headingLevel()
        self.style_box.blockSignals(True)
        self.style_box.setCurrentText(f"Heading {lvl}" if 1 <= lvl <= 4 else "Normal")
        self.style_box.blockSignals(False)

    # --------------------------------------------------------------- insert
    def _insert_table(self) -> None:
        dlg = TableDialog(self)
        if not dlg.exec():
            return
        tf = QTextTableFormat()
        tf.setCellPadding(4)
        tf.setCellSpacing(0)
        tf.setBorder(1)
        tf.setBorderBrush(QBrush(QColor("#7f7f7f")))
        tf.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        tf.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        if dlg.header.isChecked():
            tf.setHeaderRowCount(1)
        t = self.edit.textCursor().insertTable(dlg.rows.value(), dlg.cols.value(), tf)
        if dlg.header.isChecked():
            for c in range(t.columns()):
                cell = t.cellAt(0, c)
                cf = cell.format()
                cf.setBackground(QBrush(QColor("#dfe7f1")))
                cell.setFormat(cf)

    def _insert_picture(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Insert picture", "",
                                              "Images (*.png *.jpg *.jpeg *.bmp *.gif *.tif *.tiff *.webp *.svg)")
        if path:
            img = QImage(path)
            if img.isNull():
                QMessageBox.warning(self, "Picture", "This picture could not be read.")
                return
            insert_image(self.edit, img, QUrl.fromLocalFile(path).toString())

    def _page_break(self) -> None:
        c = self.edit.textCursor()
        c.insertBlock()
        bf = c.blockFormat()
        bf.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
        c.setBlockFormat(bf)
        self.edit.viewport().update()

    def _insert_link(self) -> None:
        c = self.edit.textCursor()
        url, ok = QInputDialog.getText(self, "Insert link", "Address (URL):", text="https://")
        if not ok or not url.strip():
            return
        cf = QTextCharFormat()
        cf.setAnchor(True)
        cf.setAnchorHref(url.strip())
        cf.setForeground(QBrush(QColor("#0563c1")))
        cf.setFontUnderline(True)
        if c.hasSelection():
            c.mergeCharFormat(cf)
        else:
            c.insertText(url.strip(), cf)

    def _table_op(self, op: str) -> None:
        c = self.edit.textCursor()
        t = c.currentTable()
        if t is None:
            self.statusMessage.emit("Place the cursor in a table first.")
            return
        cell = t.cellAt(c)
        r, col = cell.row(), cell.column()
        if op == "row_above":
            t.insertRows(r, 1)
        elif op == "row_below":
            t.insertRows(r + cell.rowSpan(), 1)
        elif op == "row_del":
            t.removeRows(r, 1) if t.rows() > 1 else t.removeRows(0, 1)
        elif op == "col_left":
            t.insertColumns(col, 1)
        elif op == "col_right":
            t.insertColumns(col + cell.columnSpan(), 1)
        elif op == "col_del":
            t.removeColumns(col, 1)
        elif op == "merge":
            if c.hasSelection():
                t.mergeCells(c)
            else:
                self.statusMessage.emit("Select several cells to merge.")
        elif op == "split":
            t.splitCell(r, col, 1, 1)
        elif op == "shade":
            colr = QColorDialog.getColor(QColor("#dfe7f1"), self, "Cell colour")
            if colr.isValid():
                if c.hasComplexSelection():
                    r0, nr, c0, nc = c.selectedTableCells()
                    cells = [t.cellAt(i, j) for i in range(r0, r0 + nr) for j in range(c0, c0 + nc)]
                else:
                    cells = [cell]
                for ce in cells:
                    f = ce.format()
                    f.setBackground(QBrush(colr))
                    ce.setFormat(f)
        elif op == "delete":
            t.removeRows(0, t.rows())

    # ----------------------------------------------------------- page setup
    def _page_size(self, wmm, hmm) -> None:
        pg = self.edit.page
        landscape = pg.width_mm > pg.height_mm
        pg.width_mm, pg.height_mm = (max(wmm, hmm), min(wmm, hmm)) if landscape else (min(wmm, hmm), max(wmm, hmm))
        self.edit.apply_page()
        self.set_modified(True)

    def _orientation(self, landscape: bool) -> None:
        pg = self.edit.page
        a, b = sorted((pg.width_mm, pg.height_mm))
        pg.width_mm, pg.height_mm = (b, a) if landscape else (a, b)
        self.edit.apply_page()
        self.set_modified(True)

    def _margins(self, m) -> None:
        self.edit.page.margins_mm = m
        self.edit.apply_page()
        self.set_modified(True)

    def _counts(self):
        text = self.edit.document().toPlainText()
        words = len(text.split())
        chars = len(text.replace("\n", ""))
        return words, chars, self.edit.document().blockCount()

    def _word_count(self) -> None:
        w, ch, para = self._counts()
        sel = self.selected_text()
        extra = f"\n\nSelection: {len(sel.split())} words, {len(sel)} characters" if sel else ""
        QMessageBox.information(self, "Word count", f"Words: {w}\nCharacters: {ch}\nParagraphs: {para}{extra}")

    def _emit_count(self) -> None:
        w, ch, _ = self._counts()
        self.statusMessage.emit(f"{w} words, {ch} characters")

    # --------------------------------------------------------------- common
    def show_find(self) -> None:
        if self._find_dlg is None:
            self._find_dlg = FindReplaceDialog(self.edit, self)
        sel = self.selected_text()
        if sel and "\n" not in sel:
            self._find_dlg.find.setText(sel)
        self._find_dlg.show()
        self._find_dlg.raise_()
        self._find_dlg.find.setFocus()
        self._find_dlg.find.selectAll()

    def undo(self) -> None:
        self.edit.undo()

    def redo(self) -> None:
        self.edit.redo()

    def _sel_changed(self) -> None:
        if self.edit.textCursor().hasSelection():
            self._sel_timer.start()

    def selected_text(self) -> str:
        return self.edit.textCursor().selectedText().replace("\u2029", "\n").replace("\u2028", "\n")

    def insert_text(self, text: str) -> None:
        self.edit.textCursor().insertText(text)
        self.edit.setFocus()

    def activated(self) -> None:
        self.edit.setFocus()

    def translate_document(self) -> None:
        from ..core.translate import LANG_NAMES, is_online
        from ..ui.translate_panel import TranslateDocDialog
        dlg = TranslateDocDialog(1, "docx", self)
        dlg.range.setEnabled(False)
        dlg.out_pdf.setText("Same formatting, in a new document")
        dlg.out_docx.hide()
        dlg.out_txt.hide()
        dlg.cover.setEnabled(False)
        if not dlg.exec():
            return
        if not is_online(3.0):
            QMessageBox.warning(self, "Translate", "The translator needs an internet connection.")
            return
        cfg = engine_config()
        cfg["engine"] = dlg.engine.currentData()
        target, source = dlg.dst.currentData(), dlg.src.currentData()
        settings.set("translate/target", target)
        doc = self.edit.document()
        blocks, texts = [], []
        b = doc.begin()
        while b.isValid():
            t = b.text()
            if t.strip() and "￼" not in t:
                blocks.append(b.blockNumber())
                texts.append(t.replace("\u2028", "\n"))
            b = b.next()
        if not texts:
            return
        lang = LANG_NAMES.get(target, target)

        def done(result):
            tab = WordEditor(suggested_name=f"{os.path.splitext(self.title())[0]} ({lang}).docx")
            clone = doc.clone(tab.edit)
            tab.edit.setDocument(clone)
            tab.edit.page = PageSetup(self.edit.page.width_mm, self.edit.page.height_mm, self.edit.page.margins_mm)
            tab.edit.apply_page()
            c = QTextCursor(clone)
            c.beginEditBlock()
            for num, tr in zip(blocks, result):
                blk = clone.findBlockByNumber(num)
                if not blk.isValid() or not tr:
                    continue
                cur = QTextCursor(blk)
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cur.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
                fmt = cur.charFormat()
                cur.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cur.insertText(tr.replace("\n", "\u2028"), fmt)
                if target.split("-")[0] in ("ar", "he", "fa", "ur", "yi", "ps", "sd", "ug"):
                    bf = cur.blockFormat()
                    bf.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
                    cur.setBlockFormat(bf)
            c.endEditBlock()
            clone.modificationChanged.connect(tab.set_modified)
            tab.edit.currentCharFormatChanged.connect(tab._sync_format)
            tab.edit.cursorPositionChanged.connect(tab._sync_block)
            clone.setModified(True)
            tab.set_modified(True)
            self.tabRequested.emit(tab)
        run_with_progress(self, "Translating", "translate_text_document",
                          {"pages_text": texts, "target": target, "source": source, "engine_cfg": cfg}, done)
