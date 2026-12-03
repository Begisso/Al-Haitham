"""Spreadsheet data model (sparse, Qt-free) with .xlsx and .csv import/export."""
from __future__ import annotations

import csv
import datetime as _dt
import io
import re

from ..core.formula import ErrorValue, cell_name, fmt_general, from_serial, literal, to_serial

DEFAULT_COL_W = 80
DEFAULT_ROW_H = 22
STYLE_KEYS = ("bold", "italic", "underline", "strike", "size", "font", "color", "fill", "halign", "valign", "wrap",
              "numfmt", "border")


class SheetData:
    def __init__(self, name: str = "Sheet1"):
        self.name = name
        self.cells: dict[tuple[int, int], object] = {}    # raw input: str (maybe "=formula") or number/bool
        self.styles: dict[tuple[int, int], dict] = {}
        self.cached: dict[tuple[int, int], object] = {}   # values stored in the file (fallback for unknown functions)
        self.col_widths: dict[int, int] = {}
        self.row_heights: dict[int, int] = {}
        self.merges: list[tuple[int, int, int, int]] = []
        self.freeze: tuple[int, int] = (0, 0)
        self._max_r = -1
        self._max_c = -1

    def set_raw(self, r: int, c: int, raw) -> None:
        if raw is None or raw == "":
            self.cells.pop((r, c), None)
            self.cached.pop((r, c), None)
        else:
            self.cells[(r, c)] = raw
            self.cached.pop((r, c), None)
            if r > self._max_r:
                self._max_r = r
            if c > self._max_c:
                self._max_c = c

    def used_size(self) -> tuple[int, int]:
        """(rows, cols) of the used area (recomputed lazily when cells were removed)."""
        if self.cells or self.styles:
            mr = max((k[0] for k in self.cells), default=-1)
            mc = max((k[1] for k in self.cells), default=-1)
            for (r, c), st in self.styles.items():
                if st.get("fill") or st.get("border"):
                    mr, mc = max(mr, r), max(mc, c)
            self._max_r, self._max_c = mr, mc
        else:
            self._max_r = self._max_c = -1
        return self._max_r + 1, self._max_c + 1

    def copy(self, name: str) -> "SheetData":
        s = SheetData(name)
        s.cells = dict(self.cells)
        s.styles = {k: dict(v) for k, v in self.styles.items()}
        s.col_widths = dict(self.col_widths)
        s.row_heights = dict(self.row_heights)
        s.merges = list(self.merges)
        s.freeze = self.freeze
        return s


class WorkbookData:
    def __init__(self):
        self.sheets: list[SheetData] = [SheetData("Sheet1")]

    # interface used by formula.Engine
    def sheet_names(self) -> list[str]:
        return [s.name for s in self.sheets]

    def sheet(self, name: str) -> SheetData | None:
        for s in self.sheets:
            if s.name == name:
                return s
        low = name.lower()
        for s in self.sheets:
            if s.name.lower() == low:
                return s
        return None

    def raw(self, sheet: str, r: int, c: int):
        s = self.sheet(sheet)
        return s.cells.get((r, c)) if s else None

    def used_rows(self, sheet: str) -> int:
        s = self.sheet(sheet)
        return max(1, s.used_size()[0]) if s else 1

    def unique_name(self, base: str) -> str:
        names = {s.name.lower() for s in self.sheets}
        if base.lower() not in names:
            return base
        i = 2
        while f"{base} ({i})".lower() in names:
            i += 1
        return f"{base} ({i})"


# --------------------------------------------------------------------------
# number formats
# --------------------------------------------------------------------------

_DATE_TOKENS = [("yyyy", "%Y"), ("yy", "%y"), ("mmmm", "%B"), ("mmm", "%b"), ("dddd", "%A"), ("ddd", "%a"),
                ("dd", "%d"), ("hh", "%H"), ("ss", "%S")]
_fmt_cache: dict[str, object] = {}


def _is_date_fmt(fmt: str) -> bool:
    f = re.sub(r'"[^"]*"|\[[^\]]*\]', "", fmt.lower())
    return bool(re.search(r"[dy]", f)) or ("h" in f and "m" in f)


def _date_pattern(fmt: str) -> str:
    f = re.sub(r"\[[^\]]*\]", "", fmt)
    f = f.replace('"', "").replace("\\", "")
    out, i = [], 0
    low = f.lower()
    has_time = "h" in low
    while i < len(f):
        for tok, rep in _DATE_TOKENS:
            if low.startswith(tok, i):
                out.append(rep)
                i += len(tok)
                break
        else:
            ch = low[i]
            if ch == "m":
                n = 2 if low.startswith("mm", i) else 1
                prev = "".join(out)
                is_minute = has_time and (prev.endswith("%H:") or prev.endswith("%H") or low[i + n:i + n + 1] == ":")
                out.append("%M" if is_minute else ("%m" if n == 2 else "%-m"))
                i += n
            elif ch == "d":
                out.append("%-d")
                i += 1
            elif ch == "h":
                out.append("%-H")
                i += 1
            elif ch == "s":
                out.append("%S")
                i += 1
            else:
                out.append(f[i])
                i += 1
    return "".join(out)


def _strftime(d, pat: str) -> str:
    # Windows' strftime has no %-d: strip leading zeros manually
    out = pat
    for tok, val in (("%-d", str(d.day)), ("%-m", str(d.month)), ("%-H", str(getattr(d, "hour", 0)))):
        out = out.replace(tok, val)
    return d.strftime(out)


def format_value(v, fmt: str | None) -> str:
    if v is None:
        return ""
    if isinstance(v, ErrorValue):
        return str(v)
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if not fmt or fmt == "General" or not isinstance(v, (int, float)):
        return fmt_general(v) if not isinstance(v, str) else v
    if fmt == "@":
        return fmt_general(v)
    section = fmt.split(";")
    if v < 0 and len(section) > 1:
        f = section[1]
        neg_in_fmt = True
    elif v == 0 and len(section) > 2:
        f = section[2]
        neg_in_fmt = False
    else:
        f = section[0]
        neg_in_fmt = False
    if _is_date_fmt(f):
        try:
            base = _dt.datetime(1899, 12, 30) + _dt.timedelta(days=float(v))
            return _strftime(base, _date_pattern(f))
        except (OverflowError, ValueError):
            return fmt_general(v)
    clean = re.sub(r"\[[^\]]*\]", "", f)
    literal_parts = re.findall(r'"([^"]*)"', clean)
    body = re.sub(r'"[^"]*"', "\x00", clean).replace("\\", "").replace("_)", "").replace("_(", "")
    pct = "%" in body
    m = re.search(r"[#0][#0,]*(\.[0#]+)?(E\+0+)?", body)
    if not m:
        return fmt_general(v)
    num_part = m.group(0)
    decimals = len(m.group(1)) - 1 if m.group(1) else 0
    thousands = "," in num_part.split(".")[0]
    x = abs(v) if neg_in_fmt else v
    if pct:
        x *= 100
    if m.group(2):
        s = f"{x:.{decimals}E}"
    elif thousands:
        s = f"{x:,.{decimals}f}"
    else:
        s = f"{x:.{decimals}f}"
    prefix = body[:m.start()]
    suffix = body[m.end():]
    lits = iter(literal_parts)
    prefix = re.sub("\x00", lambda _m: next(lits, ""), prefix)
    suffix = re.sub("\x00", lambda _m: next(lits, ""), suffix)
    prefix = prefix.replace("*", "").replace("?", "")
    suffix = suffix.replace("*", "").replace("?", "")
    return (prefix + s + suffix).strip() if not neg_in_fmt else (prefix + s + suffix)


# --------------------------------------------------------------------------
# xlsx
# --------------------------------------------------------------------------

def _argb(color) -> str | None:
    try:
        if color is None or color.type != "rgb":
            return None
        v = color.rgb
        if not isinstance(v, str) or len(v) < 6:
            return None
        if len(v) == 8:
            if v[:2] == "00" and v[2:] == "000000":
                return None
            v = v[2:]
        return "#" + v.lower()
    except Exception:
        return None


def load_xlsx(path, progress=None) -> WorkbookData:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=False, rich_text=False)
    cached_wb = None
    book = WorkbookData()
    book.sheets = []
    for ws in wb.worksheets:
        sh = SheetData(ws.title)
        has_formula = False
        for row in ws.iter_rows():
            for cell in row:
                v = cell.value
                r, c = cell.row - 1, cell.column - 1
                if v is not None and v != "":
                    if isinstance(v, (_dt.datetime, _dt.date)):
                        v = to_serial(v if isinstance(v, _dt.datetime) else _dt.datetime(v.year, v.month, v.day))
                    elif isinstance(v, _dt.time):
                        v = (v.hour * 3600 + v.minute * 60 + v.second) / 86400.0
                    elif isinstance(v, str) and v.startswith("="):
                        has_formula = True
                    elif not isinstance(v, (str, int, float, bool)):
                        v = str(v)
                    sh.cells[(r, c)] = v
                if cell.has_style:
                    st = {}
                    f = cell.font
                    if f is not None:
                        if f.b:
                            st["bold"] = True
                        if f.i:
                            st["italic"] = True
                        if f.u:
                            st["underline"] = True
                        if f.strike:
                            st["strike"] = True
                        if f.sz and abs(float(f.sz) - 11) > 0.01:
                            st["size"] = float(f.sz)
                        if f.name and f.name not in ("Calibri",):
                            st["font"] = f.name
                        col = _argb(f.color)
                        if col and col != "#000000":
                            st["color"] = col
                    fill = cell.fill
                    if fill is not None and fill.fill_type == "solid":
                        col = _argb(fill.fgColor)
                        if col and col != "#ffffff":
                            st["fill"] = col
                    al = cell.alignment
                    if al is not None:
                        if al.horizontal in ("left", "center", "right", "justify", "centerContinuous"):
                            st["halign"] = "center" if al.horizontal == "centerContinuous" else al.horizontal
                        if al.vertical in ("top", "center"):
                            st["valign"] = al.vertical
                        if al.wrap_text:
                            st["wrap"] = True
                    if cell.number_format and cell.number_format != "General":
                        st["numfmt"] = cell.number_format
                    b = cell.border
                    if b is not None and any(getattr(getattr(b, side), "style", None) for side in
                                             ("left", "right", "top", "bottom")):
                        st["border"] = True
                    if st:
                        sh.styles[(r, c)] = st
        for key, dim in ws.column_dimensions.items():
            if dim.width:
                try:
                    from openpyxl.utils import column_index_from_string
                    lo = column_index_from_string(key) - 1
                    px = int(dim.width * 7 + 5)
                    hi = (dim.max - 1) if dim.max and dim.min and dim.max - dim.min < 200 else lo
                    for ci in range(lo, max(lo, hi) + 1):
                        sh.col_widths[ci] = px
                except Exception:
                    pass
        for key, dim in ws.row_dimensions.items():
            if dim.height:
                sh.row_heights[key - 1] = int(dim.height * 96 / 72)
        for rng in ws.merged_cells.ranges:
            sh.merges.append((rng.min_row - 1, rng.min_col - 1, rng.max_row - 1, rng.max_col - 1))
        if ws.freeze_panes:
            from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
            col, row = coordinate_from_string(ws.freeze_panes)
            sh.freeze = (row - 1, column_index_from_string(col) - 1)
        if has_formula:
            if cached_wb is None:
                try:
                    cached_wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
                except Exception:
                    cached_wb = False
            if cached_wb:
                try:
                    cws = cached_wb[ws.title]
                    for row in cws.iter_rows():
                        for cell in row:
                            if getattr(cell, "value", None) is not None and hasattr(cell, "row"):
                                key = (cell.row - 1, cell.column - 1)
                                raw = sh.cells.get(key)
                                if isinstance(raw, str) and raw.startswith("="):
                                    val = cell.value
                                    if isinstance(val, _dt.datetime):
                                        val = to_serial(val)
                                    sh.cached[key] = val
                except Exception:
                    pass
        sh.used_size()
        book.sheets.append(sh)
    if cached_wb:
        try:
            cached_wb.close()
        except Exception:
            pass
    if not book.sheets:
        book.sheets = [SheetData("Sheet1")]
    return book


def save_xlsx(book: WorkbookData, path) -> None:
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="FF808080")
    cache: dict = {}
    for sh in book.sheets:
        ws = wb.create_sheet(title=sh.name[:31] or "Sheet")
        keys = set(sh.cells) | set(sh.styles)
        for (r, c) in sorted(keys):
            raw = sh.cells.get((r, c))
            cell = ws.cell(row=r + 1, column=c + 1)
            if raw is not None and raw != "":
                if isinstance(raw, str):
                    if raw.startswith("=") and len(raw) > 1:
                        cell.value = raw
                    elif raw.startswith("'"):
                        cell.value = raw[1:]
                    else:
                        v = literal(raw)
                        cell.value = v
                else:
                    cell.value = raw
            st = sh.styles.get((r, c))
            if st:
                key = tuple(st.get(k) for k in STYLE_KEYS)
                objs = cache.get(key)
                if objs is None:
                    font = Font(bold=bool(st.get("bold")), italic=bool(st.get("italic")),
                                underline="single" if st.get("underline") else None, strike=bool(st.get("strike")),
                                size=st.get("size", 11), name=st.get("font", "Calibri"),
                                color=("FF" + st["color"].lstrip("#").upper()) if st.get("color") else None)
                    fill = PatternFill("solid", fgColor="FF" + st["fill"].lstrip("#").upper()) if st.get("fill") else None
                    align = Alignment(horizontal=st.get("halign"), vertical=st.get("valign", "bottom"),
                                      wrap_text=bool(st.get("wrap")))
                    border = Border(left=thin, right=thin, top=thin, bottom=thin) if st.get("border") else None
                    objs = (font, fill, align, border)
                    cache[key] = objs
                font, fill, align, border = objs
                cell.font = font
                if fill is not None:
                    cell.fill = fill
                cell.alignment = align
                if border is not None:
                    cell.border = border
                if st.get("numfmt"):
                    cell.number_format = st["numfmt"]
        for ci, px in sh.col_widths.items():
            ws.column_dimensions[get_column_letter(ci + 1)].width = max(1.0, (px - 5) / 7.0)
        for ri, px in sh.row_heights.items():
            ws.row_dimensions[ri + 1].height = px * 72 / 96
        for r0, c0, r1, c1 in sh.merges:
            ws.merge_cells(start_row=r0 + 1, start_column=c0 + 1, end_row=r1 + 1, end_column=c1 + 1)
        if sh.freeze != (0, 0):
            ws.freeze_panes = cell_name(sh.freeze[0], sh.freeze[1])
    if not wb.worksheets:
        wb.create_sheet("Sheet1")
    wb.save(path)


# --------------------------------------------------------------------------
# csv
# --------------------------------------------------------------------------

def _read_text(path) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1251", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def load_csv(path) -> WorkbookData:
    import os
    text = _read_text(path)
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel_tab if path.lower().endswith((".tsv", ".tab")) else csv.excel
    book = WorkbookData()
    sh = book.sheets[0]
    sh.name = os.path.splitext(os.path.basename(path))[0][:31] or "Sheet1"
    for r, row in enumerate(csv.reader(io.StringIO(text), dialect)):
        for c, val in enumerate(row):
            if val != "":
                sh.cells[(r, c)] = val
    sh.used_size()
    return book


def save_csv(sheet: SheetData, path, values_fn=None, delimiter=",") -> None:
    rows, cols = sheet.used_size()
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=delimiter)
        for r in range(rows):
            out = []
            for c in range(cols):
                if values_fn is not None:
                    out.append(values_fn(r, c))
                else:
                    v = sheet.cells.get((r, c))
                    out.append("" if v is None else str(v))
            w.writerow(out)


__all__ = ["SheetData", "WorkbookData", "format_value", "load_xlsx", "save_xlsx", "load_csv", "save_csv",
           "from_serial", "DEFAULT_COL_W", "DEFAULT_ROW_H"]
