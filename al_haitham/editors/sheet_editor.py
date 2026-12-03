"""Spreadsheet tab: a sparse grid with formulas, styles, merges and several sheets."""
from __future__ import annotations

import datetime as _dt
import html
import os
import re

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRect, QSizeF, Qt, QTimer
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPen, QTextDocument,
                           QUndoCommand, QUndoStack)
from PySide6.QtWidgets import (QAbstractItemDelegate, QAbstractItemView, QColorDialog, QComboBox, QFrame,
                               QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTabBar, QTableView, QToolButton, QVBoxLayout, QWidget)

from .. import settings
from ..core.formula import (FUNCTION_NAMES, ErrorValue, Engine, cell_name, col_to_index, index_to_col, literal,
                            to_serial)
from ..core.jobs import run_with_progress
from ..ui import icons, theme
from ..ui.base_tab import BaseTab
from ..ui.dialogs import engine_config
from ..ui.ribbon import Ribbon, make_action
from .xlsx_io import (DEFAULT_COL_W, DEFAULT_ROW_H, SheetData, WorkbookData, format_value, load_csv, load_xlsx,
                      save_csv, save_xlsx)

NUMBER_FORMATS = [("General", "General"), ("Number (0.00)", "0.00"), ("Thousands (#,##0)", "#,##0"),
                  ("Thousands (#,##0.00)", "#,##0.00"), ("Percent (0%)", "0%"), ("Percent (0.00%)", "0.00%"),
                  ("Currency ($)", "$#,##0.00"), ("Currency (€)", "#,##0.00 €"), ("Date (yyyy-mm-dd)", "yyyy-mm-dd"),
                  ("Date (dd.mm.yyyy)", "dd.mm.yyyy"), ("Date (m/d/yyyy)", "m/d/yyyy"), ("Time (hh:mm)", "hh:mm"),
                  ("Date and time", "yyyy-mm-dd hh:mm"), ("Scientific", "0.00E+00"), ("Text", "@")]
COMMON_FUNCS = ["SUM", "AVERAGE", "COUNT", "COUNTA", "MIN", "MAX", "IF", "IFERROR", "SUMIF", "COUNTIF", "VLOOKUP",
                "XLOOKUP", "INDEX", "MATCH", "ROUND", "CONCAT", "TEXT", "LEFT", "RIGHT", "LEN", "TODAY", "NOW"]

_REF = re.compile(r"(?<![A-Za-z0-9_.])(\$?)([A-Za-z]{1,3})(\$?)(\d{1,7})(?![A-Za-z0-9_(])")


def _map_refs(raw: str, fn) -> str:
    """Apply fn(col_abs, col, row_abs, row) -> str | None to each A1 reference outside string literals."""
    parts = re.split(r'("(?:[^"]|"")*")', raw)
    for i in range(0, len(parts), 2):
        def rep(m):
            ca, col, ra, row = m.group(1), m.group(2), m.group(3), m.group(4)
            try:
                c = col_to_index(col.upper())
            except Exception:
                return m.group(0)
            if c > 16383:
                return m.group(0)
            out = fn(bool(ca), c, bool(ra), int(row) - 1)
            return m.group(0) if out is None else out
        parts[i] = _REF.sub(rep, parts[i])
    return "".join(parts)


def shift_formula(raw, dr: int, dc: int):
    """Move the relative references of a formula (copy/paste, fill)."""
    if not (isinstance(raw, str) and raw.startswith("=")):
        return raw

    def fn(ca, c, ra, r):
        nc = c if ca else c + dc
        nr = r if ra else r + dr
        if nc < 0 or nr < 0:
            return "#REF!"
        return f"{'$' if ca else ''}{index_to_col(nc)}{'$' if ra else ''}{nr + 1}"
    return _map_refs(raw, fn)


def adjust_formula(raw, axis: str, at: int, n: int):
    """References after an inserted (n > 0) or deleted (n < 0) row/column block move with the cells."""
    if not (isinstance(raw, str) and raw.startswith("=")):
        return raw

    def fn(ca, c, ra, r):
        v = r if axis == "row" else c
        if n < 0 and at <= v < at - n:
            return "#REF!"
        if v >= at:
            v += n
        nr, nc = (v, c) if axis == "row" else (r, v)
        return f"{'$' if ca else ''}{index_to_col(nc)}{'$' if ra else ''}{nr + 1}"
    return _map_refs(raw, fn)


def normalize_input(text: str):
    """Typed text -> (raw value, number format to apply or None)."""
    t = text.strip()
    if not t or t.startswith("=") or t.startswith("'"):
        return text, None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    fmt = "yyyy-mm-dd"
    if not m:
        m2 = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", t)
        if m2:
            m, fmt = (m2.group(3), m2.group(2), m2.group(1)), "dd.mm.yyyy"
        else:
            m3 = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
            if m3:
                m, fmt = (m3.group(3), m3.group(1), m3.group(2)), "m/d/yyyy"
    else:
        m = m.groups()
    if m:
        try:
            return to_serial(_dt.datetime(int(m[0]), int(m[1]), int(m[2]))), fmt
        except ValueError:
            return text, None
    if re.fullmatch(r"-?\d+(\.\d+)?%", t):
        return t, "0%" if "." not in t else "0.00%"
    return text, None


# ==========================================================================
# undo commands
# ==========================================================================

class CellsCommand(QUndoCommand):
    def __init__(self, ed, sheet: SheetData, changes: dict, text="Edit cells"):
        super().__init__(text)
        self.ed, self.sheet, self.changes = ed, sheet, changes

    def redo(self):
        self.ed._apply(self.sheet, {k: v[1] for k, v in self.changes.items()})

    def undo(self):
        self.ed._apply(self.sheet, {k: v[0] for k, v in self.changes.items()})


class StyleCommand(QUndoCommand):
    def __init__(self, ed, sheet: SheetData, changes: dict, text="Format cells"):
        super().__init__(text)
        self.ed, self.sheet, self.changes = ed, sheet, changes

    def redo(self):
        self.ed._apply_styles(self.sheet, {k: v[1] for k, v in self.changes.items()})

    def undo(self):
        self.ed._apply_styles(self.sheet, {k: v[0] for k, v in self.changes.items()})


def _snap(sheet: SheetData):
    return (dict(sheet.cells), {k: dict(v) for k, v in sheet.styles.items()}, list(sheet.merges),
            dict(sheet.col_widths), dict(sheet.row_heights))


class SnapshotCommand(QUndoCommand):
    """Whole-sheet before/after state (structure changes: rows, columns, sort, merge)."""

    def __init__(self, ed, sheets: list[SheetData], before: list, after: list, text: str):
        super().__init__(text)
        self.ed, self.sheets, self.before, self.after = ed, sheets, before, after
        self._first = True

    def _restore(self, states):
        for sh, st in zip(self.sheets, states):
            sh.cells, sh.styles, sh.merges, sh.col_widths, sh.row_heights = (
                dict(st[0]), {k: dict(v) for k, v in st[1].items()}, list(st[2]), dict(st[3]), dict(st[4]))
            sh.cached.clear()
        self.ed._structure_changed()

    def redo(self):
        if self._first:
            self._first = False  # the change was already made
            return
        self._restore(self.after)

    def undo(self):
        self._restore(self.before)


# ==========================================================================
# model / view
# ==========================================================================

class SheetModel(QAbstractTableModel):
    def __init__(self, ed: "SheetEditor"):
        super().__init__(ed)
        self.ed = ed
        self.sheet: SheetData | None = None
        self._rows = 1000
        self._cols = 40
        self._fonts: dict = {}

    def set_sheet(self, sheet: SheetData):
        self.beginResetModel()
        self.sheet = sheet
        r, c = sheet.used_size()
        self._rows = max(1000, r + 200)
        self._cols = max(40, c + 10)
        self.endResetModel()

    def ensure(self, rows: int, cols: int):
        if rows > self._rows:
            self.beginInsertRows(QModelIndex(), self._rows, rows + 199)
            self._rows = rows + 200
            self.endInsertRows()
        if cols > self._cols:
            self.beginInsertColumns(QModelIndex(), self._cols, cols + 9)
            self._cols = cols + 10
            self.endInsertColumns()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._rows

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self._cols

    def canFetchMore(self, parent):
        return not parent.isValid() and self._rows < 1_048_576

    def fetchMore(self, parent):
        n = min(1000, 1_048_576 - self._rows)
        self.beginInsertRows(QModelIndex(), self._rows, self._rows + n - 1)
        self._rows += n
        self.endInsertRows()

    def value(self, r: int, c: int):
        sh = self.sheet
        v = self.ed.engine.value(sh.name, r, c)
        if isinstance(v, ErrorValue) and str(v) == "#NAME?" and (r, c) in sh.cached:
            return sh.cached[(r, c)]
        return v

    def font_for(self, st: dict) -> QFont:
        key = (st.get("bold"), st.get("italic"), st.get("underline"), st.get("strike"), st.get("size"), st.get("font"))
        f = self._fonts.get(key)
        if f is None:
            f = QFont(st.get("font") or "Calibri")
            f.setPointSizeF(float(st.get("size") or 11))
            f.setBold(bool(st.get("bold")))
            f.setItalic(bool(st.get("italic")))
            f.setUnderline(bool(st.get("underline")))
            f.setStrikeOut(bool(st.get("strike")))
            self._fonts[key] = f
        return f

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self.sheet is None:
            return None
        key = (index.row(), index.column())
        sh = self.sheet
        if role == Qt.ItemDataRole.DisplayRole:
            if key not in sh.cells:
                return None
            raw = sh.cells[key]
            if isinstance(raw, str) and raw.startswith("'"):
                return raw[1:]
            st = sh.styles.get(key)
            return format_value(self.value(*key), st.get("numfmt") if st else None)
        if role == Qt.ItemDataRole.EditRole:
            raw = sh.cells.get(key)
            if raw is None:
                return ""
            if isinstance(raw, bool):
                return "TRUE" if raw else "FALSE"
            if isinstance(raw, float):
                st = sh.styles.get(key) or {}
                fmt = st.get("numfmt") or ""
                if fmt and any(ch in fmt.lower() for ch in "dy") and "0" not in fmt:
                    return format_value(raw, fmt)
                return repr(raw) if not raw.is_integer() else str(int(raw))
            return str(raw)
        st = sh.styles.get(key)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            h = st.get("halign") if st else None
            if h is None:
                if key not in sh.cells:
                    return None
                v = self.value(*key)
                h = "right" if isinstance(v, (int, float)) and not isinstance(v, bool) else (
                    "center" if isinstance(v, (bool, ErrorValue)) else "left")
            ha = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
                  "right": Qt.AlignmentFlag.AlignRight, "justify": Qt.AlignmentFlag.AlignJustify}.get(h, Qt.AlignmentFlag.AlignLeft)
            va = {"top": Qt.AlignmentFlag.AlignTop, "center": Qt.AlignmentFlag.AlignVCenter}.get(
                (st or {}).get("valign"), Qt.AlignmentFlag.AlignBottom)
            return int(ha | va)
        if role == Qt.ItemDataRole.FontRole:
            return self.font_for(st or {})
        if not st:
            return None
        if role == Qt.ItemDataRole.ForegroundRole and st.get("color"):
            return QBrush(QColor(st["color"]))
        if role == Qt.ItemDataRole.BackgroundRole and st.get("fill"):
            return QBrush(QColor(st["fill"]))
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        self.ed.set_input(index.row(), index.column(), str(value))
        return True

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole:
            return index_to_col(section) if orientation == Qt.Orientation.Horizontal else str(section + 1)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignCenter)
        return None

    def flags(self, index):
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEditable

    def refresh(self):
        if self._rows and self._cols:
            self.dataChanged.emit(self.index(0, 0), self.index(self._rows - 1, self._cols - 1))


class CellDelegate(QStyledItemDelegate):
    def __init__(self, ed):
        super().__init__(ed)
        self.ed = ed

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        st = self.ed.sheet.styles.get((index.row(), index.column())) if self.ed.sheet else None
        if st and st.get("wrap"):
            option.features |= option.ViewItemFeature.WrapText
        else:
            option.features &= ~option.ViewItemFeature.WrapText
            option.textElideMode = Qt.TextElideMode.ElideNone
            avail = option.rect.width() - 2 * self._text_x()
            if option.text and avail > 0 and self.ed.sheet is not None:
                v = self.ed.model.value(index.row(), index.column())
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    fm = QFontMetrics(option.font)
                    if fm.horizontalAdvance(option.text) > avail:   # never show a cut-off number
                        option.text = "#" * max(1, avail // max(1, fm.horizontalAdvance("#")))

    OVERFLOW_SCAN = 30   # how far left an empty cell looks for text spilling into it

    def _spill_source(self, r: int, c: int):
        """The text cell to the left whose text runs into the empty cell (r, c), as in Excel."""
        sh = self.ed.sheet
        cells = sh.cells
        for c0 in range(c - 1, max(-1, c - 1 - self.OVERFLOW_SCAN), -1):
            if (r, c0) not in cells:
                continue
            st = sh.styles.get((r, c0)) or {}
            if st.get("wrap") or st.get("halign") not in (None, "left"):
                return None
            idx = self.ed.model.index(r, c0)
            al = idx.data(Qt.ItemDataRole.TextAlignmentRole)
            if al is None or not (int(al) & int(Qt.AlignmentFlag.AlignLeft)):
                return None   # numbers (right-aligned) never spill
            return idx
        return None

    def _text_x(self) -> int:
        st = self.ed.view.style()
        return st.pixelMetric(st.PixelMetric.PM_FocusFrameHMargin, None, self.ed.view) + 1

    def _draw_line(self, painter, clip, src, x: int, top: int, height: int, text: str, font) -> None:
        fg = src.data(Qt.ItemDataRole.ForegroundRole)
        painter.save()
        painter.setClipRect(clip)
        painter.setFont(font)
        painter.setPen(fg.color() if isinstance(fg, QBrush) else (fg if isinstance(fg, QColor) else QColor("black")))
        va = int(src.data(Qt.ItemDataRole.TextAlignmentRole)) & int(Qt.AlignmentFlag.AlignVertical_Mask)
        painter.drawText(QRect(x, top, 100000, height), int(Qt.AlignmentFlag.AlignLeft) | va |
                         int(Qt.TextFlag.TextSingleLine), text)
        painter.restore()

    def _spills(self, index, option) -> bool:
        """A left-aligned, unwrapped text cell whose text is wider than the cell, with an empty neighbour."""
        sh = self.ed.sheet
        r, c = index.row(), index.column()
        if (r, c + 1) in sh.cells or c + 1 >= self.ed.model.columnCount():
            return False
        st = sh.styles.get((r, c)) or {}
        if st.get("wrap") or st.get("halign") not in (None, "left"):
            return False
        al = index.data(Qt.ItemDataRole.TextAlignmentRole)
        if al is None or not (int(al) & int(Qt.AlignmentFlag.AlignLeft)):
            return False
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        font = index.data(Qt.ItemDataRole.FontRole) or option.font
        return bool(text) and QFontMetrics(font).horizontalAdvance(text) + 2 * self._text_x() > option.rect.width()

    def paint(self, painter, option, index):
        sh = self.ed.sheet
        if sh is not None and (index.row(), index.column()) in sh.cells and self._spills(index, option):
            # Draw the text with the same routine the neighbours use for the spilled part, so it lines up.
            opt = QStyleOptionViewItem(option)
            self.initStyleOption(opt, index)
            opt.text = ""
            w = self.ed.view
            w.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, w)
            self._draw_line(painter, option.rect, index, option.rect.x() + self._text_x(), option.rect.y(),
                            option.rect.height(), index.data(Qt.ItemDataRole.DisplayRole),
                            index.data(Qt.ItemDataRole.FontRole) or option.font)
        else:
            super().paint(painter, option, index)
        if sh is not None and (index.row(), index.column()) not in sh.cells:
            src = self._spill_source(index.row(), index.column())
            if src is not None:
                text = src.data(Qt.ItemDataRole.DisplayRole) or ""
                font = src.data(Qt.ItemDataRole.FontRole) or option.font
                x = self.ed.view.visualRect(src).x() + self._text_x()
                if text and x + QFontMetrics(font).horizontalAdvance(text) > option.rect.x():
                    self._draw_line(painter, option.rect, src, x, option.rect.y(), option.rect.height(), text, font)
        st = sh.styles.get((index.row(), index.column())) if sh else None
        if st and st.get("border"):
            painter.save()
            painter.setPen(QPen(QColor("#404040"), 1))
            painter.drawRect(option.rect.adjusted(0, 0, -1, -1))
            painter.restore()

    def createEditor(self, parent, option, index):
        e = QLineEdit(parent)
        e.setFrame(False)
        e.setStyleSheet("QLineEdit { background: white; color: black; border: 2px solid #13DFA8; padding: 0 2px; }")
        return e


class SheetView(QTableView):
    def __init__(self, ed: "SheetEditor"):
        super().__init__(ed)
        self.ed = ed
        self.setObjectName("sheet")
        self.setStyleSheet("QTableView#sheet { background: white; color: black; gridline-color: #d9d9d9; "
                           "selection-background-color: rgba(19, 223, 168, 55); selection-color: black; border: none; }"
                           "QTableView#sheet QTableCornerButton::section { background: palette(window); }")
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed |
                             QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.horizontalHeader().setDefaultSectionSize(DEFAULT_COL_W)
        self.verticalHeader().setDefaultSectionSize(DEFAULT_ROW_H)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.verticalHeader().setMinimumWidth(44)
        self.horizontalHeader().setHighlightSections(True)
        self.setWordWrap(False)
        self.setCornerButtonEnabled(True)

    def closeEditor(self, editor, hint):
        super().closeEditor(editor, hint)
        if hint == QAbstractItemDelegate.EndEditHint.SubmitModelCache:
            self._move(1, 0)

    def _move(self, dr, dc):
        cur = self.currentIndex()
        if not cur.isValid():
            return
        r = cur.row() + dr
        if dr > 0:  # step past a merged block
            r = cur.row() + max(1, self.rowSpan(cur.row(), cur.column()))
        idx = self.model().index(max(0, r), max(0, cur.column() + dc))
        if idx.isValid():
            self.setCurrentIndex(idx)

    def keyPressEvent(self, e):
        k = e.key()
        if self.state() != QAbstractItemView.State.EditingState:
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._move(-1 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1, 0)
                return
            if k in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and not e.modifiers():
                if k == Qt.Key.Key_Backspace:
                    self.ed.clear_selection()
                    self.edit(self.currentIndex())
                else:
                    self.ed.clear_selection()
                return
            if e.matches(QKeySequence.StandardKey.Copy):
                self.ed.copy()
                return
            if e.matches(QKeySequence.StandardKey.Cut):
                self.ed.cut()
                return
            if e.matches(QKeySequence.StandardKey.Paste):
                self.ed.paste()
                return
        super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        cur = self.currentIndex()
        if cur.isValid():
            r = self.visualRect(cur)
            rs, cs = self.rowSpan(cur.row(), cur.column()), self.columnSpan(cur.row(), cur.column())
            if rs > 1 or cs > 1:
                r = QRect(r.topLeft(), self.visualRect(self.model().index(cur.row() + rs - 1, cur.column() + cs - 1)).bottomRight())
            p = QPainter(self.viewport())
            p.setPen(QPen(QColor(theme.ACCENT).darker(115), 2))
            p.drawRect(r.adjusted(0, 0, -1, -1))
            p.end()


# ==========================================================================
# the editor tab
# ==========================================================================

class SheetEditor(BaseTab):
    kind = "sheet"
    file_filter = "Excel workbook (*.xlsx);;CSV (comma separated) (*.csv);;Text (tab separated) (*.tsv)"
    default_ext = ".xlsx"

    def __init__(self, path: str | None = None, parent=None, suggested_name: str = "Book.xlsx"):
        super().__init__(parent)
        self.suggested_name = suggested_name
        self.book = WorkbookData()
        self.engine = Engine(self.book)
        self.undo_stack = QUndoStack(self)
        self.undo_stack.cleanChanged.connect(lambda clean: self.set_modified(not clean))
        self._clip = None
        self._clip_text = None
        self.model = SheetModel(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._build_formula_bar())
        self.view = SheetView(self)
        self.view.setModel(self.model)
        self.view.setItemDelegate(CellDelegate(self))
        lay.addWidget(self.view, 1)
        bottom = QFrame()
        bottom.setObjectName("panel")
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(4, 0, 4, 0)
        add = QToolButton()
        add.setIcon(icons.icon("plus"))
        add.setProperty("iconName", "plus")
        add.setToolTip("New sheet")
        add.clicked.connect(self.add_sheet)
        bl.addWidget(add)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.tabs.tabMoved.connect(self._tab_moved)
        self.tabs.tabBarDoubleClicked.connect(self.rename_sheet)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._tab_menu)
        bl.addWidget(self.tabs, 1)
        self.stat = QLabel("")
        self.stat.setObjectName("muted")
        bl.addWidget(self.stat)
        lay.addWidget(bottom)
        self.view.selectionModel().currentChanged.connect(self._current_changed)
        self.view.selectionModel().selectionChanged.connect(self._selection_changed)
        self.view.horizontalHeader().sectionResized.connect(self._col_resized)
        self.view.verticalHeader().sectionResized.connect(self._row_resized)
        self._build_ribbon()
        if path:
            self.load(path)
        self._rebuild_tabs()
        self.set_sheet(0)

    @property
    def sheet(self) -> SheetData:
        return self.model.sheet

    # ------------------------------------------------------------------ IO
    def load(self, path: str) -> None:
        ext = os.path.splitext(path)[1].lower()
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if ext in (".csv", ".tsv", ".txt"):
                self.book = load_csv(path)
                self.path = None
                self.suggested_name = os.path.splitext(os.path.basename(path))[0] + ".xlsx"
                self._csv_source = path
            else:
                self.book = load_xlsx(path)
                self.path = path if ext == ".xlsx" else None
                if self.path is None:
                    self.suggested_name = os.path.splitext(os.path.basename(path))[0] + ".xlsx"
        finally:
            QApplication.restoreOverrideCursor()
        self.engine = Engine(self.book)
        self.titleChanged.emit()

    def save(self) -> bool:
        if not self.path:
            return self.save_as()
        return self.save_to(self.path)

    def save_to(self, path: str) -> bool:
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext in (".csv", ".tsv", ".txt"):
                if len(self.book.sheets) > 1:
                    QMessageBox.information(self, "Save", "CSV keeps only the current sheet, without formatting.")
                save_csv(self.sheet, path, lambda r, c: self.model.data(self.model.index(r, c)) or "",
                         delimiter="\t" if ext == ".tsv" else ",")
                if ext != ".xlsx":
                    self.statusMessage.emit(f"Saved {os.path.basename(path)}")
                    return True
            elif ext == ".pdf":
                self._write_pdf(path)
                return True
            else:
                save_xlsx(self.book, path)
        except PermissionError:
            QMessageBox.critical(self, "Save", "The file is open in another program or read-only.")
            return False
        except Exception as e:
            QMessageBox.critical(self, "Save", f"Could not save the file:\n{e}")
            return False
        self.undo_stack.setClean()
        self.set_modified(False)
        self.statusMessage.emit(f"Saved {os.path.basename(path)}")
        return True

    # --------------------------------------------------------- formula bar
    def _build_formula_bar(self):
        bar = QFrame()
        bar.setObjectName("formulaBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(6, 4, 6, 4)
        self.name_box = QLineEdit()
        self.name_box.setFixedWidth(90)
        self.name_box.setToolTip("Cell address – type e.g. B12 and press Enter to jump")
        self.name_box.returnPressed.connect(self._goto_name)
        h.addWidget(self.name_box)
        fx = QLabel("fx")
        fx.setObjectName("muted")
        fx.setStyleSheet("font-style: italic; font-weight: 600; padding: 0 6px;")
        h.addWidget(fx)
        self.formula = QLineEdit()
        self.formula.setPlaceholderText("Value or formula, e.g. =SUM(A1:A10)")
        self.formula.returnPressed.connect(self._commit_formula)
        h.addWidget(self.formula, 1)
        return bar

    def _goto_name(self):
        t = self.name_box.text().strip().upper()
        m = re.fullmatch(r"([A-Z]{1,3})(\d+)", t)
        if not m:
            return
        r, c = int(m.group(2)) - 1, col_to_index(m.group(1))
        self.model.ensure(r + 1, c + 1)
        idx = self.model.index(r, c)
        self.view.setCurrentIndex(idx)
        self.view.scrollTo(idx)
        self.view.setFocus()

    def _commit_formula(self):
        cur = self.view.currentIndex()
        if cur.isValid():
            self.set_input(cur.row(), cur.column(), self.formula.text())
            self.view.setFocus()
            self.view._move(1, 0)

    def _current_changed(self, cur, _prev):
        if not cur.isValid():
            return
        self.name_box.setText(cell_name(cur.row(), cur.column()))
        self.formula.setText(self.model.data(cur, Qt.ItemDataRole.EditRole) or "")
        self._sync_style_buttons()

    def _selection_changed(self, *_):
        cells = self._selected_keys(limit=200000)
        nums = []
        for k in cells:
            if k in self.sheet.cells:
                v = self.model.value(*k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    nums.append(v)
        if len(cells) > 1 and nums:
            s = sum(nums)
            self.stat.setText(f"Sum: {format_value(s, None)}    Average: {format_value(s / len(nums), None)}    Count: {len(nums)}")
        else:
            self.stat.setText("")
        if len(cells) > 1:
            QTimer.singleShot(0, lambda: self.selectionTextChanged.emit(self.selected_text()))

    # ---------------------------------------------------------------- sheets
    def _rebuild_tabs(self):
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for s in self.book.sheets:
            self.tabs.addTab(s.name)
        self.tabs.blockSignals(False)

    def set_sheet(self, i: int):
        i = max(0, min(i, len(self.book.sheets) - 1))
        sh = self.book.sheets[i]
        self.model.set_sheet(sh)
        v = self.view
        v.clearSpans()
        for r0, c0, r1, c1 in sh.merges:
            v.setSpan(r0, c0, r1 - r0 + 1, c1 - c0 + 1)
        hh, vh = v.horizontalHeader(), v.verticalHeader()
        hh.blockSignals(True)
        vh.blockSignals(True)
        for c in range(self.model.columnCount()):
            hh.resizeSection(c, sh.col_widths.get(c, DEFAULT_COL_W))
        sizes: dict[int, float] = {}
        for (r, _c), st in sh.styles.items():
            if st.get("size") and float(st["size"]) > sizes.get(r, 0):
                sizes[r] = float(st["size"])
        auto = {r: self._auto_height(sh, r, sizes) for r in sizes if r not in sh.row_heights}
        auto = {r: h for r, h in auto.items() if h != DEFAULT_ROW_H}
        rows = set(sh.row_heights) | set(auto) | set(getattr(self, "_sized_rows", set()))
        for r in rows:
            if r < self.model.rowCount():
                vh.resizeSection(r, sh.row_heights.get(r, auto.get(r, DEFAULT_ROW_H)))
        self._sized_rows = set(sh.row_heights) | set(auto)
        hh.blockSignals(False)
        vh.blockSignals(False)
        if self.tabs.currentIndex() != i:
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(i)
            self.tabs.blockSignals(False)
        v.setCurrentIndex(self.model.index(0, 0))

    def _tab_changed(self, i):
        if i >= 0:
            self.set_sheet(i)

    def _tab_moved(self, frm, to):
        s = self.book.sheets.pop(frm)
        self.book.sheets.insert(to, s)
        self.set_modified(True)

    def add_sheet(self):
        sh = SheetData(self.book.unique_name(f"Sheet{len(self.book.sheets) + 1}"))
        self.book.sheets.append(sh)
        self._rebuild_tabs()
        self.set_sheet(len(self.book.sheets) - 1)
        self.set_modified(True)

    def rename_sheet(self, i=None):
        i = self.tabs.currentIndex() if i is None or i < 0 else i
        sh = self.book.sheets[i]
        name, ok = QInputDialog.getText(self, "Rename sheet", "Name:", text=sh.name)
        name = name.strip()[:31]
        if ok and name and name != sh.name:
            if any(s.name.lower() == name.lower() for s in self.book.sheets if s is not sh):
                QMessageBox.warning(self, "Rename sheet", "A sheet with this name already exists.")
                return
            old = sh.name
            sh.name = name
            for s in self.book.sheets:  # keep references from other formulas working
                for k, raw in list(s.cells.items()):
                    if isinstance(raw, str) and raw.startswith("=") and old.lower() in raw.lower():
                        s.cells[k] = re.sub(rf"(?i)'?{re.escape(old)}'?!", f"'{name}'!" if " " in name else f"{name}!", raw)
            self.tabs.setTabText(i, name)
            self.engine.invalidate()
            self.set_modified(True)

    def _tab_menu(self, pos):
        i = self.tabs.tabAt(pos)
        if i < 0:
            return
        m = QMenu(self)
        m.addAction("Rename…", lambda: self.rename_sheet(i))
        m.addAction("Duplicate", lambda: self._duplicate_sheet(i))
        a = m.addAction("Delete", lambda: self._delete_sheet(i))
        a.setEnabled(len(self.book.sheets) > 1)
        m.exec(self.tabs.mapToGlobal(pos))

    def _duplicate_sheet(self, i):
        sh = self.book.sheets[i]
        self.book.sheets.insert(i + 1, sh.copy(self.book.unique_name(sh.name)))
        self._rebuild_tabs()
        self.set_sheet(i + 1)
        self.set_modified(True)

    def _delete_sheet(self, i):
        if len(self.book.sheets) <= 1:
            return
        if QMessageBox.question(self, "Delete sheet", f"Delete “{self.book.sheets[i].name}”? This cannot be undone.") \
                != QMessageBox.StandardButton.Yes:
            return
        self.book.sheets.pop(i)
        self.undo_stack.clear()
        self.engine.invalidate()
        self._rebuild_tabs()
        self.set_sheet(max(0, i - 1))
        self.set_modified(True)

    # -------------------------------------------------------------- editing
    def _apply(self, sheet: SheetData, values: dict) -> None:
        for (r, c), raw in values.items():
            sheet.set_raw(r, c, raw)
        self.engine.invalidate()
        if sheet is self.sheet:
            mr = max((k[0] for k in values), default=0)
            mc = max((k[1] for k in values), default=0)
            self.model.ensure(mr + 1, mc + 1)
            self.model.refresh()
            cur = self.view.currentIndex()
            if cur.isValid():
                self.formula.setText(self.model.data(cur, Qt.ItemDataRole.EditRole) or "")

    def _apply_styles(self, sheet: SheetData, styles: dict) -> None:
        for k, st in styles.items():
            if st:
                sheet.styles[k] = dict(st)
            else:
                sheet.styles.pop(k, None)
        if sheet is self.sheet:
            self.model.refresh()
            self._fit_rows({r for r, _c in styles})
            self._sync_style_buttons()

    def _auto_height(self, sh: SheetData, r: int, sizes: dict | None = None) -> int:
        """Row height that fits the largest font in the row (rows sized by the user keep theirs)."""
        size = (sizes or {}).get(r)
        if size is None:
            size = max((float(st.get("size") or 11) for (rr, _c), st in sh.styles.items() if rr == r), default=11.0)
        return max(DEFAULT_ROW_H, round(size * 96 / 72 * 1.25 + 6))

    def _fit_rows(self, rows) -> None:
        sh, vh = self.sheet, self.view.verticalHeader()
        vh.blockSignals(True)
        for r in rows:
            if r not in sh.row_heights and r < self.model.rowCount():
                vh.resizeSection(r, self._auto_height(sh, r))
                self._sized_rows.add(r)
        vh.blockSignals(False)

    def _structure_changed(self):
        self.engine.invalidate()
        i = self.book.sheets.index(self.sheet) if self.sheet in self.book.sheets else 0
        cur = self.view.currentIndex()
        self.set_sheet(i)
        if cur.isValid():
            self.view.setCurrentIndex(self.model.index(cur.row(), cur.column()))

    def set_cells(self, values: dict, text="Edit cells", sheet: SheetData | None = None) -> None:
        sheet = sheet or self.sheet
        changes = {k: (sheet.cells.get(k), v if v != "" else None) for k, v in values.items()}
        changes = {k: v for k, v in changes.items() if v[0] != v[1]}
        if changes:
            self.undo_stack.push(CellsCommand(self, sheet, changes, text))

    def set_input(self, r: int, c: int, text: str) -> None:
        raw, fmt = normalize_input(text)
        if isinstance(raw, str) and raw.startswith("=") and len(raw) > 1:
            raw = re.sub(r"(?<![A-Za-z0-9_.\"])([a-z][a-z0-9.]*)\(", lambda m: m.group(1).upper() + "(", raw)
        self.undo_stack.beginMacro("Edit cell")
        self.set_cells({(r, c): raw})
        if fmt and not (self.sheet.styles.get((r, c)) or {}).get("numfmt"):
            self._style_keys([(r, c)], {"numfmt": fmt})
        self.undo_stack.endMacro()

    def _selected_keys(self, limit=100000) -> list[tuple[int, int]]:
        sel = self.view.selectionModel().selection()
        out = []
        used_r, used_c = self.sheet.used_size()
        for rng in sel:
            r1 = rng.bottom()
            c1 = rng.right()
            if rng.height() > 5000:   # whole columns: only the used part
                r1 = min(r1, rng.top() + max(used_r, 1) - 1)
            if rng.width() > 500:
                c1 = min(c1, rng.left() + max(used_c, 1) - 1)
            for r in range(rng.top(), r1 + 1):
                for c in range(rng.left(), c1 + 1):
                    out.append((r, c))
                    if len(out) >= limit:
                        return out
        if not out and self.view.currentIndex().isValid():
            cur = self.view.currentIndex()
            out.append((cur.row(), cur.column()))
        return out

    def _sel_bounds(self):
        keys = self._selected_keys()
        if not keys:
            return 0, 0, 0, 0
        rs = [k[0] for k in keys]
        cs = [k[1] for k in keys]
        return min(rs), min(cs), max(rs), max(cs)

    def clear_selection(self):
        keys = [k for k in self._selected_keys() if k in self.sheet.cells]
        self.set_cells({k: None for k in keys}, "Clear")

    # -------------------------------------------------------------- styles
    def _style_keys(self, keys, updates: dict, text="Format cells"):
        changes = {}
        for k in keys:
            old = self.sheet.styles.get(k)
            new = dict(old or {})
            for name, val in updates.items():
                if val in (None, False, "", "General"):
                    new.pop(name, None)
                else:
                    new[name] = val
            if (old or {}) != new:
                changes[k] = (dict(old) if old else None, new or None)
        if changes:
            self.undo_stack.push(StyleCommand(self, self.sheet, changes, text))

    def style(self, **updates):
        self._style_keys(self._selected_keys(), updates)
        self.view.setFocus()

    def _toggle(self, name: str, on: bool):
        self.style(**{name: on})

    def _cur_style(self) -> dict:
        cur = self.view.currentIndex()
        return (self.sheet.styles.get((cur.row(), cur.column())) or {}) if cur.isValid() and self.sheet else {}

    def _sync_style_buttons(self):
        st = self._cur_style()
        for a, key in ((self.a_bold, "bold"), (self.a_italic, "italic"), (self.a_under, "underline"),
                       (self.a_wrap, "wrap")):
            a.blockSignals(True)
            a.setChecked(bool(st.get(key)))
            a.blockSignals(False)
        self.size_box.blockSignals(True)
        self.size_box.setEditText(f"{st.get('size', 11):g}")
        self.size_box.blockSignals(False)
        fmt = st.get("numfmt", "General")
        self.fmt_box.blockSignals(True)
        i = self.fmt_box.findData(fmt)
        if i < 0:
            self.fmt_box.setEditText(fmt) if self.fmt_box.isEditable() else None
        else:
            self.fmt_box.setCurrentIndex(i)
        self.fmt_box.blockSignals(False)

    def _color(self, key: str):
        cur = self._cur_style().get(key)
        c = QColorDialog.getColor(QColor(cur or ("#000000" if key == "color" else "#ffff00")), self,
                                  "Text colour" if key == "color" else "Fill colour")
        if c.isValid():
            self.style(**{key: c.name()})

    # -------------------------------------------------------- clipboard
    def copy(self, cut=False):
        r0, c0, r1, c1 = self._sel_bounds()
        data, styles, lines = {}, {}, []
        for r in range(r0, r1 + 1):
            row = []
            for c in range(c0, c1 + 1):
                raw = self.sheet.cells.get((r, c))
                if raw is not None:
                    data[(r - r0, c - c0)] = raw
                st = self.sheet.styles.get((r, c))
                if st:
                    styles[(r - r0, c - c0)] = dict(st)
                row.append(str(self.model.data(self.model.index(r, c)) or ""))
            lines.append("\t".join(row))
        text = "\n".join(lines)
        self._clip = (r0, c0, r1 - r0 + 1, c1 - c0 + 1, data, styles)
        self._clip_text = text
        QGuiApplication.clipboard().setText(text)
        if cut:
            self.undo_stack.beginMacro("Cut")
            self.set_cells({(r0 + dr, c0 + dc): None for (dr, dc) in data})
            self._style_keys([(r0 + dr, c0 + dc) for (dr, dc) in styles],
                             {k: None for k in ("bold", "italic", "underline", "strike", "size", "font", "color",
                                                "fill", "halign", "valign", "wrap", "numfmt", "border")})
            self.undo_stack.endMacro()
            self._clip = (r0, c0, r1 - r0 + 1, c1 - c0 + 1, data, styles, "cut")

    def cut(self):
        self.copy(cut=True)

    def paste(self):
        cur = self.view.currentIndex()
        if not cur.isValid():
            return
        tr, tc = cur.row(), cur.column()
        text = QGuiApplication.clipboard().text()
        self.undo_stack.beginMacro("Paste")
        if self._clip and text == self._clip_text:
            r0, c0, h, w, data, styles = self._clip[:6]
            moved = len(self._clip) > 6
            vals = {}
            for (dr, dc), raw in data.items():
                vals[(tr + dr, tc + dc)] = raw if moved else shift_formula(raw, tr - r0, tc - c0)
            for dr in range(h):
                for dc in range(w):
                    vals.setdefault((tr + dr, tc + dc), None)
            self.set_cells(vals, "Paste")
            changes = {}
            for dr in range(h):
                for dc in range(w):
                    k = (tr + dr, tc + dc)
                    old = self.sheet.styles.get(k)
                    new = styles.get((dr, dc))
                    if old != new:
                        changes[k] = (dict(old) if old else None, dict(new) if new else None)
            if changes:
                self.undo_stack.push(StyleCommand(self, self.sheet, changes, "Paste formats"))
        elif text:
            rows = text.rstrip("\n").split("\n")
            vals = {}
            for dr, line in enumerate(rows):
                for dc, val in enumerate(line.rstrip("\r").split("\t")):
                    vals[(tr + dr, tc + dc)] = val if val != "" else None
            self.set_cells(vals, "Paste")
        self.undo_stack.endMacro()

    def fill(self, down=True):
        r0, c0, r1, c1 = self._sel_bounds()
        vals = {}
        if down:
            if r1 == r0:
                if r0 == 0:
                    return
                r0 -= 1
            for c in range(c0, c1 + 1):
                src = self.sheet.cells.get((r0, c))
                for r in range(r0 + 1, r1 + 1):
                    vals[(r, c)] = shift_formula(src, r - r0, 0) if src is not None else None
        else:
            if c1 == c0:
                if c0 == 0:
                    return
                c0 -= 1
            for r in range(r0, r1 + 1):
                src = self.sheet.cells.get((r, c0))
                for c in range(c0 + 1, c1 + 1):
                    vals[(r, c)] = shift_formula(src, 0, c - c0) if src is not None else None
        self.set_cells(vals, "Fill")

    # ------------------------------------------------------------ structure
    def _structural(self, text: str, fn) -> None:
        sh = self.sheet
        before = _snap(sh)
        others = [s for s in self.book.sheets if s is not sh]
        before_others = [_snap(s) for s in others]
        fn()
        self.undo_stack.push(SnapshotCommand(self, [sh] + others, [before] + before_others,
                                             [_snap(sh)] + [_snap(s) for s in others], text))
        self._structure_changed()

    def _shift(self, axis: str, at: int, n: int) -> None:
        sh = self.sheet

        def move(d: dict):
            out = {}
            for (r, c), v in d.items():
                pos = r if axis == "row" else c
                if n < 0 and at <= pos < at - n:
                    continue
                if pos >= at:
                    pos += n
                out[(pos, c) if axis == "row" else (r, pos)] = v
            return out
        sh.cells = {k: adjust_formula(v, axis, at, n) for k, v in move(sh.cells).items()}
        sh.styles = move(sh.styles)
        sh.cached.clear()
        for other in self.book.sheets:
            if other is sh:
                continue
            for k, raw in list(other.cells.items()):
                if isinstance(raw, str) and raw.startswith("=") and sh.name.lower() in raw.lower():
                    other.cells[k] = re.sub(rf"((?i:'?{re.escape(sh.name)}'?)!)(\$?[A-Za-z]{{1,3}}\$?\d+(?::\$?[A-Za-z]{{1,3}}\$?\d+)?)",
                                            lambda m: m.group(1) + adjust_formula("=" + m.group(2), axis, at, n)[1:], raw)
        sizes = sh.row_heights if axis == "row" else sh.col_widths
        new_sizes = {}
        for k, v in sizes.items():
            if n < 0 and at <= k < at - n:
                continue
            new_sizes[k + n if k >= at else k] = v
        if axis == "row":
            sh.row_heights = new_sizes
        else:
            sh.col_widths = new_sizes
        merges = []
        for r0, c0, r1, c1 in sh.merges:
            a0, a1 = (r0, r1) if axis == "row" else (c0, c1)
            if n < 0 and at <= a0 and a1 < at - n:
                continue
            if a0 >= at:
                a0 = max(at, a0 + n)
            if a1 >= at:
                a1 = max(a0, a1 + n)
            merges.append((a0, c0, a1, c1) if axis == "row" else (r0, a0, r1, a1))
        sh.merges = [m for m in merges if m[0] != m[2] or m[1] != m[3]]

    def insert_rows(self, above=True):
        r0, _c0, r1, _c1 = self._sel_bounds()
        n = r1 - r0 + 1
        self._structural("Insert rows", lambda: self._shift("row", r0 if above else r1 + 1, n))

    def delete_rows(self):
        r0, _c0, r1, _c1 = self._sel_bounds()
        self._structural("Delete rows", lambda: self._shift("row", r0, -(r1 - r0 + 1)))

    def insert_cols(self, left=True):
        _r0, c0, _r1, c1 = self._sel_bounds()
        n = c1 - c0 + 1
        self._structural("Insert columns", lambda: self._shift("col", c0 if left else c1 + 1, n))

    def delete_cols(self):
        _r0, c0, _r1, c1 = self._sel_bounds()
        self._structural("Delete columns", lambda: self._shift("col", c0, -(c1 - c0 + 1)))

    def merge_cells(self):
        r0, c0, r1, c1 = self._sel_bounds()
        sh = self.sheet
        inside = [m for m in sh.merges if not (m[2] < r0 or m[0] > r1 or m[3] < c0 or m[1] > c1)]
        if inside:  # unmerge
            def fn():
                sh.merges = [m for m in sh.merges if m not in inside]
            self._structural("Unmerge cells", fn)
            return
        if r0 == r1 and c0 == c1:
            return
        others = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)
                  if (r, c) != (r0, c0) and (r, c) in sh.cells]
        if others and QMessageBox.question(self, "Merge cells", "Merging keeps only the upper-left value. Continue?") \
                != QMessageBox.StandardButton.Yes:
            return

        def fn():
            for k in others:
                sh.cells.pop(k, None)
            sh.merges.append((r0, c0, r1, c1))
            st = dict(sh.styles.get((r0, c0)) or {})
            st.setdefault("halign", "center")
            sh.styles[(r0, c0)] = st
        self._structural("Merge cells", fn)

    def sort(self, descending=False):
        sh = self.sheet
        r0, c0, r1, c1 = self._sel_bounds()
        key_col = self.view.currentIndex().column()
        if r0 == r1:  # single row/cell: sort the whole used area
            used_r, used_c = sh.used_size()
            r0, c0, r1, c1 = 0, 0, used_r - 1, used_c - 1
            if r1 < 1:
                return
            first = [sh.cells.get((0, c)) for c in range(c0, c1 + 1)]
            if all(isinstance(v, str) and not v.startswith("=") and not isinstance(literal(v), (int, float))
                   for v in first if v is not None) and any(v is not None for v in first):
                r0 = 1  # header row
        if not (c0 <= key_col <= c1):
            key_col = c0

        def sort_key(r):
            v = self.model.value(r, key_col)
            if v is None:
                return (2, 0, "")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return (0, v, "")
            return (1, 0, str(v).lower())
        rows = list(range(r0, r1 + 1))
        blanks = [r for r in rows if self.model.value(r, key_col) is None]
        filled = sorted([r for r in rows if r not in blanks], key=sort_key, reverse=descending)
        order = filled + blanks

        def fn():
            new_cells, new_styles = dict(sh.cells), dict(sh.styles)
            for c in range(c0, c1 + 1):
                for r in rows:
                    new_cells.pop((r, c), None)
                    new_styles.pop((r, c), None)
            for dst, src in zip(rows, order):
                for c in range(c0, c1 + 1):
                    v = sh.cells.get((src, c))
                    if v is not None:
                        new_cells[(dst, c)] = shift_formula(v, dst - src, 0)
                    st = sh.styles.get((src, c))
                    if st:
                        new_styles[(dst, c)] = st
            sh.cells, sh.styles = new_cells, new_styles
        self._structural("Sort", fn)

    def autosum(self, func="SUM"):
        cur = self.view.currentIndex()
        if not cur.isValid():
            return
        r0, c0, r1, c1 = self._sel_bounds()
        sh = self.sheet
        if r1 > r0 or c1 > c0:  # put totals under each selected column
            vals = {}
            for c in range(c0, c1 + 1):
                vals[(r1 + 1, c)] = f"={func}({cell_name(r0, c)}:{cell_name(r1, c)})"
            self.set_cells(vals, func)
            return
        r, c = cur.row(), cur.column()

        def numeric(rr, cc):
            v = self.model.value(rr, cc) if (rr, cc) in sh.cells else None
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        top = r - 1
        while top >= 0 and numeric(top, c):
            top -= 1
        if top < r - 1:
            formula = f"={func}({cell_name(top + 1, c)}:{cell_name(r - 1, c)})"
        else:
            left = c - 1
            while left >= 0 and numeric(r, left):
                left -= 1
            formula = f"={func}({cell_name(r, left + 1)}:{cell_name(r, c - 1)})" if left < c - 1 else f"={func}()"
        self.set_input(r, c, formula)
        self.view.setCurrentIndex(self.model.index(r, c))

    def insert_function(self, name: str):
        cur = self.view.currentIndex()
        if not cur.isValid():
            return
        self.formula.setText(f"={name}()")
        self.formula.setFocus()
        self.formula.setCursorPosition(len(name) + 2)

    def _col_resized(self, c, _old, new):
        if self.sheet is not None:
            if new == DEFAULT_COL_W:
                self.sheet.col_widths.pop(c, None)
            else:
                self.sheet.col_widths[c] = new
            self.set_modified(True)

    def _row_resized(self, r, _old, new):
        if self.sheet is not None:
            if new == DEFAULT_ROW_H:
                self.sheet.row_heights.pop(r, None)
            else:
                self.sheet.row_heights[r] = new
            self.set_modified(True)

    def autofit_columns(self):
        _r0, c0, _r1, c1 = self._sel_bounds()
        for c in range(c0, c1 + 1):
            self.view.resizeColumnToContents(c)

    def freeze(self):
        cur = self.view.currentIndex()
        sh = self.sheet
        if sh.freeze != (0, 0):
            sh.freeze = (0, 0)
            self.statusMessage.emit("Panes unfrozen")
        elif cur.isValid():
            sh.freeze = (cur.row(), cur.column())
            self.statusMessage.emit(f"Rows above and columns left of {cell_name(cur.row(), cur.column())} are frozen "
                                    "(kept when saved; shown frozen in Excel)")
        self.set_modified(True)

    # ---------------------------------------------------------------- ribbon
    def _act(self, text, icon_name=None, slot=None, shortcut=None, checkable=False, tip=None):
        a = make_action(self, text, icon_name, slot, shortcut, checkable, tip)
        if shortcut:
            self.addAction(a)
        return a

    def _build_ribbon(self):
        r = Ribbon()
        self.ribbon_widget = r
        home = r.page("Home")
        g = home.group("Clipboard")
        g.big(self._act("Paste", "paste", self.paste))
        g.small(self._act("Cut", "cut", self.cut))
        g.small(self._act("Copy", "copy", self.copy))
        g.small(self._act("Fill down", "down", lambda: self.fill(True), "Ctrl+D"))
        g = home.group("Font")
        self.size_box = QComboBox()
        self.size_box.setEditable(True)
        self.size_box.setFixedWidth(60)
        for s in (8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 36):
            self.size_box.addItem(str(s))
        self.size_box.textActivated.connect(lambda t: self._set_size(t))
        g.widget(self.size_box)
        self.a_bold = self._act("Bold", "bold", lambda on: self._toggle("bold", on), "Ctrl+B", True)
        self.a_italic = self._act("Italic", "italic", lambda on: self._toggle("italic", on), "Ctrl+I", True)
        self.a_under = self._act("Underline", "uline", lambda on: self._toggle("underline", on), "Ctrl+U", True)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        for a in (self.a_bold, self.a_italic, self.a_under, self._act("Text colour", "color", lambda: self._color("color")),
                  self._act("Fill colour", "fill", lambda: self._color("fill")),
                  self._act("Borders", "grid", lambda: self.style(border=not self._cur_style().get("border")))):
            b = QToolButton()
            b.setDefaultAction(a)
            b.setAutoRaise(True)
            h.addWidget(b)
        g.widget(row)
        g = home.group("Alignment")
        row2 = QWidget()
        h2 = QHBoxLayout(row2)
        h2.setContentsMargins(0, 0, 0, 0)
        h2.setSpacing(0)
        self.a_wrap = self._act("Wrap text", "wrap", lambda on: self._toggle("wrap", on), checkable=True)
        for a in (self._act("Align left", "alignleft", lambda: self.style(halign="left")),
                  self._act("Center", "aligncenter", lambda: self.style(halign="center")),
                  self._act("Align right", "alignright", lambda: self.style(halign="right")), self.a_wrap):
            b = QToolButton()
            b.setDefaultAction(a)
            b.setAutoRaise(True)
            h2.addWidget(b)
        g.widget(row2)
        g.small(self._act("Merge / unmerge", "merge-cells", self.merge_cells))
        g = home.group("Number")
        self.fmt_box = QComboBox()
        for name, fmt in NUMBER_FORMATS:
            self.fmt_box.addItem(name, fmt)
        self.fmt_box.setFixedWidth(150)
        self.fmt_box.activated.connect(lambda i: self.style(numfmt=self.fmt_box.itemData(i)))
        g.widget(self.fmt_box)
        g = home.group("Cells")
        ins = QMenu(self)
        ins.addAction(icons.icon("rowadd"), "Insert rows above", lambda: self.insert_rows(True))
        ins.addAction(icons.icon("rowadd"), "Insert rows below", lambda: self.insert_rows(False))
        ins.addAction(icons.icon("coladd"), "Insert columns left", lambda: self.insert_cols(True))
        ins.addAction(icons.icon("coladd"), "Insert columns right", lambda: self.insert_cols(False))
        g.big(self._act("Insert", "plus", lambda: self.insert_rows(True)), ins)
        dele = QMenu(self)
        dele.addAction(icons.icon("rowdel"), "Delete rows", self.delete_rows)
        dele.addAction(icons.icon("coldel"), "Delete columns", self.delete_cols)
        g.big(self._act("Delete", "minus", self.delete_rows), dele)
        g.small(self._act("Autofit width", "fitwidth", self.autofit_columns))
        g.small(self._act("Freeze panes", "freeze", self.freeze))
        g = home.group("Editing")
        fmenu = QMenu(self)
        for f in ("SUM", "AVERAGE", "COUNT", "MIN", "MAX"):
            fmenu.addAction(f, lambda f=f: self.autosum(f))
        g.big(self._act("AutoSum", "sum", lambda: self.autosum("SUM"), "Alt+="), fmenu)
        g.small(self._act("Sort A→Z", "sortasc", lambda: self.sort(False)))
        g.small(self._act("Sort Z→A", "sortdesc", lambda: self.sort(True)))
        g.small(self._act("Find", "search", self.show_find))

        fx = r.page("Formulas")
        g = fx.group("Function library")
        for cat, names in (("Common", COMMON_FUNCS), ("All functions", sorted(FUNCTION_NAMES))):
            m = QMenu(self)
            m.setStyleSheet("QMenu { menu-scrollable: 1; }")
            for n in names:
                m.addAction(n, lambda n=n: self.insert_function(n))
            g.big(self._act(cat, "sum" if cat == "Common" else "list"), m, split=False)
        g = fx.group("Calculation")
        g.big(self._act("Recalculate", "refresh", lambda: (self.engine.invalidate(), self.model.refresh()), "F9"))

        rv = r.page("Review")
        g = rv.group("AI translator (online)")
        g.big(self._act("Translate sheet", "translate", self.translate_document,
                        tip="Translate the text cells into a new sheet"))
        g.big(self._act("Translator panel", "globe", self.translatorRequested.emit))
        g = rv.group("Export")
        g.big(self._act("PDF", "pdf", self.export_pdf))
        g.big(self._act("CSV", "export", self.export_csv))

    def _set_size(self, t):
        try:
            v = float(t)
        except ValueError:
            return
        self.style(size=None if abs(v - 11) < 0.01 else v)

    # --------------------------------------------------------------- find
    def show_find(self):
        text, ok = QInputDialog.getText(self, "Find", "Find in this sheet:", text=getattr(self, "_last_find", ""))
        if not ok or not text:
            return
        self._last_find = text
        low = text.lower()
        cur = self.view.currentIndex()
        start = (cur.row(), cur.column()) if cur.isValid() else (-1, -1)
        keys = sorted(self.sheet.cells)
        hits = [k for k in keys if low in str(self.model.data(self.model.index(*k)) or "").lower()
                or low in str(self.sheet.cells[k]).lower()]
        if not hits:
            self.statusMessage.emit(f"“{text}” not found")
            return
        nxt = next((k for k in hits if k > start), hits[0])
        idx = self.model.index(*nxt)
        self.view.setCurrentIndex(idx)
        self.view.scrollTo(idx)
        self.statusMessage.emit(f"{len(hits)} cell(s) contain “{text}”")

    # --------------------------------------------------------------- export
    def _html(self) -> str:
        sh = self.sheet
        rows, cols = sh.used_size()
        out = ['<table cellspacing="0" cellpadding="3" style="border-collapse: collapse;" border="1">']
        covered = set()
        spans = {}
        for r0, c0, r1, c1 in sh.merges:
            spans[(r0, c0)] = (r1 - r0 + 1, c1 - c0 + 1)
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    if (r, c) != (r0, c0):
                        covered.add((r, c))
        for r in range(rows):
            out.append("<tr>")
            for c in range(cols):
                if (r, c) in covered:
                    continue
                st = sh.styles.get((r, c)) or {}
                css = ["border: 1px solid #bbbbbb"]
                if st.get("bold"):
                    css.append("font-weight: bold")
                if st.get("italic"):
                    css.append("font-style: italic")
                if st.get("color"):
                    css.append(f"color: {st['color']}")
                if st.get("fill"):
                    css.append(f"background-color: {st['fill']}")
                if st.get("size"):
                    css.append(f"font-size: {st['size']}pt")
                al = self.model.data(self.model.index(r, c), Qt.ItemDataRole.TextAlignmentRole) or 0
                if al & int(Qt.AlignmentFlag.AlignRight):
                    css.append("text-align: right")
                elif al & int(Qt.AlignmentFlag.AlignHCenter):
                    css.append("text-align: center")
                rs, cs = spans.get((r, c), (1, 1))
                span = (f' rowspan="{rs}"' if rs > 1 else "") + (f' colspan="{cs}"' if cs > 1 else "")
                txt = html.escape(str(self.model.data(self.model.index(r, c)) or ""))
                width = sh.col_widths.get(c, DEFAULT_COL_W) if r == 0 else None
                wattr = f' width="{width}"' if width else ""
                out.append(f'<td{span}{wattr} style="{"; ".join(css)}">{txt}</td>')
            out.append("</tr>")
        out.append("</table>")
        return "".join(out)

    def _print_doc(self, printer) -> QTextDocument:
        from PySide6.QtGui import QPageLayout
        doc = QTextDocument()
        doc.setDefaultFont(QFont("Calibri", 9))
        doc.setHtml(f"<h3>{html.escape(self.sheet.name)}</h3>{self._html()}")
        used_w = sum(self.sheet.col_widths.get(c, DEFAULT_COL_W) for c in range(self.sheet.used_size()[1]))
        if used_w > 700:
            printer.setPageOrientation(QPageLayout.Orientation.Landscape)
        rect = printer.pageRect(printer.Unit.Point) if hasattr(printer, "Unit") else None
        if rect is not None:
            doc.setPageSize(QSizeF(rect.width() * 96 / 72, rect.height() * 96 / 72))
        return doc

    def _write_pdf(self, path: str) -> None:
        from PySide6.QtPrintSupport import QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(path)
        self._print_doc(printer).print_(printer)

    def export_pdf(self):
        from ..ui.dialogs import save_file_dialog
        base = os.path.splitext(self.path or os.path.join(os.path.expanduser("~"), "Documents", self.suggested_name))[0]
        path = save_file_dialog(self, "Export as PDF", f"{base} - {self.sheet.name}.pdf", "PDF document (*.pdf)")
        if path:
            self._write_pdf(path)
            if QMessageBox.question(self, "Export as PDF", "Exported. Open the PDF?") == QMessageBox.StandardButton.Yes:
                self.openRequested.emit(path)

    def export_csv(self):
        from ..ui.dialogs import save_file_dialog
        base = os.path.splitext(self.path or os.path.join(os.path.expanduser("~"), "Documents", self.suggested_name))[0]
        path = save_file_dialog(self, "Export as CSV", f"{base} - {self.sheet.name}.csv", "CSV (*.csv);;Tab separated (*.tsv)")
        if path:
            save_csv(self.sheet, path, lambda r, c: self.model.data(self.model.index(r, c)) or "",
                     delimiter="\t" if path.lower().endswith(".tsv") else ",")
            self.statusMessage.emit(f"Exported {os.path.basename(path)}")

    def print_document(self):
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        if QPrintDialog(printer, self).exec() == QPrintDialog.DialogCode.Accepted:
            self._print_doc(printer).print_(printer)

    # ---------------------------------------------------------------- common
    def undo(self):
        self.undo_stack.undo()

    def redo(self):
        self.undo_stack.redo()

    def selected_text(self) -> str:
        r0, c0, r1, c1 = self._sel_bounds()
        lines = []
        for r in range(r0, min(r1, r0 + 500) + 1):
            row = [str(self.model.data(self.model.index(r, c)) or "") for c in range(c0, min(c1, c0 + 50) + 1)]
            if any(row):
                lines.append("\t".join(row))
        return "\n".join(lines)

    def insert_text(self, text: str):
        cur = self.view.currentIndex()
        if not cur.isValid():
            return
        lines = text.split("\n")
        if len(lines) == 1:
            self.set_input(cur.row(), cur.column(), text)
        else:
            self.set_cells({(cur.row() + i, cur.column()): ln for i, ln in enumerate(lines)}, "Insert translation")

    def shutdown(self):
        # QUndoStack's destructor clears the stack and emits cleanChanged into a half-destroyed tab.
        try:
            self.undo_stack.cleanChanged.disconnect()
        except (RuntimeError, TypeError):
            pass
        super().shutdown()

    def activated(self):
        self.view.setFocus()

    def translate_document(self):
        from ..core.translate import LANG_NAMES, is_online
        from ..ui.translate_panel import TranslateDocDialog
        dlg = TranslateDocDialog(1, "xlsx", self)
        dlg.range.setEnabled(False)
        dlg.out_pdf.setText("A translated copy of this sheet")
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
        sh = self.sheet
        keys, texts = [], []
        for k, raw in sorted(sh.cells.items()):
            if isinstance(raw, str) and not raw.startswith("=") and any(ch.isalpha() for ch in raw) \
                    and not isinstance(literal(raw), (int, float)):
                keys.append(k)
                texts.append(raw.replace("\n", " "))
        if not texts:
            QMessageBox.information(self, "Translate", "There is no text to translate on this sheet.")
            return
        lang = LANG_NAMES.get(target, target)

        def done(result):
            new = sh.copy(self.book.unique_name(f"{sh.name} ({lang})"[:31]))
            for k, tr in zip(keys, result):
                if tr:
                    new.cells[k] = tr
            self.book.sheets.append(new)
            self._rebuild_tabs()
            self.set_sheet(len(self.book.sheets) - 1)
            self.set_modified(True)
            self.statusMessage.emit(f"Translated {len(keys)} cells into the sheet “{new.name}”")
        run_with_progress(self, "Translating", "translate_text_document",
                          {"pages_text": texts, "target": target, "source": source, "engine_cfg": cfg}, done)


__all__ = ["SheetEditor", "shift_formula", "adjust_formula", "normalize_input"]
