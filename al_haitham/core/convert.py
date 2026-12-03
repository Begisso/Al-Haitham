"""Document conversions (no Qt): PDF/DjVu -> DOCX, XLSX, VSDX, images, text; DjVu -> PDF; PDF tools.

All functions accept `progress(done, total, message)` callbacks and run fine in
a separate process (see jobs.py).
"""
from __future__ import annotations

import io
import os
import re
import statistics
from collections import Counter

from . import vsdx


def _fitz():
    import pymupdf
    pymupdf.TOOLS.mupdf_display_errors(False)
    return pymupdf


def _noop(*_a, **_k):
    pass


def open_pdf(src, password: str | None = None):
    fitz = _fitz()
    if isinstance(src, (bytes, bytearray)):
        doc = fitz.open("pdf", bytes(src))
    else:
        doc = fitz.open(src)
    if doc.needs_pass:
        if not password or not doc.authenticate(password):
            raise ValueError("The PDF is password protected.")
    if not doc.is_pdf:
        doc = fitz.open("pdf", doc.convert_to_pdf())
    return doc


def _page_list(doc, pages):
    if not pages:
        return list(range(doc.page_count))
    return [p for p in pages if 0 <= p < doc.page_count]


# --------------------------------------------------------------------------
# helpers shared by the converters
# --------------------------------------------------------------------------

_SUBSET = re.compile(r"^[A-Z]{6}\+")
_KNOWN_FONTS = {
    "timesnewroman": "Times New Roman", "times": "Times New Roman", "timesroman": "Times New Roman",
    "arial": "Arial", "helvetica": "Arial", "helv": "Arial", "couriernew": "Courier New", "courier": "Courier New",
    "calibri": "Calibri", "cambria": "Cambria", "georgia": "Georgia", "verdana": "Verdana", "tahoma": "Tahoma",
    "garamond": "Garamond", "segoeui": "Segoe UI", "symbol": "Symbol", "trebuchetms": "Trebuchet MS",
    "bookantiqua": "Book Antiqua", "centurygothic": "Century Gothic", "palatinolinotype": "Palatino Linotype",
    "dejavusans": "DejaVu Sans", "liberationserif": "Liberation Serif", "liberationsans": "Liberation Sans",
    "notosans": "Noto Sans", "notoserif": "Noto Serif", "roboto": "Roboto", "opensans": "Open Sans",
    "consolas": "Consolas", "lucidaconsole": "Lucida Console", "minionpro": "Minion Pro", "myriadpro": "Myriad Pro",
}
_STYLE_WORDS = re.compile(r"[-,_ ]?(bold|italic|oblique|regular|roman|medium|light|semibold|demibold|black|heavy|"
                          r"condensed|narrow|book|mt|psmt|ps|it|bd|bi)$", re.I)


def clean_font(name: str) -> str:
    n = _SUBSET.sub("", name or "")
    for _ in range(4):
        new = _STYLE_WORDS.sub("", n)
        if new == n or not new:
            break
        n = new
    key = re.sub(r"[^a-z]", "", n.lower())
    if key in _KNOWN_FONTS:
        return _KNOWN_FONTS[key]
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n).replace("-", " ").strip()
    return spaced or "Calibri"


def is_bold(span) -> bool:
    f = (span.get("font") or "").lower()
    return bool(span.get("flags", 0) & 16) or any(w in f for w in ("bold", "black", "heavy", "semibold", "demi"))


def is_italic(span) -> bool:
    f = (span.get("font") or "").lower()
    return bool(span.get("flags", 0) & 2) or "italic" in f or "oblique" in f


def rgb(c: int) -> tuple[int, int, int]:
    return (c >> 16) & 255, (c >> 8) & 255, c & 255


def body_font_size(blocks) -> float:
    cnt = Counter()
    for b in blocks:
        for ln in b.get("lines", []):
            for s in ln.get("spans", []):
                cnt[round(s["size"] * 2) / 2] += len(s["text"].strip())
    return cnt.most_common(1)[0][0] if cnt else 11.0


def parse_number(s: str):
    t = s.strip()
    if not t or len(t) > 30:
        return None
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    pct = t.endswith("%")
    t = t.rstrip("%").strip()
    t = re.sub(r"^[$€£¥₽]|[$€£¥₽]$", "", t).strip()
    t = t.replace(" ", " ").replace(" ", "")
    if re.fullmatch(r"0\d+", t):
        return None  # keep leading zeros (codes, ids)
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", t):
        t = t.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", t):
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d+,\d+", t):
        t = t.replace(",", ".")
    if not re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", t):
        return None
    v = float(t)
    if neg:
        v = -v
    if pct:
        v /= 100.0
    return int(v) if v.is_integer() and not pct and "." not in t and "e" not in t.lower() else v


def _inside(inner, outer, tol=2.0) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol and
            inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def _center_in(b, r) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return r[0] <= cx <= r[2] and r[1] <= cy <= r[3]


def _find_tables(page):
    try:
        return list(page.find_tables().tables)
    except Exception:
        return []


def table_rows(t, words):
    """Cell texts of a table, rebuilt from word boxes (robust against glyph ordering quirks)."""
    try:
        rows = t.rows
    except Exception:
        rows = None
    if not rows:
        try:
            return t.extract()
        except Exception:
            return []
    out = []
    for row in rows:
        cells = []
        for c in row.cells:
            if c is None:
                cells.append(None)
                continue
            ws = [w for w in words if _center_in(w[:4], c)]
            ws.sort(key=lambda w: (w[5], w[6], w[7]))
            cells.append(" ".join(w[4] for w in ws))
        out.append(cells)
    return out


def _graphic_regions(page, table_boxes):
    """Clusters of vector drawings that look like charts/diagrams (rendered as pictures)."""
    regions = []
    try:
        drawings = page.get_drawings()
    except Exception:
        return regions
    if len(drawings) < 12:
        return regions
    try:
        clusters = page.cluster_drawings(drawings=drawings)
    except Exception:
        return regions
    area = page.rect.width * page.rect.height
    for r in clusters:
        rb = (r.x0, r.y0, r.x1, r.y1)
        if r.width < 40 or r.height < 30 or r.width * r.height > area * 0.85:
            continue
        if any(_inside(rb, t, 6) or _inside(t, rb, 6) for t in table_boxes):
            continue
        count = sum(1 for d in drawings if _inside(tuple(d["rect"]), rb, 1))
        if count >= 12:
            regions.append(rb)
    return regions


def _order_items(items, page_width):
    """Reading order with simple two-column detection."""
    mid = page_width / 2
    for it in items:
        x0, _, x1, _ = it["bbox"]
        if x1 <= mid + 8:
            it["col"] = 0
        elif x0 >= mid - 8:
            it["col"] = 1
        else:
            it["col"] = -1
    cols = Counter(it["col"] for it in items)
    if cols[0] < 2 or cols[1] < 2:
        return sorted(items, key=lambda it: (round(it["bbox"][1], 1), it["bbox"][0]))
    items = sorted(items, key=lambda it: it["bbox"][1])
    out, band = [], []
    for it in items:
        if it["col"] == -1:
            band.sort(key=lambda b: (b["col"], b["bbox"][1]))
            out += band
            band = []
            out.append(it)
        else:
            band.append(it)
    band.sort(key=lambda b: (b["col"], b["bbox"][1]))
    return out + band


def page_items(page, include_images=True, detect_graphics=True):
    """Text blocks, tables, images and graphic regions of a page in reading order."""
    fitz = _fitz()
    flags = fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_PRESERVE_LIGATURES | fitz.TEXT_MEDIABOX_CLIP
    if include_images:
        flags |= fitz.TEXT_PRESERVE_IMAGES
    d = page.get_text("dict", flags=flags)
    tables = _find_tables(page)
    tboxes = [tuple(t.bbox) for t in tables]
    gboxes = _graphic_regions(page, tboxes) if detect_graphics else []
    items = []
    words = page.get_text("words") if tables else []
    for t in tables:
        try:
            data = table_rows(t, words)
        except Exception:
            continue
        if not data or not any(any(c for c in row if c) for row in data):
            continue
        widths = []
        try:
            row0 = t.rows[0].cells
            widths = [(c[2] - c[0]) if c else 0 for c in row0]
        except Exception:
            pass
        items.append({"kind": "table", "bbox": tuple(t.bbox), "data": data, "widths": widths})
    for g in gboxes:
        items.append({"kind": "graphic", "bbox": g})
    for b in d["blocks"]:
        bb = tuple(b["bbox"])
        if any(_center_in(bb, t) for t in tboxes):
            continue
        if any(_inside(bb, g, 3) for g in gboxes):
            continue
        if b["type"] == 0:
            if any(s["text"].strip() for ln in b["lines"] for s in ln["spans"]):
                items.append({"kind": "text", "bbox": bb, "block": b})
        elif b["type"] == 1 and include_images:
            if (bb[2] - bb[0]) < 4 or (bb[3] - bb[1]) < 4:
                continue
            items.append({"kind": "image", "bbox": bb, "block": b})
    return _order_items(items, page.rect.width), d["blocks"]


def _image_bytes(block):
    """Return (bytes, ext) usable by Word / Visio for an image block."""
    fitz = _fitz()
    data, ext = block.get("image"), (block.get("ext") or "png").lower()
    if data and ext in ("png", "jpeg", "jpg", "gif", "bmp"):
        return data, "jpeg" if ext == "jpg" else ext
    try:
        pix = fitz.Pixmap(data)
        if pix.alpha or pix.n > 4 or (pix.colorspace and pix.colorspace.n > 3):
            pix = fitz.Pixmap(fitz.csRGB, pix)
        return pix.tobytes("png"), "png"
    except Exception:
        return None, None


def _render_region(page, bbox, dpi=150):
    fitz = _fitz()
    pix = page.get_pixmap(clip=fitz.Rect(bbox), dpi=dpi, alpha=False)
    return pix.tobytes("png")


# --------------------------------------------------------------------------
# PDF -> DOCX
# --------------------------------------------------------------------------

def _split_paragraphs(lines):
    paras, cur = [], []
    prev = None
    for ln in lines:
        if not any(s["text"].strip() for s in ln["spans"]):
            continue
        if prev is not None:
            pb, lb = prev["bbox"], ln["bbox"]
            h = max(1.0, pb[3] - pb[1])
            gap = lb[1] - pb[3]
            first = "".join(s["text"] for s in ln["spans"]).lstrip()
            bullet = bool(re.match(r"^([•▪●◦‣\-–—*]|\d{1,3}[.)]|[a-zA-Z][.)])\s", first))
            if gap > h * 0.6 or bullet or lb[0] - pb[0] > h * 1.5:
                paras.append(cur)
                cur = []
        cur.append(ln)
        prev = ln
    if cur:
        paras.append(cur)
    return paras


def pdf_to_docx(src, out_path, pages=None, password=None, progress=_noop, include_images=True):
    import docx
    from docx.enum.section import WD_ORIENT, WD_SECTION
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    doc = open_pdf(src, password)
    plist = _page_list(doc, pages)
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(11)
    st.paragraph_format.space_after = Pt(0)
    st.paragraph_format.space_before = Pt(0)
    for n, pno in enumerate(plist):
        progress(n, len(plist), f"Page {pno + 1}")
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        section = d.sections[0] if n == 0 else d.add_section(WD_SECTION.NEW_PAGE)
        section.orientation = WD_ORIENT.LANDSCAPE if W > H else WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = Pt(W), Pt(H)
        items, blocks = page_items(page, include_images)
        body = body_font_size(blocks)
        if items:
            left = max(18.0, min(90.0, min(it["bbox"][0] for it in items)))
            right = max(18.0, min(90.0, W - max(it["bbox"][2] for it in items)))
            top = max(18.0, min(90.0, min(it["bbox"][1] for it in items)))
            bottom = max(18.0, min(72.0, H - max(it["bbox"][3] for it in items)))
        else:
            left = right = top = bottom = 72.0
        section.left_margin, section.right_margin = Pt(left), Pt(right)
        section.top_margin, section.bottom_margin = Pt(top), Pt(bottom)
        content_w = W - left - right
        prev_bottom = top
        if not items:
            d.add_paragraph()
        for it in items:
            x0, y0, x1, y1 = it["bbox"]
            gap = max(0.0, y0 - prev_bottom)
            if it["kind"] in ("image", "graphic"):
                if it["kind"] == "image":
                    data, ext = _image_bytes(it["block"])
                else:
                    data = _render_region(page, it["bbox"], 150)
                if not data:
                    continue
                p = d.add_paragraph()
                p.paragraph_format.space_before = Pt(min(gap, 24))
                cx = (x0 + x1) / 2
                if abs(cx - W / 2) < W * 0.08:
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                else:
                    p.paragraph_format.left_indent = Pt(max(0.0, x0 - left))
                try:
                    p.add_run().add_picture(io.BytesIO(data), width=Pt(min(x1 - x0, content_w)))
                except Exception:
                    pass
                prev_bottom = y1
                continue
            if it["kind"] == "table":
                data = it["data"]
                ncols = max(len(r) for r in data)
                table = d.add_table(rows=len(data), cols=ncols)
                try:
                    table.style = "Table Grid"
                except Exception:
                    pass
                table.autofit = False
                widths = it.get("widths") or []
                total_w = sum(w for w in widths if w) or (x1 - x0)
                for ri, row in enumerate(data):
                    for ci in range(ncols):
                        val = row[ci] if ci < len(row) else None
                        cell = table.cell(ri, ci)
                        cell.text = (val or "").replace("\n", " ").strip() if val is not None else ""
                        if ri == 0 and cell.paragraphs and cell.paragraphs[0].runs:
                            cell.paragraphs[0].runs[0].bold = True
                        if widths and ci < len(widths) and widths[ci]:
                            cell.width = Pt(min(content_w, (x1 - x0)) * widths[ci] / total_w)
                d.add_paragraph().paragraph_format.space_after = Pt(4)
                prev_bottom = y1
                continue
            block = it["block"]
            for pi, plines in enumerate(_split_paragraphs(block["lines"])):
                spans = [s for ln in plines for s in ln["spans"] if s["text"]]
                if not spans:
                    continue
                sizes = [s["size"] for s in spans if s["text"].strip()] or [body]
                psize = statistics.median(sizes)
                p = d.add_paragraph()
                fmt = p.paragraph_format
                lb = plines[0]["bbox"]
                gap_here = max(0.0, lb[1] - prev_bottom)
                fmt.space_before = Pt(min(36.0, gap_here * 0.8)) if (pi > 0 or gap_here > psize * 0.4) else Pt(0)
                px0 = min(ln["bbox"][0] for ln in plines)
                px1 = max(ln["bbox"][2] for ln in plines)
                width = px1 - px0
                cx = (px0 + px1) / 2
                if len(plines) <= 3 and width < content_w * 0.75 and abs(cx - W / 2) < 12:
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                elif len(plines) <= 3 and px0 > left + content_w * 0.4 and abs(px1 - (W - right)) < 12:
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                else:
                    indent = plines[0]["bbox"][0] - left
                    rest = min(ln["bbox"][0] for ln in plines[1:]) - left if len(plines) > 1 else indent
                    fmt.left_indent = Pt(max(0.0, min(indent, rest)))
                    if indent - rest > 3:
                        fmt.first_line_indent = Pt(indent - rest)
                    elif rest - indent > 3:
                        fmt.first_line_indent = Pt(indent - rest)
                    if len(plines) > 2:
                        fills = [ln["bbox"][2] for ln in plines[:-1]]
                        if all(abs(f - px1) < 6 for f in fills):
                            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                if psize >= body * 1.25 and all(is_bold(s) or s["size"] >= body * 1.5 for s in spans if s["text"].strip()):
                    try:
                        p.style = d.styles["Heading 1" if psize >= body * 1.6 else "Heading 2"]
                        fmt.space_after = Pt(4)
                    except KeyError:
                        pass
                for li, ln in enumerate(plines):
                    lspans = [s for s in ln["spans"] if s["text"]]
                    for si, s in enumerate(lspans):
                        text = s["text"]
                        last_of_line = si == len(lspans) - 1 and li < len(plines) - 1
                        if last_of_line:
                            nxt = "".join(x["text"] for x in plines[li + 1]["spans"]).lstrip()
                            if text.rstrip().endswith("-") and nxt[:1].islower():
                                text = text.rstrip()[:-1]
                            elif not text.endswith(" "):
                                text += " "
                        run = p.add_run(text)
                        f = run.font
                        f.name = clean_font(s.get("font", ""))
                        f.size = Pt(round(s["size"] * 2) / 2)
                        f.bold = is_bold(s)
                        f.italic = is_italic(s)
                        if s.get("flags", 0) & 1 and s["size"] < psize * 0.85:
                            f.superscript = True
                        col = s.get("color", 0)
                        if col:
                            f.color.rgb = RGBColor(*rgb(col))
                        elif p.style.name.startswith("Heading"):
                            f.color.rgb = RGBColor(0, 0, 0)
                prev_bottom = plines[-1]["bbox"][3]
            prev_bottom = max(prev_bottom, y1)
    progress(len(plist), len(plist), "Saving")
    d.save(out_path)
    return out_path


# --------------------------------------------------------------------------
# PDF -> XLSX
# --------------------------------------------------------------------------

def _line_cells(words):
    """Split one text line (list of words) into cells at large gaps."""
    if not words:
        return []
    words = sorted(words, key=lambda w: w[0])
    heights = [w[3] - w[1] for w in words]
    gap_lim = max(6.0, statistics.median(heights) * 1.1)
    cells, cur = [], [words[0]]
    for w in words[1:]:
        if w[0] - cur[-1][2] > gap_lim:
            cells.append(cur)
            cur = [w]
        else:
            cur.append(w)
    cells.append(cur)
    return [(c[0][0], c[-1][2], " ".join(w[4] for w in c)) for c in cells]


def _text_rows(page, exclude):
    words = [w for w in page.get_text("words") if not any(_center_in(w[:4], r) for r in exclude)]
    lines: dict = {}
    for w in words:
        lines.setdefault((w[5], w[6]), []).append(w)
    rows = []
    for ws in lines.values():
        y = min(w[1] for w in ws)
        rows.append((y, _line_cells(ws)))
    rows.sort(key=lambda r: r[0])
    # merge lines on the same baseline coming from different blocks
    merged = []
    for y, cells in rows:
        if merged and abs(merged[-1][0] - y) < 2.5:
            merged[-1] = (merged[-1][0], sorted(merged[-1][1] + cells))
        else:
            merged.append((y, cells))
    return merged


def _anchor_columns(rows):
    xs = sorted(c[0] for _, cells in rows for c in cells)
    anchors = []
    for x in xs:
        if not anchors or x - anchors[-1][-1] > 12:
            anchors.append([x])
        else:
            anchors[-1].append(x)
    return [statistics.median(a) for a in anchors]


def pdf_to_xlsx(src, out_path, pages=None, password=None, progress=_noop, one_sheet=False):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    doc = open_pdf(src, password)
    plist = _page_list(doc, pages)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    thin = Side(style="thin", color="B7BEC8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="DDF7EE")
    ws_all = wb.create_sheet("Extracted") if one_sheet else None
    row_all = 1

    def put(ws, r, c, val):
        num = parse_number(val) if isinstance(val, str) else None
        cell = ws.cell(row=r, column=c, value=num if num is not None else val)
        if isinstance(num, float) and isinstance(val, str) and val.strip().endswith("%"):
            cell.number_format = "0.00%"
        return cell

    for n, pno in enumerate(plist):
        progress(n, len(plist), f"Page {pno + 1}")
        page = doc[pno]
        ws = ws_all if one_sheet else wb.create_sheet(f"Page {pno + 1}")
        r = row_all if one_sheet else 1
        if one_sheet:
            ws.cell(row=r, column=1, value=f"Page {pno + 1}").font = Font(bold=True, color="0B8F6A")
            r += 1
        tables = _find_tables(page)
        tboxes = [tuple(t.bbox) for t in tables]
        page_words = page.get_text("words") if tables else []
        entries = [(tuple(t.bbox)[1], "table", t) for t in tables]
        text_rows = _text_rows(page, tboxes)
        anchors = _anchor_columns(text_rows) if text_rows else []
        entries += [(y, "text", cells) for y, cells in text_rows]
        entries.sort(key=lambda e: e[0])
        for _, kind, obj in entries:
            if kind == "table":
                try:
                    data = table_rows(obj, page_words)
                except Exception:
                    continue
                if r > 1 and not one_sheet or (one_sheet and r > row_all + 1):
                    r += 1
                for ri, row in enumerate(data):
                    for ci, val in enumerate(row):
                        cell = put(ws, r, ci + 1, (val or "").replace("\n", " ").strip() if val is not None else None)
                        cell.border = border
                        cell.alignment = Alignment(vertical="top", wrap_text=True)
                        if ri == 0:
                            cell.font = Font(bold=True)
                            cell.fill = head_fill
                    r += 1
                r += 1
            else:
                for x0, _x1, text in obj:
                    col = 1
                    if anchors:
                        col = 1 + min(range(len(anchors)), key=lambda i: abs(anchors[i] - x0))
                    existing = ws.cell(row=r, column=col).value
                    put(ws, r, col, f"{existing} {text}" if existing else text)
                r += 1
        if one_sheet:
            row_all = r + 1
        for col_cells in ws.columns:
            width = max((len(str(c.value)) for c in col_cells if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(col_cells[0].column)].width = max(8, min(60, width * 1.1 + 2))
    if not wb.worksheets:
        wb.create_sheet("Sheet1")
    progress(len(plist), len(plist), "Saving")
    wb.save(out_path)
    return out_path


# --------------------------------------------------------------------------
# PDF -> VSDX
# --------------------------------------------------------------------------

def _hex_color(c) -> str | None:
    if c is None:
        return None
    if isinstance(c, (list, tuple)):
        if len(c) == 1:
            v = int(round(c[0] * 255))
            return "#%02X%02X%02X" % (v, v, v)
        if len(c) == 4:  # CMYK
            cc, m, y, k = c
            return "#%02X%02X%02X" % tuple(int(round(255 * (1 - x) * (1 - k))) for x in (cc, m, y))
        return "#%02X%02X%02X" % tuple(int(round(x * 255)) for x in c[:3])
    return "#%02X%02X%02X" % rgb(int(c))


def pdf_to_vsdx(src, out_path, pages=None, password=None, progress=_noop, max_drawings=4000):
    fitz = _fitz()
    doc = open_pdf(src, password)
    plist = _page_list(doc, pages)
    diagram = vsdx.Diagram(pages=[])
    for n, pno in enumerate(plist):
        progress(n, len(plist), f"Page {pno + 1}")
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        pg = vsdx.Page(name=f"Page-{pno + 1}", width=W, height=H)
        nid = 1
        # images first (bottom of z-order)
        for info in page.get_image_info(xrefs=True):
            bbox = info.get("bbox")
            if not bbox:
                continue
            x0, y0, x1, y1 = bbox
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            data, ext = None, "png"
            xref = info.get("xref", 0)
            if xref:
                try:
                    ex = doc.extract_image(xref)
                    data, ext = _image_bytes({"image": ex["image"], "ext": ex["ext"]})
                except Exception:
                    data = None
            if data is None:
                data = page.get_pixmap(clip=fitz.Rect(bbox), dpi=150).tobytes("png")
                ext = "png"
            pg.shapes.append(vsdx.Shape(id=nid, kind="rect", x=x0, y=y0, w=x1 - x0, h=y1 - y0, fill=None, line=None,
                                        image=data, image_ext=ext))
            nid += 1
        # vector drawings
        try:
            drawings = page.get_drawings()
        except Exception:
            drawings = []
        for dr in drawings[:max_drawings]:
            r = dr["rect"]
            w, h = max(r.width, 0.5), max(r.height, 0.5)
            cmds, cur = [], None
            for item in dr["items"]:
                op = item[0]
                if op == "l":
                    p1, p2 = item[1], item[2]
                    if cur is None or abs(cur.x - p1.x) > 0.01 or abs(cur.y - p1.y) > 0.01:
                        cmds.append(("M", (p1.x - r.x0) / w, (p1.y - r.y0) / h))
                    cmds.append(("L", (p2.x - r.x0) / w, (p2.y - r.y0) / h))
                    cur = p2
                elif op == "c":
                    p1, c1, c2, p2 = item[1:5]
                    if cur is None or abs(cur.x - p1.x) > 0.01 or abs(cur.y - p1.y) > 0.01:
                        cmds.append(("M", (p1.x - r.x0) / w, (p1.y - r.y0) / h))
                    cmds.append(("C", (c1.x - r.x0) / w, (c1.y - r.y0) / h, (c2.x - r.x0) / w, (c2.y - r.y0) / h,
                                 (p2.x - r.x0) / w, (p2.y - r.y0) / h))
                    cur = p2
                elif op == "re":
                    rc = item[1]
                    pts = [(rc.x0, rc.y0), (rc.x1, rc.y0), (rc.x1, rc.y1), (rc.x0, rc.y1)]
                    cmds.append(("M", (pts[0][0] - r.x0) / w, (pts[0][1] - r.y0) / h))
                    for px, py in pts[1:]:
                        cmds.append(("L", (px - r.x0) / w, (py - r.y0) / h))
                    cmds.append(("Z",))
                    cur = None
                elif op == "qu":
                    q = item[1]
                    pts = [q.ul, q.ur, q.lr, q.ll]
                    cmds.append(("M", (pts[0].x - r.x0) / w, (pts[0].y - r.y0) / h))
                    for p in pts[1:]:
                        cmds.append(("L", (p.x - r.x0) / w, (p.y - r.y0) / h))
                    cmds.append(("Z",))
                    cur = None
            if not cmds:
                continue
            if dr.get("closePath"):
                cmds.append(("Z",))
            fill = _hex_color(dr.get("fill"))
            line = _hex_color(dr.get("color"))
            typ = dr.get("type", "fs")
            if "f" not in typ:
                fill = None
            if "s" not in typ:
                line = None
            if fill is None and line is None:
                continue
            pg.shapes.append(vsdx.Shape(
                id=nid, kind="path", x=r.x0, y=r.y0, w=w, h=h, fill=fill, line=line,
                line_width=max(0.25, dr.get("width") or 0.75),
                opacity=dr.get("fill_opacity") if dr.get("fill_opacity") is not None else 1.0,
                dash=bool(dr.get("dashes")) and dr.get("dashes") not in ("[] 0", "[] 0.0"),
                path=[{"cmds": cmds, "fill": fill is not None, "line": line is not None}]))
            nid += 1
        # text, one shape per line
        d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE | fitz.TEXT_MEDIABOX_CLIP)
        for b in d["blocks"]:
            if b["type"] != 0:
                continue
            for ln in b["lines"]:
                spans = [s for s in ln["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in ln["spans"]).strip()
                x0, y0, x1, y1 = ln["bbox"]
                s0 = max(spans, key=lambda s: len(s["text"]))
                pad = 4.0  # matches the 4 pt left/right and 2 pt top/bottom text margins written to the file
                pg.shapes.append(vsdx.Shape(
                    id=nid, kind="text", x=x0 - pad, y=y0 - 2, w=(x1 - x0) * 1.04 + 2 * pad + s0["size"] * 0.3,
                    h=max(4.0, y1 - y0) + 4,
                    text=text, fill=None, line=None, font=clean_font(s0.get("font", "")),
                    font_size=round(s0["size"] * 2) / 2, font_color=_hex_color(s0.get("color", 0)) or "#000000",
                    bold=is_bold(s0), italic=is_italic(s0), align="left", valign="middle"))
                nid += 1
        diagram.pages.append(pg)
    if not diagram.pages:
        diagram.pages.append(vsdx.Page())
    progress(len(plist), len(plist), "Saving")
    vsdx.write(diagram, out_path)
    return out_path


# --------------------------------------------------------------------------
# images / text / html
# --------------------------------------------------------------------------

def pdf_to_images(src, out_dir, fmt="png", dpi=150, pages=None, password=None, progress=_noop, kind="pdf"):
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(src if isinstance(src, str) else "document"))[0]
    out = []
    if kind == "djvu":
        from .djvu import DjvuDocument
        dj = DjvuDocument(src)
        plist = pages or list(range(dj.page_count))
        fitz = _fitz()
        for n, p in enumerate(plist):
            progress(n, len(plist), f"Page {p + 1}")
            w, h, stride, data = dj.render(p, dpi / 72.0)
            pix = fitz.Pixmap(fitz.csRGB, w, h, data, False)
            path = os.path.join(out_dir, f"{base}_p{p + 1:04d}.{fmt}")
            pix.save(path, jpg_quality=90) if fmt in ("jpg", "jpeg") else pix.save(path)
            out.append(path)
        dj.close()
        return out
    doc = open_pdf(src, password)
    plist = _page_list(doc, pages)
    for n, p in enumerate(plist):
        progress(n, len(plist), f"Page {p + 1}")
        pix = doc[p].get_pixmap(dpi=dpi, alpha=False)
        path = os.path.join(out_dir, f"{base}_p{p + 1:04d}.{fmt}")
        if fmt in ("jpg", "jpeg"):
            pix.save(path, jpg_quality=90)
        else:
            pix.save(path)
        out.append(path)
    return out


def pdf_to_text(src, out_path, pages=None, password=None, progress=_noop, kind="pdf"):
    parts = []
    if kind == "djvu":
        from .djvu import DjvuDocument
        dj = DjvuDocument(src)
        plist = pages or list(range(dj.page_count))
        for n, p in enumerate(plist):
            progress(n, len(plist), f"Page {p + 1}")
            parts.append(dj.text(p))
        dj.close()
    else:
        doc = open_pdf(src, password)
        plist = _page_list(doc, pages)
        for n, p in enumerate(plist):
            progress(n, len(plist), f"Page {p + 1}")
            parts.append(doc[p].get_text("text", sort=True))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n\f\n".join(parts))
    return out_path


# --------------------------------------------------------------------------
# DjVu -> PDF (page image + invisible, searchable text layer)
# --------------------------------------------------------------------------

def djvu_to_pdf(src, out_path, dpi=200, pages=None, progress=_noop, quality=80):
    fitz = _fitz()
    from .djvu import DjvuDocument
    dj = DjvuDocument(src)
    plist = pages or list(range(dj.page_count))
    out = fitz.open()
    font = fitz.Font("cjk")
    toc = []
    for n, p in enumerate(plist):
        progress(n, len(plist), f"Page {p + 1}")
        wpt, hpt = dj.page_size(p)
        native_dpi = dj.page_info(p)[2]
        use_dpi = min(dpi, native_dpi) if native_dpi else dpi
        w, h, stride, data = dj.render(p, use_dpi / 72.0)
        pix = fitz.Pixmap(fitz.csRGB, w, h, data, False)
        page = out.new_page(width=wpt, height=hpt)
        page.insert_image(page.rect, stream=pix.tobytes("jpeg", jpg_quality=quality))
        words = dj.words(p)
        if words:
            tw = fitz.TextWriter(page.rect)
            for x0, y0, x1, y1, text, *_ in words:
                size = max(1.0, (y1 - y0) * 0.85)
                try:
                    length = font.text_length(text, fontsize=size)
                    if length > 0 and (x1 - x0) > 0:
                        size = max(1.0, min(size, size * (x1 - x0) / length))
                    tw.append((x0, y1 - (y1 - y0) * 0.18), text, font=font, fontsize=size)
                except Exception:
                    continue
            tw.write_text(page, render_mode=3)
    try:
        for level, title, page in dj.outline():
            if 1 <= page <= len(plist):
                toc.append([level, title, page])
        if toc:
            out.set_toc(toc)
    except Exception:
        pass
    dj.close()
    progress(len(plist), len(plist), "Saving")
    out.save(out_path, garbage=3, deflate=True)
    return out_path


def djvu_convert(src, out_path, target: str, progress=_noop, pages=None):
    """DjVu -> docx/xlsx/vsdx through a temporary searchable PDF."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="alh-") as tmp:
        pdf = os.path.join(tmp, "temp.pdf")
        djvu_to_pdf(src, pdf, dpi=150, pages=pages,
                    progress=lambda d, t, m="": progress(d, t * 2, m))
        has_text = False
        doc = open_pdf(pdf)
        for pg in doc:
            if pg.get_text("text").strip():
                has_text = True
                break
        doc.close()
        sub = lambda d, t, m="": progress(t + d, t * 2, m)  # noqa: E731
        if target == "docx":
            return pdf_to_docx(pdf, out_path, progress=sub, include_images=not has_text)
        if target == "xlsx":
            return pdf_to_xlsx(pdf, out_path, progress=sub)
        if target == "vsdx":
            return pdf_to_vsdx(pdf, out_path, progress=sub)
    raise ValueError(target)


# --------------------------------------------------------------------------
# PDF tools
# --------------------------------------------------------------------------

def images_to_pdf(paths, out_path, progress=_noop):
    fitz = _fitz()
    out = fitz.open()
    for n, p in enumerate(paths):
        progress(n, len(paths), os.path.basename(p))
        img = fitz.open(p)
        out.insert_pdf(fitz.open("pdf", img.convert_to_pdf()))
    out.save(out_path, garbage=3, deflate=True)
    return out_path


def merge_pdfs(paths, out_path, progress=_noop):
    fitz = _fitz()
    out = fitz.open()
    for n, p in enumerate(paths):
        progress(n, len(paths), os.path.basename(p))
        src = fitz.open(p)
        if not src.is_pdf:
            src = fitz.open("pdf", src.convert_to_pdf())
        out.insert_pdf(src)
    out.save(out_path, garbage=3, deflate=True)
    return out_path


def split_pdf(src, out_dir, every: int = 1, ranges: list[tuple[int, int]] | None = None, password=None,
              progress=_noop):
    fitz = _fitz()
    doc = open_pdf(src, password)
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(src))[0]
    if not ranges:
        ranges = [(i, min(doc.page_count - 1, i + every - 1)) for i in range(0, doc.page_count, max(1, every))]
    out = []
    for n, (a, b) in enumerate(ranges):
        progress(n, len(ranges), f"Pages {a + 1}-{b + 1}")
        part = fitz.open()
        part.insert_pdf(doc, from_page=a, to_page=b)
        path = os.path.join(out_dir, f"{base}_{a + 1}-{b + 1}.pdf" if a != b else f"{base}_{a + 1}.pdf")
        part.save(path, garbage=3, deflate=True)
        out.append(path)
    return out


def compress_pdf(src, out_path, image_dpi: int = 150, quality: int = 75, password=None, progress=_noop):
    doc = open_pdf(src, password)
    progress(0, 2, "Optimising images")
    if hasattr(doc, "rewrite_images"):
        try:
            doc.rewrite_images(dpi_threshold=image_dpi + 30, dpi_target=image_dpi, quality=quality)
        except Exception:
            pass
    progress(1, 2, "Saving")
    try:
        doc.subset_fonts()
    except Exception:
        pass
    doc.save(out_path, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True,
             use_objstms=1)
    return out_path
